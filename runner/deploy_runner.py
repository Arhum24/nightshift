"""NightShift Deploy Runner.

FastAPI service listening on 0.0.0.0:9000 (reachable from n8n via host.docker.internal:9000).
Writes prototype files to C:\\NightShift\\prototypes\\<project_name>\\ and launches ephemeral
Docker containers bound strictly to PC_TAILSCALE_IP:<port> in range 8100-8199.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import re
import shlex
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import docker
import uvicorn
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from dotenv import dotenv_values, load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, Field

BASE_DIR = Path(r"C:\NightShift")
PROTOTYPES_DIR = BASE_DIR / "prototypes"
RUNNER_DIR = Path(__file__).resolve().parent
PORTS_FILE = RUNNER_DIR / "ports.json"
TELEGRAM_STATE_FILE = RUNNER_DIR / "telegram_state.json"
PENDING_MESSAGES_FILE = RUNNER_DIR / "pending_messages.json"
TOKEN_STATS_FILE = RUNNER_DIR / "token_stats.json"
WORK_MEMORY_FILE = BASE_DIR / "docs" / "WORK_MEMORY.md"
JARVIS_CONFIG_FILE = BASE_DIR / "docs" / "jarvis_config.json"
CONFIG_BACKUPS_DIR = BASE_DIR / "docs" / "config_backups"
WORKFLOWS_DIR = BASE_DIR / "infra" / "workflows"
WORKFLOW_BACKUPS_DIR = BASE_DIR / "docs" / "workflow_backups"
QDRANT_STORAGE_DIR = BASE_DIR / "infra" / "qdrant_storage"
N8N_PROJECT_ID = os.environ.get("N8N_PROJECT_ID", "<YOUR_N8N_PROJECT_ID>")
LOCAL_SECRETS_POINTER = RUNNER_DIR / ".secrets_path"
DEFAULT_SECRETS_PATH = Path.home() / "secrets.env"

PORT_MIN = 8100
PORT_MAX = 8199
MAX_GRAPH_LEAVES = 200

GRAPH_SECTION_START = "<!-- NIGHTSHIFT_MEMORY_GRAPH_SECTION_START -->"
GRAPH_SECTION_END = "<!-- NIGHTSHIFT_MEMORY_GRAPH_SECTION_END -->"
GRAPH_JSON_START = "<!-- NIGHTSHIFT_GRAPH_JSON_START -->"
GRAPH_JSON_END = "<!-- NIGHTSHIFT_GRAPH_JSON_END -->"

_STATE_LOCK = threading.Lock()
_MEMORY_LOCK = threading.Lock()
_TELEGRAM_LOCK = threading.Lock()
_PROGRESS_LOCK = threading.Lock()
_CONFIG_LOCK = threading.Lock()
_TOKEN_LOCK = threading.Lock()
_PROGRESS_SESSIONS: Dict[str, Dict[str, Any]] = {}


def _secrets_path() -> Path:
    env_p = (os.environ.get("SECRETS_ENV_PATH") or "").strip()
    if env_p:
        return Path(env_p)
    if LOCAL_SECRETS_POINTER.is_file():
        ptr = LOCAL_SECRETS_POINTER.read_text(encoding="utf-8").strip()
        if ptr:
            return Path(ptr)
    return DEFAULT_SECRETS_PATH


def _load_secrets_initial() -> None:
    path = _secrets_path()
    if path.is_file():
        load_dotenv(dotenv_path=path, override=False)


_load_secrets_initial()

RUNNER_INTERNAL_TOKEN = (os.environ.get("RUNNER_INTERNAL_TOKEN") or "").strip()
if not RUNNER_INTERNAL_TOKEN:
    raise RuntimeError(
        "Startup blocked: RUNNER_INTERNAL_TOKEN is missing or empty. "
        "Add RUNNER_INTERNAL_TOKEN to your secrets.env file and restart deploy_runner.py."
    )


def get_tailscale_bind_ip() -> str:
    """Resolve PC_TAILSCALE_IP strictly from env, secrets.env, or tailscale CLI."""
    candidate = (os.environ.get("PC_TAILSCALE_IP") or "").strip()

    if not candidate:
        path = _secrets_path()
        if path.is_file():
            vals = dotenv_values(path)
            candidate = (vals.get("PC_TAILSCALE_IP") or "").strip()

    if not candidate:
        try:
            proc = subprocess.run(
                ["tailscale", "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                candidate = proc.stdout.strip().splitlines()[0].strip()
        except (FileNotFoundError, subprocess.SubprocessError):
            pass

    if not candidate:
        raise HTTPException(
            status_code=400,
            detail=(
                "PC_TAILSCALE_IP is not configured. Install/sign into Tailscale on this PC "
                "and set PC_TAILSCALE_IP=<your-pc-tailscale-ip> in secrets.env."
            ),
        )

    try:
        ip_obj = ipaddress.IPv4Address(candidate)
    except ipaddress.AddressValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid PC_TAILSCALE_IP '{candidate}': must be a valid IPv4 address.",
        ) from exc

    if ip_obj.is_unspecified:
        raise HTTPException(
            status_code=400,
            detail="Refusing to bind to 0.0.0.0; PC_TAILSCALE_IP must be a specific host/Tailscale IP.",
        )

    return str(ip_obj)


def get_docker_client() -> docker.DockerClient:
    try:
        return docker.from_env()
    except DockerException as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Unable to connect to Docker daemon: {exc}",
        ) from exc


def sanitize_project_name(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw.strip().lower()).strip("-._")
    if not slug or slug in {".", "..", "_archive"}:
        raise HTTPException(status_code=400, detail="Invalid project_name.")
    return slug[:63]


def _load_ports_state() -> Dict[str, Dict[str, Any]]:
    if not PORTS_FILE.is_file():
        return {}
    try:
        data = json.loads(PORTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_ports_state(state: Dict[str, Dict[str, Any]]) -> None:
    PORTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = PORTS_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    tmp_path.replace(PORTS_FILE)


def _reconcile_state(client: docker.DockerClient, state: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    live_state: Dict[str, Dict[str, Any]] = {}
    changed = False
    for port_str, entry in state.items():
        cid = entry.get("container_id")
        cname = entry.get("container_name")
        container = None
        for ref in (cid, cname):
            if not ref:
                continue
            try:
                container = client.containers.get(ref)
                break
            except NotFound:
                continue
            except DockerException:
                continue
        if container is not None and container.status in {"running", "created", "restarting"}:
            entry["status"] = container.status
            live_state[port_str] = entry
        else:
            changed = True
    if changed:
        _save_ports_state(live_state)
    return live_state


def _is_port_free(bind_ip: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind_ip, port))
            return True
        except OSError:
            return False


def _pick_free_port(bind_ip: str, state: Dict[str, Dict[str, Any]]) -> int:
    used_ports = {int(p) for p in state.keys() if str(p).isdigit()}
    for port in range(PORT_MIN, PORT_MAX + 1):
        if port not in used_ports and _is_port_free(bind_ip, port):
            return port
    raise HTTPException(
        status_code=503,
        detail=f"No free ports available in range {PORT_MIN}-{PORT_MAX}.",
    )


def _write_project_files(project_dir: Path, files: List["FileEntry"]) -> List[str]:
    project_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = project_dir.resolve()
    written: List[str] = []

    for item in files:
        rel_raw = item.path.strip().replace("\\", "/").lstrip("/")
        if not rel_raw:
            continue
        target = (resolved_root / rel_raw).resolve()
        try:
            target.relative_to(resolved_root)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Unsafe file path rejected: {item.path}",
            ) from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item.content, encoding="utf-8")
        written.append(rel_raw)

    return written


def _normalize_dependencies(deps: Union[List[str], str, None]) -> List[str]:
    if deps is None:
        return []
    if isinstance(deps, str):
        raw_items = re.split(r"[\s,]+", deps.strip())
        return [d.strip() for d in raw_items if d.strip()]
    return [str(d).strip() for d in deps if str(d).strip()]


def _resolve_stack_config(
    stack: str,
    start_command: Optional[str],
    dependencies: List[str],
    written_files: List[str],
    explicit_port: Optional[int],
) -> tuple[str, int, str]:
    s = (stack or "python").strip().lower()
    files_set = {f.lower() for f in written_files}

    if s in {"node", "nodejs", "express", "vite", "react", "next", "nextjs", "javascript", "typescript"}:
        image = "node:20-slim"
        default_port = 5173 if s in {"vite", "react"} else 3000
        cmd = (start_command or "").strip()
        if not cmd:
            cmd = "npm start" if "package.json" in files_set else "node index.js"
        setup_parts: List[str] = []
        if "package.json" in files_set:
            setup_parts.append("npm install --no-audit --no-fund")
        if dependencies:
            quoted = " ".join(shlex.quote(d) for d in dependencies)
            setup_parts.append(f"npm install --no-audit --no-fund {quoted}")
        full_cmd = " && ".join(setup_parts + [f"exec {cmd}"]) if setup_parts else f"exec {cmd}"
    elif s in {"static", "html", "web"}:
        image = "python:3.12-slim"
        default_port = 8000
        cmd = (start_command or "").strip() or "python -m http.server 8000 --bind 0.0.0.0"
        full_cmd = f"exec {cmd}"
    else:
        image = "python:3.12-slim"
        if s == "streamlit":
            default_port = 8501
        elif s == "gradio":
            default_port = 7860
        elif s == "flask":
            default_port = 5000
        else:
            default_port = 8000

        cmd = (start_command or "").strip()
        if not cmd:
            if s == "streamlit":
                entry = "app.py" if "app.py" in files_set else "main.py"
                cmd = f"streamlit run {entry} --server.address 0.0.0.0 --server.port {default_port}"
            elif "main.py" in files_set:
                cmd = "python main.py"
            elif "app.py" in files_set:
                cmd = "python app.py"
            else:
                cmd = f"python -m http.server {default_port} --bind 0.0.0.0"

        setup_parts = []
        if "requirements.txt" in files_set:
            setup_parts.append("pip install --no-cache-dir -r requirements.txt")
        if dependencies:
            quoted = " ".join(shlex.quote(d) for d in dependencies)
            setup_parts.append(f"pip install --no-cache-dir {quoted}")
        full_cmd = " && ".join(setup_parts + [f"exec {cmd}"]) if setup_parts else f"exec {cmd}"

    container_port = explicit_port
    if container_port is None and start_command:
        port_match = re.search(
            r"(?:--port|--server\.port|-p)\s*[=\s]\s*(\d{2,5})|0\.0\.0\.0:(\d{2,5})",
            start_command,
        )
        if port_match:
            found = port_match.group(1) or port_match.group(2)
            if found:
                container_port = int(found)
    if container_port is None:
        container_port = default_port

    return image, container_port, full_cmd


def _ensure_image(client: docker.DockerClient, image: str) -> None:
    try:
        client.images.get(image)
    except ImageNotFound:
        client.images.pull(image)


def _find_tailscale_exe() -> Optional[str]:
    for cand in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        "tailscale",
    ):
        try:
            proc = subprocess.run([cand, "version"], capture_output=True, text=True, timeout=3, check=False)
            if proc.returncode == 0:
                return cand
        except (FileNotFoundError, subprocess.SubprocessError):
            continue
    return None


def _has_other_tailscale_peers() -> bool:
    """Return True if at least one other device (e.g., phone) is in the same Tailscale tailnet."""
    ts = _find_tailscale_exe()
    if not ts:
        return False
    try:
        st = subprocess.run([ts, "status", "--json"], capture_output=True, text=True, timeout=5, check=False)
        if st.returncode == 0:
            peers = json.loads(st.stdout).get("Peer") or {}
            return len(peers) > 0
    except Exception:
        pass
    return False


def _tailscale_serve_enable(docker_bind_ip: str, bind_ip: str, port: int) -> Optional[str]:
    """Forward a deployed prototype privately over Tailscale raw TCP (bypasses Windows Firewall & DNS issues)."""
    ts = _find_tailscale_exe()
    if not ts:
        return None
    try:
        proc = subprocess.run(
            [ts, "serve", "--bg", f"--tcp={port}", f"tcp://{docker_bind_ip}:{port}"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if proc.returncode == 0:
            return f"http://{bind_ip}:{port}"
    except Exception:
        pass
    return None


def _tailscale_serve_disable(port: Any) -> None:
    if not port:
        return
    ts = _find_tailscale_exe()
    if not ts:
        return
    for flag in (f"--tcp={int(port)}", f"--https={int(port)}", f"--http={int(port)}"):
        try:
            subprocess.run(
                [ts, "serve", flag, "off"],
                capture_output=True, text=True, timeout=10, check=False,
            )
        except Exception:
            pass


_FUNNEL_PORTS = [8443, 10000, 443]


def _tailscale_funnel_enable(docker_bind_ip: str, proto_port: int, funnel_port: int) -> Optional[str]:
    ts = _find_tailscale_exe()
    if not ts:
        return None
    try:
        proc = subprocess.run(
            [ts, "funnel", "--bg", f"--https={funnel_port}", f"http://{docker_bind_ip}:{proto_port}"],
            capture_output=True, text=True, timeout=20, check=False,
        )
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0:
            raise HTTPException(status_code=500, detail=f"Tailscale Funnel failed: {combined.strip()[:260]}")
        m = re.search(rf"https://[a-zA-Z0-9._-]+(?::\d+)?", combined)
        if m:
            url = m.group(0).rstrip("/")
            if funnel_port != 443 and f":{funnel_port}" not in url:
                url = f"{url}:{funnel_port}"
            return url
        st = subprocess.run([ts, "status", "--json"], capture_output=True, text=True, timeout=5, check=False)
        if st.returncode == 0:
            dns = ((json.loads(st.stdout).get("Self") or {}).get("DNSName") or "").rstrip(".")
            if dns:
                return f"https://{dns}" if funnel_port == 443 else f"https://{dns}:{funnel_port}"
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tailscale Funnel error: {exc}") from exc
    return None


def _tailscale_funnel_disable(funnel_port: Any) -> None:
    if not funnel_port:
        return
    ts = _find_tailscale_exe()
    if not ts:
        return
    try:
        subprocess.run(
            [ts, "funnel", f"--https={int(funnel_port)}", "off"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except Exception:
        pass


def _stop_container_best_effort(client: docker.DockerClient, entry: Dict[str, Any]) -> bool:
    stopped = False
    for ref in (entry.get("container_id"), entry.get("container_name")):
        if not ref:
            continue
        try:
            container = client.containers.get(ref)
            container.stop(timeout=5)
            stopped = True
            try:
                container.remove(force=True)
            except (NotFound, APIError):
                pass
            break
        except NotFound:
            continue
        except APIError:
            continue
    _tailscale_serve_disable(entry.get("port"))
    _tailscale_funnel_disable(entry.get("funnel_port"))
    return stopped


class FileEntry(BaseModel):
    path: str = Field(..., validation_alias=AliasChoices("path", "filename", "name"))
    content: str = ""


class DeployRequest(BaseModel):
    project_name: str
    stack: str = "python"
    dependencies: Union[List[str], str, None] = None
    start_command: Optional[str] = None
    files: List[FileEntry] = Field(default_factory=list)
    container_port: Optional[int] = None


class StopRequest(BaseModel):
    port: Optional[int] = None
    project_name: Optional[str] = None


def _resolve_default_chat_id() -> str:
    try:
        stats = _load_token_stats()
        chats = stats.get("chats") or {}
        if chats:
            return str(next(iter(chats.keys())))
    except Exception:
        pass
    try:
        _, graph = _read_work_memory_and_graph()
        for leaf in reversed(graph.get("leaves") or []):
            if leaf.get("chat_id"):
                return str(leaf["chat_id"])
    except Exception:
        pass
    return ""


def _expire_funnels_once() -> List[Dict[str, Any]]:
    now = datetime.now(timezone.utc)
    expired: List[Dict[str, Any]] = []
    with _STATE_LOCK:
        state = _load_ports_state()
        changed = False
        for p_str, entry in state.items():
            if not entry.get("funnel_port") or not entry.get("expires_at"):
                continue
            try:
                exp_dt = datetime.fromisoformat(str(entry["expires_at"]))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if now >= exp_dt:
                _tailscale_funnel_disable(entry.get("funnel_port"))
                expired.append({
                    "project_name": entry.get("project_name", f"port-{p_str}"),
                    "port": entry.get("port", p_str),
                    "ttl_minutes": entry.get("ttl_minutes", 120),
                    "chat_id": entry.get("shared_chat_id") or "",
                })
                entry.pop("funnel_port", None)
                entry.pop("public_url", None)
                entry.pop("expires_at", None)
                entry.pop("ttl_minutes", None)
                entry.pop("shared_chat_id", None)
                changed = True
        if changed:
            _save_ports_state(state)

    if expired:
        token = _get_telegram_bot_token()
        fallback_chat = _resolve_default_chat_id()
        for item in expired:
            cid = item["chat_id"] or fallback_chat
            if token and cid:
                _tg_post(
                    token,
                    "sendMessage",
                    {
                        "chat_id": cid,
                        "text": f"Auto-closed public Funnel for {item['project_name']} after {item['ttl_minutes']}m",
                    },
                )
    return expired


async def _funnel_ttl_watchdog() -> None:
    while True:
        try:
            await asyncio.sleep(300)
            await asyncio.to_thread(_expire_funnels_once)
        except asyncio.CancelledError:
            return
        except Exception:
            pass


_BOT_COMMANDS = [
    {"command": "help", "description": "Show all NightShift commands & examples"},
    {"command": "web", "description": "Search the live internet with Gemini"},
    {"command": "build", "description": "Build and deploy a live prototype app"},
    {"command": "list", "description": "List currently running prototype apps"},
    {"command": "share", "description": "Create a 2-hour public link for a prototype"},
    {"command": "unshare", "description": "Close a prototype public link (private only)"},
    {"command": "stop", "description": "Stop and remove a running prototype"},
    {"command": "rss", "description": "Full RSS Flywheel (scan + scrape + pitch + hook)"},
    {"command": "rss_only", "description": "Quick RSS headlines scan only"},
    {"command": "scholar", "description": "Search & index 15 academic papers"},
    {"command": "scrape", "description": "Scrape & summarize any webpage URL"},
    {"command": "audit", "description": "Audit a website tech stack & how to replicate it"},
    {"command": "linkedin", "description": "Draft or edit a LinkedIn post (preview first)"},
    {"command": "post", "description": "Confirm & publish your pending LinkedIn draft"},
    {"command": "health", "description": "System health card (GPU, Qdrant, containers)"},
    {"command": "memory", "description": "Recap recent shared memory & history"},
    {"command": "improve", "description": "Update Ustaad tone, rules, or n8n workflows"},
    {"command": "rollback", "description": "Undo the last self-improvement change"},
]


def _sync_telegram_commands() -> bool:
    token = _get_telegram_bot_token()
    if not token:
        return False
    res = _tg_post(token, "setMyCommands", {"commands": _BOT_COMMANDS})
    return bool(res.get("ok"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await asyncio.to_thread(_sync_telegram_commands)
    await asyncio.to_thread(_cleanup_orphaned_progress_bubbles)
    task = asyncio.create_task(_funnel_ttl_watchdog())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="NightShift Deploy Runner", version="1.1.0", lifespan=lifespan)


@app.middleware("http")
async def require_internal_token(request: Request, call_next):
    if request.method == "GET" and request.url.path == "/health":
        return await call_next(request)
    provided = request.headers.get("X-NightShift-Token") or ""
    if not provided or not hmac.compare_digest(
        provided.encode("utf-8"),
        RUNNER_INTERNAL_TOKEN.encode("utf-8"),
    ):
        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    return await call_next(request)


@app.get("/health")
def health() -> Dict[str, Any]:
    docker_ok = False
    docker_error: Optional[str] = None
    active_count = 0

    try:
        client = docker.from_env()
        client.ping()
        docker_ok = True
        with _STATE_LOCK:
            state = _reconcile_state(client, _load_ports_state())
            active_count = len(state)
    except Exception as exc:
        docker_error = str(exc)

    tailscale_configured = False
    try:
        get_tailscale_bind_ip()
        tailscale_configured = True
    except HTTPException:
        tailscale_configured = False

    return {
        "status": "ok" if docker_ok else "degraded",
        "docker_connected": docker_ok,
        "docker_error": docker_error,
        "tailscale_ip_configured": tailscale_configured,
        "active_deployments": active_count,
        "port_range": f"{PORT_MIN}-{PORT_MAX}",
    }


@app.get("/list")
def list_deployments() -> Dict[str, Any]:
    client = get_docker_client()
    with _STATE_LOCK:
        state = _reconcile_state(client, _load_ports_state())
        deployments = sorted(state.values(), key=lambda x: int(x.get("port", 0)))
    return {
        "count": len(deployments),
        "deployments": deployments,
    }


@app.post("/deploy")
def deploy_prototype(req: DeployRequest) -> Dict[str, Any]:
    bind_ip = get_tailscale_bind_ip()
    slug = sanitize_project_name(req.project_name)
    project_dir = PROTOTYPES_DIR / slug
    written_files = _write_project_files(project_dir, req.files)
    deps = _normalize_dependencies(req.dependencies)
    image, container_port, full_cmd = _resolve_stack_config(
        stack=req.stack,
        start_command=req.start_command,
        dependencies=deps,
        written_files=written_files,
        explicit_port=req.container_port,
    )

    client = get_docker_client()
    try:
        _ensure_image(client, image)
    except DockerException as exc:
        raise HTTPException(status_code=500, detail=f"Failed to pull image '{image}': {exc}") from exc

    with _STATE_LOCK:
        state = _reconcile_state(client, _load_ports_state())

        # Replace existing running prototype with the same project_name
        existing_ports = [p for p, info in state.items() if info.get("project_name") == slug]
        for old_port in existing_ports:
            _stop_container_best_effort(client, state[old_port])
            del state[old_port]

        ts_available = _find_tailscale_exe() is not None
        docker_bind_ip = "127.0.0.1" if ts_available else bind_ip
        host_port = _pick_free_port(docker_bind_ip, state)
        container_name = f"nightshift-proto-{slug}-{host_port}"

        try:
            container = client.containers.run(
                image=image,
                command=["sh", "-c", full_cmd],
                name=container_name,
                detach=True,
                auto_remove=True,
                mem_limit="512m",
                working_dir="/app",
                volumes={str(project_dir): {"bind": "/app", "mode": "rw"}},
                ports={f"{container_port}/tcp": (docker_bind_ip, host_port)},
                environment={
                    "PORT": str(container_port),
                    "HOST": "0.0.0.0",
                },
                labels={
                    "nightshift.managed": "true",
                    "nightshift.project": slug,
                    "nightshift.port": str(host_port),
                },
            )
        except DockerException as exc:
            _save_ports_state(state)
            raise HTTPException(status_code=500, detail=f"Failed to start container: {exc}") from exc

        raw_url = f"http://{docker_bind_ip}:{host_port}"
        ts_tcp_url = _tailscale_serve_enable(docker_bind_ip, bind_ip, host_port) if ts_available else None
        url = ts_tcp_url or f"http://{bind_ip}:{host_port}"

        # If no phone/peer is joined to this tailnet yet, auto-open a 120m expiring Funnel HTTPS link
        # so the user can still open their freshly built prototype on their phone immediately.
        funnel_port_used: Optional[int] = None
        public_url_auto: Optional[str] = None
        expires_at_auto: Optional[str] = None
        ttl_auto: Optional[int] = None
        if ts_available and not _has_other_tailscale_peers():
            used_fp = {int(e["funnel_port"]) for e in state.values() if e.get("funnel_port")}
            free_fp = next((fp for fp in _FUNNEL_PORTS if fp not in used_fp), None)
            if free_fp is not None:
                try:
                    public_url_auto = _tailscale_funnel_enable(docker_bind_ip, host_port, free_fp)
                    if public_url_auto:
                        funnel_port_used = free_fp
                        ttl_auto = 120
                        expires_at_auto = (datetime.now(timezone.utc) + timedelta(minutes=ttl_auto)).isoformat()
                        url = public_url_auto
                except Exception:
                    pass

        entry = {
            "project_name": slug,
            "stack": req.stack,
            "image": image,
            "port": host_port,
            "container_port": container_port,
            "bind_ip": bind_ip,
            "url": url,
            "raw_url": raw_url,
            "container_id": container.id[:12],
            "container_name": container_name,
            "project_dir": str(project_dir),
            "files_written": written_files,
            "deployed_at": datetime.now(timezone.utc).isoformat(),
            "status": "running",
        }
        if funnel_port_used and public_url_auto:
            entry["funnel_port"] = funnel_port_used
            entry["public_url"] = public_url_auto
            entry["ttl_minutes"] = ttl_auto
            entry["expires_at"] = expires_at_auto
        state[str(host_port)] = entry
        _save_ports_state(state)

        return {
            **entry,
            "status": "deployed",
        }


@app.post("/stop")
def stop_prototype(req: StopRequest) -> Dict[str, Any]:
    if req.port is None and not req.project_name:
        raise HTTPException(status_code=400, detail="Provide either 'port' or 'project_name'.")

    slug = sanitize_project_name(req.project_name) if req.project_name else None
    client = get_docker_client()

    with _STATE_LOCK:
        state = _load_ports_state()
        matched_keys: List[str] = []

        for port_str, entry in state.items():
            port_match = req.port is not None and str(req.port) == port_str
            name_match = slug is not None and entry.get("project_name") == slug
            if port_match or name_match:
                matched_keys.append(port_str)

        stopped_entries: List[Dict[str, Any]] = []
        for key in matched_keys:
            entry = state.pop(key)
            _stop_container_best_effort(client, entry)
            stopped_entries.append(entry)

        # Also clean up any matching labeled containers not tracked in ports.json
        label_filters = ["nightshift.managed=true"]
        if slug:
            label_filters.append(f"nightshift.project={slug}")
        if req.port is not None:
            label_filters.append(f"nightshift.port={req.port}")

        try:
            matching_containers = client.containers.list(
                all=True,
                filters={"label": label_filters},
                ignore_removed=True,
            )
        except NotFound:
            matching_containers = []

        for container in matching_containers:
            cid = container.id[:12]
            if not any(e.get("container_id") == cid for e in stopped_entries):
                try:
                    container.stop(timeout=5)
                except APIError:
                    pass
                try:
                    container.remove(force=True)
                except (NotFound, APIError):
                    pass
                stopped_entries.append(
                    {
                        "container_id": cid,
                        "container_name": container.name,
                        "project_name": container.labels.get("nightshift.project"),
                        "port": container.labels.get("nightshift.port"),
                    }
                )

        _save_ports_state(state)

    if not stopped_entries:
        raise HTTPException(status_code=404, detail="No matching running prototype found.")

    return {
        "status": "stopped",
        "stopped": stopped_entries,
    }


class ShareRequest(BaseModel):
    port: Optional[int] = None
    project_name: Optional[str] = None
    ttl_minutes: int = 120
    chat_id: Optional[str] = None


@app.post("/share")
def share_prototype_publicly(req: ShareRequest) -> Dict[str, Any]:
    slug = sanitize_project_name(req.project_name) if req.project_name else None
    ttl = max(1, min(1440, int(req.ttl_minutes or 120)))
    client = get_docker_client()

    with _STATE_LOCK:
        state = _reconcile_state(client, _load_ports_state())
        target_key: Optional[str] = None
        for p_str, entry in state.items():
            if req.port is not None and str(req.port) == p_str:
                target_key = p_str
                break
            if slug and entry.get("project_name") == slug:
                target_key = p_str
                break
        if target_key is None and len(state) == 1 and not slug and req.port is None:
            target_key = next(iter(state.keys()))

        if target_key is None:
            raise HTTPException(status_code=404, detail="No matching running prototype found to share.")

        entry = state[target_key]
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=ttl)).isoformat()
        if entry.get("public_url") and entry.get("funnel_port"):
            entry["ttl_minutes"] = ttl
            entry["expires_at"] = expires_at
            if req.chat_id:
                entry["shared_chat_id"] = str(req.chat_id)
            state[target_key] = entry
            _save_ports_state(state)
            return {
                "status": "already_shared",
                "project_name": entry["project_name"],
                "port": entry["port"],
                "funnel_port": entry["funnel_port"],
                "public_url": entry["public_url"],
                "private_url": entry["url"],
                "ttl_minutes": ttl,
                "expires_at": expires_at,
            }

        used_funnel_ports = {int(e["funnel_port"]) for e in state.values() if e.get("funnel_port")}
        free_funnel = next((fp for fp in _FUNNEL_PORTS if fp not in used_funnel_ports), None)
        if free_funnel is None:
            raise HTTPException(
                status_code=503,
                detail="All 3 public Tailscale Funnel slots (8443, 10000, 443) are currently in use. Unshare one first.",
            )

        proto_port = int(entry["port"])
        public_url = _tailscale_funnel_enable("127.0.0.1", proto_port, free_funnel)
        if not public_url:
            raise HTTPException(status_code=500, detail="Could not create public Tailscale Funnel URL.")

        entry["funnel_port"] = free_funnel
        entry["public_url"] = public_url
        entry["ttl_minutes"] = ttl
        entry["expires_at"] = expires_at
        if req.chat_id:
            entry["shared_chat_id"] = str(req.chat_id)
        state[target_key] = entry
        _save_ports_state(state)

    return {
        "status": "shared",
        "project_name": entry["project_name"],
        "port": entry["port"],
        "funnel_port": free_funnel,
        "public_url": public_url,
        "private_url": entry["url"],
        "ttl_minutes": ttl,
        "expires_at": expires_at,
    }


@app.post("/unshare")
def unshare_prototype(req: ShareRequest) -> Dict[str, Any]:
    slug = sanitize_project_name(req.project_name) if req.project_name else None
    client = get_docker_client()

    with _STATE_LOCK:
        state = _reconcile_state(client, _load_ports_state())
        unshared: List[Dict[str, Any]] = []

        for p_str, entry in state.items():
            if not entry.get("funnel_port"):
                continue
            match_all = (req.port is None and not slug)
            match_port = (req.port is not None and str(req.port) == p_str)
            match_name = (slug is not None and entry.get("project_name") == slug)
            if match_all or match_port or match_name:
                _tailscale_funnel_disable(entry.get("funnel_port"))
                unshared.append({
                    "project_name": entry["project_name"],
                    "port": entry["port"],
                    "old_public_url": entry.get("public_url"),
                })
                entry.pop("funnel_port", None)
                entry.pop("public_url", None)
                entry.pop("expires_at", None)
                entry.pop("ttl_minutes", None)
                entry.pop("shared_chat_id", None)

        _save_ports_state(state)

    if not unshared:
        # Also turn off any stray funnel ports if user asked to unshare with no args
        if req.port is None and not slug:
            for fp in _FUNNEL_PORTS:
                _tailscale_funnel_disable(fp)
            return {"status": "unshared", "unshared": [{"project_name": "all", "port": "all"}]}
        raise HTTPException(status_code=404, detail="No shared public link found for that prototype.")

    return {
        "status": "unshared",
        "unshared": unshared,
    }


# ---------------------------------------------------------------------------
# Shared Graph Memory Engine (single source of truth: C:\NightShift\docs\WORK_MEMORY.md)
# ---------------------------------------------------------------------------


def _get_secret_value(key: str) -> str:
    val = (os.environ.get(key) or "").strip()
    if not val:
        path = _secrets_path()
        if path.is_file():
            val = (dotenv_values(path).get(key) or "").strip()
    return val


def _empty_graph() -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "next_seq": 1,
        "leaves": [],
        "edges": [],
    }


def _read_work_memory_and_graph() -> tuple[str, Dict[str, Any]]:
    if not WORK_MEMORY_FILE.is_file():
        return "# NightShift — Living Work Memory\n", _empty_graph()

    text = WORK_MEMORY_FILE.read_text(encoding="utf-8")
    graph = _empty_graph()

    m = re.search(
        re.escape(GRAPH_JSON_START) + r".*?```json\s*(\{.*?\})\s*```.*?" + re.escape(GRAPH_JSON_END),
        text,
        flags=re.DOTALL,
    )
    if m:
        try:
            loaded = json.loads(m.group(1))
            if isinstance(loaded, dict) and isinstance(loaded.get("leaves"), list):
                graph = loaded
                graph.setdefault("schema_version", 1)
                graph.setdefault("edges", [])
                graph.setdefault("next_seq", len(graph["leaves"]) + 1)
        except json.JSONDecodeError:
            pass

    if GRAPH_SECTION_START in text:
        base_doc = text.split(GRAPH_SECTION_START, 1)[0].rstrip()
    else:
        base_doc = text.rstrip()

    return base_doc, graph


def _render_graph_tree(leaves: List[Dict[str, Any]]) -> str:
    if not leaves:
        return "root\n└── (no workflow leaflets recorded yet)"

    by_id = {leaf["leaf_id"]: leaf for leaf in leaves if "leaf_id" in leaf}
    children_map: Dict[str, List[Dict[str, Any]]] = {}
    roots: List[Dict[str, Any]] = []

    for leaf in leaves:
        parent_id = leaf.get("parent_id") or "root"
        if parent_id != "root" and parent_id in by_id and parent_id != leaf["leaf_id"]:
            children_map.setdefault(parent_id, []).append(leaf)
        else:
            roots.append(leaf)

    lines: List[str] = ["root"]

    def _fmt_leaf(leaf: Dict[str, Any]) -> str:
        lid = leaf.get("leaf_id", "?")
        wf = leaf.get("workflow", "system")
        branch = leaf.get("branch", "root")
        title = (leaf.get("title") or "").strip()
        summary_short = (leaf.get("summary") or "").replace("\n", " ").strip()
        if len(summary_short) > 120:
            summary_short = summary_short[:117] + "..."
        ts = (leaf.get("timestamp") or "")[:19].replace("T", " ")
        label = f"[{lid}] ({wf}) {branch}"
        if title:
            label += f" — {title}"
        if summary_short:
            label += f": {summary_short}"
        if ts:
            label += f" [{ts}Z]"
        return label

    def _walk(nodes: List[Dict[str, Any]], prefix: str) -> None:
        for idx, node in enumerate(nodes):
            is_last = idx == len(nodes) - 1
            connector = "└── " if is_last else "├── "
            lines.append(f"{prefix}{connector}{_fmt_leaf(node)}")
            kids = children_map.get(node["leaf_id"], [])
            if kids:
                next_prefix = prefix + ("    " if is_last else "│   ")
                _walk(kids, next_prefix)

    # Render the most recent 40 root branches in the readable ASCII tree
    _walk(roots[-40:], "")
    return "\n".join(lines)


def _write_work_memory_with_graph(base_doc: str, graph: Dict[str, Any]) -> None:
    WORK_MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    graph["updated_at"] = datetime.now(timezone.utc).isoformat()
    tree_text = _render_graph_tree(graph.get("leaves", []))
    graph_json_str = json.dumps(graph, indent=2, ensure_ascii=False)

    section = (
        f"\n\n{GRAPH_SECTION_START}\n"
        "## 6. Shared Memory Graph (Workflow Leaflets)\n\n"
        "This live graph inside `WORK_MEMORY.md` is updated automatically by the **Orchestrator (Jarvis)**, "
        "**Builder**, **Scholar**, and **Content Scraper** workflows so every workflow shares the same memory "
        "and communicates via parent/child leaflets.\n\n"
        "```text\n"
        f"{tree_text}\n"
        "```\n\n"
        f"{GRAPH_JSON_START}\n"
        "```json\n"
        f"{graph_json_str}\n"
        "```\n"
        f"{GRAPH_JSON_END}\n"
        f"{GRAPH_SECTION_END}\n"
    )

    tmp_path = WORK_MEMORY_FILE.with_suffix(".md.tmp")
    tmp_path.write_text(base_doc.rstrip() + section, encoding="utf-8")
    tmp_path.replace(WORK_MEMORY_FILE)


class MemoryLeafRequest(BaseModel):
    workflow: str = "orchestrator"
    branch: str = "root/orchestrator"
    leaf_type: str = "note"
    title: str = ""
    summary: str = ""
    parent_id: Optional[str] = "root"
    related_ids: List[str] = Field(default_factory=list)
    chat_id: Optional[str] = None
    data: Dict[str, Any] = Field(default_factory=dict)


@app.post("/memory/leaf")
def add_memory_leaf(req: MemoryLeafRequest) -> Dict[str, Any]:
    with _MEMORY_LOCK:
        base_doc, graph = _read_work_memory_and_graph()
        seq = int(graph.get("next_seq", len(graph.get("leaves", [])) + 1))
        leaf_id = f"leaf-{seq:04d}"
        graph["next_seq"] = seq + 1

        parent_id = (req.parent_id or "root").strip() or "root"
        branch_clean = re.sub(r"[^a-zA-Z0-9/._-]+", "-", (req.branch or "root").strip().lower()).strip("/")
        if not branch_clean.startswith("root"):
            branch_clean = f"root/{branch_clean}"

        leaf = {
            "leaf_id": leaf_id,
            "parent_id": parent_id,
            "related_ids": [str(r).strip() for r in req.related_ids if str(r).strip()],
            "workflow": (req.workflow or "orchestrator").strip().lower(),
            "branch": branch_clean,
            "leaf_type": (req.leaf_type or "note").strip().lower(),
            "title": (req.title or "").strip()[:160],
            "summary": (req.summary or "").strip()[:1200],
            "chat_id": str(req.chat_id) if req.chat_id not in (None, "") else "",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": req.data or {},
        }

        leaves: List[Dict[str, Any]] = graph.setdefault("leaves", [])
        edges: List[Dict[str, Any]] = graph.setdefault("edges", [])
        leaves.append(leaf)
        edges.append({"from": parent_id, "to": leaf_id, "relation": "child"})
        for rel in leaf["related_ids"]:
            edges.append({"from": rel, "to": leaf_id, "relation": "related"})

        if len(leaves) > MAX_GRAPH_LEAVES:
            leaves = leaves[-MAX_GRAPH_LEAVES:]
            valid_ids = {item["leaf_id"] for item in leaves}
            valid_ids.add("root")
            edges = [e for e in edges if e.get("to") in valid_ids and e.get("from") in valid_ids]
            graph["leaves"] = leaves
            graph["edges"] = edges

        _write_work_memory_with_graph(base_doc, graph)

    # Auto-prune Qdrant in background if storage exceeds configured qdrant_max_mb (default 1 GB)
    try:
        stats = _get_qdrant_stats()
        if stats["storage_mb"] > stats["max_mb"]:
            threading.Thread(target=prune_qdrant_memory, daemon=True).start()
    except Exception:
        pass

    return {
        "status": "recorded",
        "leaf_id": leaf_id,
        "leaf": leaf,
        "total_leaves": len(graph["leaves"]),
    }


@app.get("/memory/graph")
def get_memory_graph(
    workflow: Optional[str] = Query(default=None),
    branch: Optional[str] = Query(default=None),
    chat_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> Dict[str, Any]:
    with _MEMORY_LOCK:
        _, graph = _read_work_memory_and_graph()

    leaves = list(graph.get("leaves", []))
    if workflow:
        wf_low = workflow.strip().lower()
        leaves = [l for l in leaves if l.get("workflow") == wf_low]
    if branch:
        b_low = branch.strip().lower()
        leaves = [l for l in leaves if b_low in (l.get("branch") or "").lower()]
    if chat_id:
        leaves = [l for l in leaves if not l.get("chat_id") or l.get("chat_id") == str(chat_id)]

    leaves = leaves[-limit:]
    ids = {l["leaf_id"] for l in leaves}
    edges = [e for e in graph.get("edges", []) if e.get("to") in ids or e.get("from") in ids]
    branches = sorted({l.get("branch", "root") for l in leaves})

    return {
        "updated_at": graph.get("updated_at"),
        "count": len(leaves),
        "branches": branches,
        "leaves": leaves,
        "edges": edges,
    }


@app.get("/memory/context")
def get_memory_context(
    chat_id: Optional[str] = Query(default=None),
    query: Optional[str] = Query(default=None),
    limit: int = Query(default=15, ge=1, le=50),
) -> Dict[str, Any]:
    with _MEMORY_LOCK:
        _, graph = _read_work_memory_and_graph()

    all_leaves = list(graph.get("leaves", []))
    if chat_id:
        filtered = [l for l in all_leaves if not l.get("chat_id") or l.get("chat_id") == str(chat_id)]
    else:
        filtered = all_leaves
    recent = filtered[-limit:]

    active_prototypes: List[Dict[str, Any]] = []
    try:
        client = docker.from_env()
        with _STATE_LOCK:
            state = _reconcile_state(client, _load_ports_state())
            active_prototypes = sorted(state.values(), key=lambda x: int(x.get("port", 0)))
    except Exception:
        pass

    qdrant_hits: List[Dict[str, Any]] = []
    if query and query.strip():
        try:
            emb_req = urllib.request.Request(
                "http://127.0.0.1:11434/api/embed",
                data=json.dumps({"model": "nomic-embed-text", "input": query.strip()[:1000]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(emb_req, timeout=15) as er:
                emb_data = json.loads(er.read().decode("utf-8"))
            vec = (emb_data.get("embeddings") or [[]])[0]
            if vec:
                q_req = urllib.request.Request(
                    "http://127.0.0.1:6333/collections/nightshift_memory/points/search",
                    data=json.dumps({"vector": vec, "limit": 5, "with_payload": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(q_req, timeout=10) as qr:
                    q_data = json.loads(qr.read().decode("utf-8"))
                for hit in q_data.get("result") or []:
                    payload = hit.get("payload") or {}
                    meta = payload.get("metadata") or {}
                    content_txt = str(payload.get("content") or payload.get("text") or "").strip()
                    qdrant_hits.append(
                        {
                            "score": round(float(hit.get("score") or 0.0), 3),
                            "source_agent": meta.get("source_agent") or payload.get("source_agent") or "",
                            "title": meta.get("title") or payload.get("title") or "",
                            "url": meta.get("url") or payload.get("url") or "",
                            "excerpt": content_txt[:300],
                        }
                    )
        except Exception:
            pass

    lines: List[str] = []
    cfg = _load_jarvis_config()
    profile = cfg.get("project_profile") or {}
    if profile:
        lines.append("=== OWNER PROJECT PROFILE ===")
        if profile.get("project_name"):
            lines.append(f"- Project: {profile['project_name']}")
        if profile.get("github_repo"):
            lines.append(f"- GitHub Repo: {profile['github_repo']}")
        if profile.get("summary"):
            lines.append(f"- Overview: {profile['summary']}")
        lines.append("")

    lines.append("=== ACTIVE DEPLOYED PROTOTYPES ===")
    if active_prototypes:
        for p in active_prototypes:
            lines.append(f"- {p.get('project_name')} ({p.get('stack')}) on port {p.get('port')} -> {p.get('url')}")
    else:
        lines.append("- None currently running.")

    if qdrant_hits:
        lines.append("\n=== SEMANTIC QDRANT MEMORY MATCHES (nightshift_memory) ===")
        for h in qdrant_hits:
            lines.append(
                f"- (score={h['score']}, {h['source_agent']}) {h['title']}"
                + (f" [{h['url']}]" if h["url"] else "")
                + f": {h['excerpt']}"
            )

    lines.append("\n=== SHARED WORK_MEMORY.md GRAPH LEAFLETS (OLDEST TO NEWEST) ===")
    if recent:
        for leaf in recent:
            lid = leaf.get("leaf_id")
            pid = leaf.get("parent_id", "root")
            wf = leaf.get("workflow")
            branch = leaf.get("branch")
            title = leaf.get("title") or ""
            summary = leaf.get("summary") or ""
            ts = (leaf.get("timestamp") or "")[:19].replace("T", " ") + "Z"
            line = f"- [{lid} <- {pid}] ({wf} | {branch} | {ts}) {title}: {summary}"
            extra = leaf.get("data") or {}
            extras_compact = []
            for key in ("url", "target_url", "project_name", "port", "search_query", "postTitle", "status"):
                if extra.get(key):
                    extras_compact.append(f"{key}={extra[key]}")
            if isinstance(extra.get("papers"), list) and extra["papers"]:
                paper_titles = "; ".join(
                    f"{p.get('title')} ({p.get('year')})" for p in extra["papers"][:3]
                )
                extras_compact.append(f"papers=[{paper_titles}]")
            if extras_compact:
                line += " | " + ", ".join(extras_compact)
            lines.append(line)
    else:
        lines.append("- No workflow leaflets recorded yet.")

    return {
        "updated_at": graph.get("updated_at"),
        "leaf_count": len(recent),
        "qdrant_hit_count": len(qdrant_hits),
        "active_prototypes": active_prototypes,
        "qdrant_hits": qdrant_hits,
        "recent_leaves": recent,
        "jarvis_config": _load_jarvis_config(),
        "jarvis_persona_prompt": _build_jarvis_persona_block(_load_jarvis_config()),
        "memory_stats": _get_qdrant_stats(),
        "context_text": "\n".join(lines),
    }


# ---------------------------------------------------------------------------
# Zero-Exposure Telegram Polling Endpoint (Option B)
# Keeps bot token strictly local on host; n8n polls this endpoint on a schedule.
# ---------------------------------------------------------------------------


def _load_telegram_offset() -> int:
    if not TELEGRAM_STATE_FILE.is_file():
        return 0
    try:
        data = json.loads(TELEGRAM_STATE_FILE.read_text(encoding="utf-8"))
        return int(data.get("next_offset", 0))
    except (OSError, ValueError, json.JSONDecodeError):
        return 0


def _save_telegram_offset(next_offset: int) -> None:
    TELEGRAM_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = TELEGRAM_STATE_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(
            {
                "next_offset": next_offset,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    tmp_path.replace(TELEGRAM_STATE_FILE)


_PENDING_LEASE_SECONDS = 240
_PENDING_MAX_ATTEMPTS = 2


def _load_pending_messages() -> Dict[str, Dict[str, Any]]:
    if not PENDING_MESSAGES_FILE.is_file():
        return {}
    try:
        data = json.loads(PENDING_MESSAGES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _save_pending_messages(pending: Dict[str, Dict[str, Any]]) -> None:
    PENDING_MESSAGES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PENDING_MESSAGES_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pending, indent=2), encoding="utf-8")
    tmp.replace(PENDING_MESSAGES_FILE)


def _cleanup_orphaned_progress_bubbles() -> None:
    """On runner startup, remove any Telegram progress bubble left behind by a prior crash/restart."""
    token = _get_telegram_bot_token()
    with _TELEGRAM_LOCK:
        pending = _load_pending_messages()
        changed = False
        for entry in pending.values():
            mid = entry.get("progress_message_id")
            cid = entry.get("chat_id")
            if mid and cid:
                if token:
                    _tg_post(token, "deleteMessage", {"chat_id": cid, "message_id": mid})
                entry["progress_message_id"] = None
                changed = True
        if changed:
            _save_pending_messages(pending)


@app.get("/telegram/poll")
def poll_telegram_updates(limit: int = Query(default=20, ge=1, le=100)) -> Dict[str, Any]:
    token = _get_telegram_bot_token()
    if not token:
        raise HTTPException(
            status_code=500,
            detail="Telegram bot token (TELEGRAM_BOT_TOKEN) is not configured in secrets.env.",
        )

    now = time.time()
    with _TELEGRAM_LOCK:
        pending = _load_pending_messages()
        pending_changed = False
        messages: List[Dict[str, Any]] = []

        # 1. Auto-replay any unacknowledged messages whose lease expired (e.g., Docker/n8n restarted mid-flight)
        expired_ids = [uid for uid, entry in pending.items() if float(entry.get("lease_until") or 0) <= now]
        for uid_key in expired_ids:
            entry = pending.get(uid_key)
            if not entry:
                continue
            old_mid = entry.get("progress_message_id")
            if old_mid and entry.get("chat_id"):
                _tg_post(token, "deleteMessage", {"chat_id": entry["chat_id"], "message_id": old_mid})
                entry["progress_message_id"] = None

            attempts = int(entry.get("attempts") or 1)
            if attempts < _PENDING_MAX_ATTEMPTS:
                entry["attempts"] = attempts + 1
                entry["lease_until"] = now + _PENDING_LEASE_SECONDS
                pending_changed = True
                retry_msg = dict(entry.get("message") or {})
                if retry_msg:
                    retry_msg["is_retry"] = True
                    messages.append(retry_msg)
            else:
                cid = entry.get("chat_id")
                pending.pop(uid_key, None)
                pending_changed = True
                if cid:
                    _tg_post(
                        token,
                        "sendMessage",
                        {
                            "chat_id": cid,
                            "text": "Sorry - that last request was interrupted by a server restart and could not finish after retrying. Please resend it if you still need it.",
                        },
                    )

        # 2. Poll Telegram for new updates
        offset = _load_telegram_offset()
        params: Dict[str, Any] = {
            "timeout": 0,
            "limit": limit,
            "allowed_updates": json.dumps(["message"]),
        }
        if offset > 0:
            params["offset"] = offset

        url = f"https://api.telegram.org/bot{token}/getUpdates?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace").replace(token, "<REDACTED>")
            if pending_changed:
                _save_pending_messages(pending)
            raise HTTPException(status_code=502, detail=f"Telegram API error ({exc.code}): {err_body}") from exc
        except Exception as exc:
            if pending_changed:
                _save_pending_messages(pending)
            raise HTTPException(
                status_code=502,
                detail=f"Telegram poll failed: {str(exc).replace(token, '<REDACTED>')}",
            ) from exc

        if not payload.get("ok"):
            if pending_changed:
                _save_pending_messages(pending)
            raise HTTPException(status_code=502, detail="Telegram getUpdates returned ok=false.")

        updates = payload.get("result") or []
        max_update_id = offset - 1

        for upd in updates:
            uid = int(upd.get("update_id", 0))
            if uid > max_update_id:
                max_update_id = uid
            msg = upd.get("message") or {}
            chat = msg.get("chat") or {}
            sender = msg.get("from") or {}
            if not chat.get("id"):
                continue

            text = (msg.get("text") or msg.get("caption") or "").strip()
            voice = msg.get("voice") or msg.get("audio")
            photos = msg.get("photo") or []

            if voice and voice.get("file_id"):
                msg_type = "voice"
                voice_file_id = str(voice["file_id"])
                voice_duration = int(voice.get("duration") or 0)
                photo_file_id = ""
            elif isinstance(photos, list) and photos:
                msg_type = "photo"
                voice_file_id = ""
                voice_duration = 0
                photo_file_id = str(photos[-1].get("file_id") or "")
            elif text:
                msg_type = "text"
                voice_file_id = ""
                voice_duration = 0
                photo_file_id = ""
            else:
                continue

            msg_obj = {
                "update_id": uid,
                "chat_id": str(chat["id"]),
                "username": sender.get("username") or sender.get("first_name") or "Boss",
                "message_type": msg_type,
                "text": text,
                "voice_file_id": voice_file_id,
                "voice_duration": voice_duration,
                "photo_file_id": photo_file_id,
                "date": msg.get("date"),
                "is_retry": False,
            }
            messages.append(msg_obj)
            pending[str(uid)] = {
                "update_id": uid,
                "chat_id": msg_obj["chat_id"],
                "attempts": 1,
                "lease_until": now + _PENDING_LEASE_SECONDS,
                "progress_message_id": None,
                "message": msg_obj,
            }
            pending_changed = True

        if updates and max_update_id >= offset:
            _save_telegram_offset(max_update_id + 1)
        if pending_changed:
            _save_pending_messages(pending)

    return {
        "status": "ok",
        "count": len(messages),
        "next_offset": _load_telegram_offset(),
        "messages": messages,
    }


class TelegramAckRequest(BaseModel):
    update_id: Union[int, str]


@app.post("/telegram/ack")
def ack_telegram_message(req: TelegramAckRequest) -> Dict[str, Any]:
    uid_key = str(req.update_id).strip()
    with _TELEGRAM_LOCK:
        pending = _load_pending_messages()
        removed = pending.pop(uid_key, None) is not None
        if removed:
            _save_pending_messages(pending)
        remaining = len(pending)
    return {
        "status": "acked" if removed else "not_found",
        "update_id": uid_key,
        "remaining_pending": remaining,
    }


# ---------------------------------------------------------------------------
# Live Telegram Progress Indicator ("typing..." + live elapsed-seconds counter)
# ---------------------------------------------------------------------------

_PROGRESS_DOTS = [".", "..", "..."]
_PROGRESS_TICK_SECONDS = 5
_PROGRESS_MAX_SECONDS = 300


def _tg_post(token: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {"ok": False}


def _progress_ticker_loop(progress_id: str, token: str) -> None:
    tick = 0
    while True:
        with _PROGRESS_LOCK:
            sess = _PROGRESS_SESSIONS.get(progress_id)
            if not sess:
                return
            stop_ev: threading.Event = sess["stop_event"]
        if stop_ev.wait(_PROGRESS_TICK_SECONDS):
            return

        with _PROGRESS_LOCK:
            sess = _PROGRESS_SESSIONS.get(progress_id)
            if not sess or sess["stop_event"].is_set():
                return
            elapsed = int(time.time() - sess["started_at"])
            chat_id = sess["chat_id"]
            message_id = sess["message_id"]
            stage = sess["stage"]

        if elapsed >= _PROGRESS_MAX_SECONDS:
            with _PROGRESS_LOCK:
                _PROGRESS_SESSIONS.pop(progress_id, None)
            if message_id:
                _tg_post(
                    token,
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "text": f"[!] Ustaad timed out waiting for a workflow after {elapsed}s.",
                    },
                )
            return

        tick += 1
        dots = _PROGRESS_DOTS[tick % len(_PROGRESS_DOTS)]
        clean_stage = stage.rstrip(".")
        _tg_post(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})
        if message_id:
            _tg_post(
                token,
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": f"{clean_stage}{dots} ({elapsed}s)",
                },
            )


class ProgressStartRequest(BaseModel):
    chat_id: str
    stage: str = "Got your message - on it"
    update_id: Optional[Union[int, str]] = None


class ProgressUpdateRequest(BaseModel):
    progress_id: str
    stage: str


class ProgressStopRequest(BaseModel):
    progress_id: str
    delete_message: bool = True
    final_text: Optional[str] = None


@app.post("/telegram/progress/start")
def start_telegram_progress(req: ProgressStartRequest) -> Dict[str, Any]:
    token = _get_telegram_bot_token()
    if not token or not req.chat_id:
        return {"status": "skipped", "progress_id": "", "message_id": None}

    _tg_post(token, "sendChatAction", {"chat_id": req.chat_id, "action": "typing"})
    clean_stage = req.stage.rstrip(".")
    sent = _tg_post(
        token,
        "sendMessage",
        {
            "chat_id": req.chat_id,
            "text": f"{clean_stage}...",
            "disable_notification": True,
        },
    )
    message_id = (sent.get("result") or {}).get("message_id")
    if req.update_id is not None and message_id:
        with _TELEGRAM_LOCK:
            pending = _load_pending_messages()
            entry = pending.get(str(req.update_id))
            if entry:
                entry["progress_message_id"] = message_id
                _save_pending_messages(pending)
    progress_id = uuid.uuid4().hex[:12]
    started_at = time.time()
    stop_event = threading.Event()

    with _PROGRESS_LOCK:
        _PROGRESS_SESSIONS[progress_id] = {
            "progress_id": progress_id,
            "chat_id": str(req.chat_id),
            "message_id": message_id,
            "stage": req.stage,
            "started_at": started_at,
            "stop_event": stop_event,
        }

    thread = threading.Thread(
        target=_progress_ticker_loop,
        args=(progress_id, token),
        daemon=True,
    )
    thread.start()

    return {
        "status": "started",
        "progress_id": progress_id,
        "message_id": message_id,
        "started_at": started_at,
    }


@app.post("/telegram/progress/update")
def update_telegram_progress(req: ProgressUpdateRequest) -> Dict[str, Any]:
    token = _get_telegram_bot_token()
    with _PROGRESS_LOCK:
        sess = _PROGRESS_SESSIONS.get(req.progress_id)
        if not sess:
            return {"status": "not_found", "progress_id": req.progress_id, "elapsed_seconds": 0}
        sess["stage"] = req.stage
        elapsed = int(time.time() - sess["started_at"])
        chat_id = sess["chat_id"]
        message_id = sess["message_id"]

    if token:
        _tg_post(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})
        if message_id:
            clean_stage = req.stage.rstrip(".")
            _tg_post(
                token,
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": f"{clean_stage}... ({elapsed}s)",
                },
            )

    return {
        "status": "updated",
        "progress_id": req.progress_id,
        "stage": req.stage,
        "elapsed_seconds": elapsed,
    }


@app.post("/telegram/progress/stop")
def stop_telegram_progress(req: ProgressStopRequest) -> Dict[str, Any]:
    token = _get_telegram_bot_token()
    with _PROGRESS_LOCK:
        sess = _PROGRESS_SESSIONS.pop(req.progress_id, None)

    if not sess:
        return {"status": "not_found", "progress_id": req.progress_id, "elapsed_seconds": 0}

    sess["stop_event"].set()
    elapsed = max(1, int(round(time.time() - sess["started_at"])))
    chat_id = sess["chat_id"]
    message_id = sess["message_id"]

    if token and message_id:
        if req.delete_message:
            _tg_post(token, "deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        elif req.final_text:
            _tg_post(
                token,
                "editMessageText",
                {"chat_id": chat_id, "message_id": message_id, "text": req.final_text},
            )

    return {
        "status": "stopped",
        "progress_id": req.progress_id,
        "elapsed_seconds": elapsed,
    }


# ---------------------------------------------------------------------------
# Jarvis Dynamic Self-Improvement Config + 1 GB Qdrant Auto-Pruner + Live Web/Gemini
# ---------------------------------------------------------------------------

_DEFAULT_JARVIS_CONFIG: Dict[str, Any] = {
    "version": 1,
    "user_nickname": "Boss",
    "gemini_web_model": "gemini-3.8-flash",
    "gemini_web_fallback_model": "gemini-3.5-flash-lite",
    "persona": (
        "You are Ustaad - a sharp, friendly, laid-back AI orchestrator. "
        "Explain things in simple technical English, use short paragraphs with blank lines between sections, "
        "**bold** for key labels, and clean bullets."
    ),
    "custom_rules": [
        "Keep the tone informal, friendly, and easy to scan on a phone.",
        "Use **bold** for headings or key terms and leave a blank line between paragraphs.",
        "Never invent URLs, papers, or running apps not present in memory or live tool results.",
    ],
    "models": {
        "orchestrator": "qwen3.5:9b",
        "rss_triage": "qwen3.5:9b",
        "linkedin": "gemma4:e4b",
        "vision": "gemma4:e4b",
        "builder": "qwen3-coder:30b",
        "scholar": "qwen3.8:27b",
        "scraper": "qwen3.8:27b",
        "web_fallback": "qwen3.5:9b",
    },
    "limits": {
        "scholar_papers": 15,
        "rss_max_items": 20,
        "qdrant_max_mb": 1024,
    },
    "rss_feeds": [
        "https://example.com/your-rss-feed.xml"
    ],
}


def _load_jarvis_config() -> Dict[str, Any]:
    with _CONFIG_LOCK:
        if not JARVIS_CONFIG_FILE.is_file():
            return json.loads(json.dumps(_DEFAULT_JARVIS_CONFIG))
        try:
            data = json.loads(JARVIS_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                merged = json.loads(json.dumps(_DEFAULT_JARVIS_CONFIG))
                merged.update(data)
                return merged
        except (OSError, json.JSONDecodeError):
            pass
        return json.loads(json.dumps(_DEFAULT_JARVIS_CONFIG))


def _save_jarvis_config(cfg: Dict[str, Any], create_backup: bool = True) -> Optional[str]:
    backup_name: Optional[str] = None
    with _CONFIG_LOCK:
        JARVIS_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if create_backup and JARVIS_CONFIG_FILE.is_file():
            CONFIG_BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            bpath = CONFIG_BACKUPS_DIR / f"jarvis_config_{ts}.json"
            bpath.write_text(JARVIS_CONFIG_FILE.read_text(encoding="utf-8"), encoding="utf-8")
            backup_name = bpath.name
        tmp = JARVIS_CONFIG_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(JARVIS_CONFIG_FILE)
    return backup_name


def _build_jarvis_persona_block(cfg: Dict[str, Any]) -> str:
    persona = str(cfg.get("persona") or _DEFAULT_JARVIS_CONFIG["persona"])
    nickname = str(cfg.get("user_nickname") or "Boss")
    rules = cfg.get("custom_rules") or []
    rules_txt = "\n".join(f"- {r}" for r in rules)
    return (
        f"{persona}\n"
        f"Address the user naturally as {nickname} when appropriate (avoid repeating greetings or slang).\n"
        f"Active Custom Rules:\n{rules_txt}"
    )


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 2)


def _get_qdrant_stats() -> Dict[str, Any]:
    cfg = _load_jarvis_config()
    max_mb = float((cfg.get("limits") or {}).get("qdrant_max_mb", 1024))
    storage_mb = _dir_size_mb(QDRANT_STORAGE_DIR)
    points_count = 0
    status = "unknown"
    try:
        with urllib.request.urlopen("http://127.0.0.1:6333/collections/nightshift_memory", timeout=5) as r:
            res = json.loads(r.read().decode("utf-8")).get("result") or {}
            points_count = int(res.get("points_count") or 0)
            status = str(res.get("status") or "ok")
    except Exception:
        pass
    return {
        "status": status,
        "points_count": points_count,
        "storage_mb": storage_mb,
        "max_mb": max_mb,
        "usage_pct": round((storage_mb / max_mb) * 100.0, 2) if max_mb > 0 else 0.0,
    }


@app.get("/config/jarvis")
def get_jarvis_config() -> Dict[str, Any]:
    cfg = _load_jarvis_config()
    return {
        "status": "ok",
        "config": cfg,
        "persona_prompt": _build_jarvis_persona_block(cfg),
        "memory_stats": _get_qdrant_stats(),
    }


class JarvisImproveRequest(BaseModel):
    persona: Optional[str] = None
    user_nickname: Optional[str] = None
    add_rules: List[str] = Field(default_factory=list)
    remove_rules: List[str] = Field(default_factory=list)
    add_rss_feeds: List[str] = Field(default_factory=list)
    remove_rss_feeds: List[str] = Field(default_factory=list)
    models: Dict[str, str] = Field(default_factory=dict)
    limits: Dict[str, Any] = Field(default_factory=dict)
    change_summary: str = ""


@app.post("/config/jarvis/apply")
def apply_jarvis_improvement(req: JarvisImproveRequest) -> Dict[str, Any]:
    cfg = _load_jarvis_config()
    changes: List[str] = []

    if req.persona and req.persona.strip():
        cfg["persona"] = req.persona.strip()
        changes.append("Updated persona tone")
    if req.user_nickname and req.user_nickname.strip():
        cfg["user_nickname"] = req.user_nickname.strip()
        changes.append(f"Updated nickname to {cfg['user_nickname']}")

    rules = list(cfg.get("custom_rules") or [])
    for r in req.add_rules:
        r_clean = str(r).strip()
        if r_clean and r_clean not in rules:
            rules.append(r_clean)
            changes.append(f"Added rule: {r_clean}")
    for r in req.remove_rules:
        r_low = str(r).strip().lower()
        before = len(rules)
        rules = [x for x in rules if r_low not in x.lower()]
        if len(rules) < before:
            changes.append(f"Removed rules matching: {r}")
    cfg["custom_rules"] = rules

    feeds = list(cfg.get("rss_feeds") or [])
    for u in req.add_rss_feeds:
        u_clean = str(u).strip()
        if u_clean.startswith(("http://", "https://")) and u_clean not in feeds:
            feeds.append(u_clean)
            changes.append(f"Added RSS feed: {u_clean}")
    for u in req.remove_rss_feeds:
        u_low = str(u).strip().lower()
        before = len(feeds)
        feeds = [x for x in feeds if u_low not in x.lower()]
        if len(feeds) < before:
            changes.append(f"Removed RSS feed matching: {u}")
    cfg["rss_feeds"] = feeds

    if req.models:
        cfg.setdefault("models", {})
        for k, v in req.models.items():
            if str(v).strip():
                cfg["models"][str(k).strip()] = str(v).strip()
                changes.append(f"Model {k} -> {v}")

    if req.limits:
        cfg.setdefault("limits", {})
        for k, v in req.limits.items():
            cfg["limits"][str(k).strip()] = v
            changes.append(f"Limit {k} -> {v}")

    cfg["version"] = int(cfg.get("version", 1)) + 1
    cfg["updated_at"] = datetime.now(timezone.utc).isoformat()
    backup_file = _save_jarvis_config(cfg, create_backup=True)

    return {
        "status": "updated",
        "version": cfg["version"],
        "backup_file": backup_file,
        "changes": changes or [req.change_summary or "Config saved"],
        "config": cfg,
    }


@app.post("/config/jarvis/rollback")
def rollback_jarvis_config() -> Dict[str, Any]:
    if not CONFIG_BACKUPS_DIR.is_dir():
        raise HTTPException(status_code=404, detail="No config backups available to roll back.")
    backups = sorted(CONFIG_BACKUPS_DIR.glob("jarvis_config_*.json"), reverse=True)
    if not backups:
        raise HTTPException(status_code=404, detail="No config backups available to roll back.")
    latest = backups[0]
    restored = json.loads(latest.read_text(encoding="utf-8"))
    _save_jarvis_config(restored, create_backup=False)
    latest.unlink(missing_ok=True)
    return {
        "status": "rolled_back",
        "restored_from": latest.name,
        "config": restored,
    }


@app.get("/memory/stats")
def memory_stats() -> Dict[str, Any]:
    return _get_qdrant_stats()


class PruneRequest(BaseModel):
    force: bool = False
    prune_ratio: float = 0.15


@app.post("/memory/prune")
def prune_qdrant_memory(req: PruneRequest = PruneRequest()) -> Dict[str, Any]:
    stats = _get_qdrant_stats()
    if not req.force and stats["storage_mb"] <= stats["max_mb"]:
        return {
            "status": "within_limit",
            "pruned_points": 0,
            **stats,
        }

    # Scroll points and delete oldest by metadata.ingested_at
    points: List[tuple[str, Any]] = []
    next_offset: Any = None
    for _ in range(50):
        body: Dict[str, Any] = {"limit": 200, "with_payload": True, "with_vector": False}
        if next_offset is not None:
            body["offset"] = next_offset
        sreq = urllib.request.Request(
            "http://127.0.0.1:6333/collections/nightshift_memory/points/scroll",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(sreq, timeout=15) as sr:
            sres = json.loads(sr.read().decode("utf-8")).get("result") or {}
        batch = sres.get("points") or []
        for pt in batch:
            meta = (pt.get("payload") or {}).get("metadata") or {}
            ts = str(meta.get("ingested_at") or "1970-01-01T00:00:00Z")
            points.append((ts, pt.get("id")))
        next_offset = sres.get("next_page_offset")
        if not next_offset or not batch:
            break

    points.sort(key=lambda x: x[0])
    delete_count = max(1, int(len(points) * max(0.05, min(0.5, req.prune_ratio)))) if points else 0
    ids_to_delete = [pid for _, pid in points[:delete_count]]

    if ids_to_delete:
        dreq = urllib.request.Request(
            "http://127.0.0.1:6333/collections/nightshift_memory/points/delete",
            data=json.dumps({"points": ids_to_delete}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(dreq, timeout=15) as dr:
            dr.read()

    new_stats = _get_qdrant_stats()
    return {
        "status": "pruned",
        "pruned_points": len(ids_to_delete),
        **new_stats,
    }


class WebSearchRequest(BaseModel):
    query: str
    prefer_gemini: bool = True


def _get_telegram_bot_token() -> str:
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOTFATHER_TOKEN"):
        val = _get_secret_value(key)
        if val:
            return val
    path = _secrets_path()
    if path.is_file():
        for k, v in dotenv_values(path).items():
            if k and "TELEGRAM" in k.upper() and "TOKEN" in k.upper() and v and v.strip():
                return v.strip()
    return ""


def _get_gemini_api_key() -> str:
    for key in ("GEMINI_CONNECTION_API_KEY", "GEMINI_API_KEY", "GOOGLE_GEMINI_API_KEY"):
        val = _get_secret_value(key)
        if val:
            return val
    path = _secrets_path()
    if path.is_file():
        for k, v in dotenv_values(path).items():
            if k and "GEMINI" in k.upper() and "KEY" in k.upper() and v and v.strip():
                return v.strip()
    return ""


@app.post("/web/search")
def live_web_or_gemini_search(req: WebSearchRequest) -> Dict[str, Any]:
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty.")

    gemini_key = _get_gemini_api_key()
    gemini_error = None
    if req.prefer_gemini and gemini_key:
        cfg = _load_jarvis_config()
        primary_model = str(cfg.get("gemini_web_model") or "gemini-3.8-flash").strip()
        fallback_model = str(cfg.get("gemini_web_fallback_model") or "gemini-3.5-flash-lite").strip()
        candidate_models: List[str] = []
        for m_name in (primary_model, fallback_model, "gemini-3-flash-preview", "gemini-flash-latest"):
            if m_name and m_name not in candidate_models:
                candidate_models.append(m_name)

        for g_model in candidate_models:
            try:
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{g_model}:generateContent?key={urllib.parse.quote(gemini_key)}"
                )
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {
                                    "text": (
                                        "Answer in friendly, simple technical English with clear **bold** labels "
                                        "and short paragraphs so it reads cleanly on Telegram.\n\n"
                                        f"Question: {query}"
                                    )
                                }
                            ],
                        }
                    ],
                    "tools": [{"google_search": {}}],
                }
                greq = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(greq, timeout=60) as gr:
                    gres = json.loads(gr.read().decode("utf-8"))
                cand = (gres.get("candidates") or [{}])[0]
                parts = ((cand.get("content") or {}).get("parts")) or []
                answer = "\n".join(str(p.get("text") or "") for p in parts if p.get("text")).strip()
                chunks = ((cand.get("groundingMetadata") or {}).get("groundingChunks")) or []
                sources = []
                for ch in chunks[:5]:
                    web = ch.get("web") or {}
                    if web.get("uri"):
                        sources.append({"title": web.get("title") or web["uri"], "url": web["uri"]})
                usage_meta = gres.get("usageMetadata") or {}
                return {
                    "status": "ok",
                    "provider": f"gemini_google_search ({g_model})",
                    "model": g_model,
                    "query": query,
                    "answer": answer,
                    "sources": sources,
                    "usage": {
                        "prompt_tokens": int(usage_meta.get("promptTokenCount") or 0),
                        "completion_tokens": int(usage_meta.get("candidatesTokenCount") or 0),
                        "total_tokens": int(usage_meta.get("totalTokenCount") or 0),
                    },
                }
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace").replace(gemini_key, "<REDACTED>")
                gemini_error = f"HTTP {exc.code} on {g_model}: {err_body[:200]}"
                if exc.code == 404 or "no longer available" in err_body.lower() or "deprecated" in err_body.lower():
                    continue
                continue
            except Exception as exc:
                gemini_error = str(exc).replace(gemini_key, "<REDACTED>")
                continue

    # Live free internet fallback via Google News RSS + Wikipedia OpenSearch (no API key needed)
    results: List[Dict[str, str]] = []
    try:
        import xml.etree.ElementTree as _ET
        import html as _html

        gn_url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        )
        greq = urllib.request.Request(
            gn_url,
            headers={"User-Agent": "NightShift-WebSearch/1.0"},
        )
        with urllib.request.urlopen(greq, timeout=15) as gr:
            xml_txt = gr.read().decode("utf-8", errors="replace")
        root = _ET.fromstring(xml_txt)
        for item in root.findall(".//item")[:5]:
            title = _html.unescape((item.findtext("title") or "").strip())
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            desc = _html.unescape(re.sub(r"<[^>]+>", "", item.findtext("description") or "")).strip()
            if title and link:
                results.append({"title": title, "url": link, "snippet": f"[{pub}] {desc[:220]}"})
    except Exception:
        pass

    try:
        wiki_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "opensearch", "search": query, "limit": 3, "namespace": 0, "format": "json"}
        )
        wreq = urllib.request.Request(
            wiki_url,
            headers={"User-Agent": "NightShift-WebSearch/1.0"},
        )
        with urllib.request.urlopen(wreq, timeout=10) as wr:
            wdata = json.loads(wr.read().decode("utf-8"))
        if isinstance(wdata, list) and len(wdata) >= 4:
            for t, s, u in zip(wdata[1], wdata[2], wdata[3]):
                if t and u:
                    results.append({"title": f"Wikipedia: {t}", "url": u, "snippet": s or t})
    except Exception:
        pass

    return {
        "status": "ok",
        "provider": "live_web_news_wiki",
        "query": query,
        "answer": "",
        "sources": results[:7],
        "gemini_configured": bool(gemini_key),
        "gemini_error": gemini_error,
    }


class SiteAuditRequest(BaseModel):
    url: str


@app.post("/web/audit")
def audit_website_stack(req: SiteAuditRequest) -> Dict[str, Any]:
    raw_url = (req.url or "").strip()
    if not raw_url:
        raise HTTPException(status_code=400, detail="Provide a website URL to audit.")
    if not raw_url.startswith(("http://", "https://")):
        raw_url = "https://" + raw_url

    parsed_in = urllib.parse.urlparse(raw_url)
    host = (parsed_in.hostname or "").lower()
    if not host or host in {"localhost", "127.0.0.1", "0.0.0.0"} or host.startswith(("10.", "192.168.", "172.16.", "172.17.", "172.18.", "172.19.", "172.2", "172.30.", "172.31.", "169.254.")):
        raise HTTPException(status_code=400, detail="Refusing to audit local or private-network addresses.")

    t0 = time.time()
    try:
        http_req = urllib.request.Request(
            raw_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(http_req, timeout=20) as resp:
            status_code = resp.status
            final_url = resp.geturl()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            html_bytes = resp.read(524288)
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        final_url = raw_url
        hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        html_bytes = exc.read(262144) if hasattr(exc, "read") else b""
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch website: {exc}") from exc

    load_ms = int(round((time.time() - t0) * 1000))
    html_txt = html_bytes.decode("utf-8", errors="replace")
    html_low = html_txt.lower()
    hdr_blob = " ".join(f"{k}:{v}" for k, v in hdrs.items()).lower()

    def _detect(rules: List[tuple[str, str, str]]) -> List[str]:
        found: List[str] = []
        for label, target, pattern in rules:
            hay = hdr_blob if target == "hdr" else (html_low if target == "html" else hdr_blob + " " + html_low)
            if re.search(pattern, hay, flags=re.IGNORECASE):
                if label not in found:
                    found.append(label)
        return found

    hosting_cdn = _detect([
        ("Vercel", "both", r"x-vercel-id|server:vercel|vercel\.app|/_vercel/"),
        ("Netlify", "both", r"x-nf-request-id|server:netlify|netlify\.app"),
        ("Cloudflare", "hdr", r"cf-ray|server:cloudflare"),
        ("GitHub Pages", "both", r"x-github-request-id|server:github\.com|github\.io"),
        ("AWS CloudFront / S3", "hdr", r"x-amz-cf-id|cloudfront|amazons3"),
        ("Fastly CDN", "hdr", r"x-served-by:.*cache-|fastly"),
        ("Render", "hdr", r"x-render-origin-server|onrender\.com"),
        ("Fly.io", "hdr", r"fly-request-id"),
        ("Framer Sites", "both", r"framerusercontent\.com|generator[^>]*framer|__framer"),
        ("Webflow", "both", r"website-files\.com|generator[^>]*webflow|data-wf-site"),
        ("Squarespace", "both", r"static1\.squarespace\.com|squarespace"),
        ("Wix", "both", r"wixstatic\.com|x-wix-request-id"),
        ("Shopify", "both", r"cdn\.shopify\.com|x-shopify-stage"),
        ("WordPress", "html", r"/wp-content/|/wp-includes/|generator[^>]*wordpress"),
        ("Nginx", "hdr", r"server:nginx"),
    ])

    frameworks = _detect([
        ("Next.js", "both", r"__next_data__|/_next/static/|x-powered-by:next\.js"),
        ("Nuxt", "html", r"__nuxt__|/_nuxt/"),
        ("Astro", "html", r"astro-island|generator[^>]*astro|/_astro/"),
        ("Svelte / SvelteKit", "html", r"__sveltekit|svelte-"),
        ("Remix", "html", r"__remixcontext"),
        ("Gatsby", "html", r"___gatsby|generator[^>]*gatsby"),
        ("React", "html", r"data-reactroot|react-dom|__react"),
        ("Vue.js", "html", r"data-v-[0-9a-f]{6,}|__vue"),
        ("Angular", "html", r"ng-version=|ng-app"),
        ("Vite", "html", r"/@vite/client|/assets/index-[a-z0-9_-]+\.js"),
        ("Hugo", "html", r"generator[^>]*hugo"),
        ("Jekyll", "html", r"generator[^>]*jekyll"),
        ("Eleventy (11ty)", "html", r"generator[^>]*eleventy"),
        ("HTMX", "html", r"hx-get=|hx-post=|htmx\.min\.js"),
        ("Alpine.js", "html", r"x-data=|alpinejs"),
    ])

    styling_ui = _detect([
        ("Tailwind CSS", "html", r"tailwindcss|class=\"[^\"]*(?:flex|grid)\s+[^\"]*(?:px-|py-|gap-|rounded-|text-(?:sm|lg|xl|2xl))"),
        ("Bootstrap", "html", r"bootstrap(?:\.min)?\.css|btn-primary"),
        ("Material UI (MUI)", "html", r"mui[a-z]+-root|MuiBox"),
        ("Chakra UI", "html", r"chakra-ui"),
        ("Radix UI / shadcn", "html", r"data-radix-|data-slot="),
        ("Font Awesome", "html", r"font-awesome|fontawesome|fa-solid"),
        ("Lucide Icons", "html", r"lucide-"),
        ("CSS Custom Properties (Variables)", "html", r"--[a-z0-9-]+:\s*#[0-9a-f]{3,8}|var\(--"),
    ])

    animation_3d = _detect([
        ("GSAP", "html", r"gsap(?:\.min)?\.js|scrolltrigger"),
        ("Framer Motion", "html", r"framer-motion|data-projection-id"),
        ("Three.js / WebGL", "html", r"three(?:\.min)?\.js|<canvas"),
        ("Lottie", "html", r"lottie-player|bodymovin"),
        ("Lenis Smooth Scroll", "html", r"lenis"),
        ("AOS (Animate on Scroll)", "html", r"data-aos="),
    ])

    fonts_analytics = _detect([
        ("Google Fonts", "html", r"fonts\.googleapis\.com|fonts\.gstatic\.com"),
        ("Adobe Fonts (Typekit)", "html", r"use\.typekit\.net"),
        ("Google Analytics / GTM", "html", r"googletagmanager\.com|gtag\("),
        ("Plausible Analytics", "html", r"plausible\.io/js"),
        ("PostHog", "html", r"posthog\.com|us\.i\.posthog"),
        ("Vercel Analytics", "html", r"/_vercel/insights|va\.vercel-scripts"),
        ("Stripe", "html", r"js\.stripe\.com"),
        ("Supabase", "html", r"supabase\.co"),
        ("Firebase", "html", r"firebasejs|firebaseapp\.com"),
        ("Clerk Auth", "html", r"clerk\.accounts|clerk\.browser"),
    ])

    import html as _html

    title_m = re.search(r"<title[^>]*>(.*?)</title>", html_txt, flags=re.IGNORECASE | re.DOTALL)
    desc_m = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', html_txt, flags=re.IGNORECASE)
    gen_m = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)["\']', html_txt, flags=re.IGNORECASE)

    headings = [
        _html.unescape(re.sub(r"<[^>]+>", "", h)).strip()
        for h in re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", html_txt, flags=re.IGNORECASE | re.DOTALL)
    ]
    headings = [re.sub(r"\s+", " ", h)[:100] for h in headings if h.strip()][:12]

    scripts = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html_txt, flags=re.IGNORECASE)
    styles = re.findall(r'<link[^>]+rel=["\'][^"\']*stylesheet[^"\']*["\'][^>]+href=["\']([^"\']+)["\']', html_txt, flags=re.IGNORECASE)

    ext_domains = set()
    for asset in scripts + styles:
        p_asset = urllib.parse.urlparse(asset)
        if p_asset.hostname and p_asset.hostname.lower() != host:
            ext_domains.add(p_asset.hostname.lower())

    security_headers = {
        "https": final_url.startswith("https://"),
        "hsts": "strict-transport-security" in hdrs,
        "csp": "content-security-policy" in hdrs,
        "x_frame_options": "x-frame-options" in hdrs,
        "x_content_type_options": "x-content-type-options" in hdrs,
    }

    return {
        "status": "ok",
        "url": raw_url,
        "final_url": final_url,
        "domain": urllib.parse.urlparse(final_url).hostname or host,
        "status_code": status_code,
        "load_ms": load_ms,
        "meta": {
            "title": _html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else "",
            "description": _html.unescape(desc_m.group(1).strip()) if desc_m else "",
            "generator": _html.unescape(gen_m.group(1).strip()) if gen_m else "",
        },
        "server_header": hdrs.get("server", ""),
        "x_powered_by": hdrs.get("x-powered-by", ""),
        "hosting_cdn": hosting_cdn,
        "frameworks": frameworks,
        "styling_ui": styling_ui,
        "animation_3d": animation_3d,
        "fonts_analytics": fonts_analytics,
        "security_headers": security_headers,
        "headings": headings,
        "external_domains": sorted(ext_domains)[:15],
        "script_count": len(scripts),
        "stylesheet_count": len(styles),
        "script_samples": scripts[:8],
        "stylesheet_samples": styles[:6],
    }


# ---------------------------------------------------------------------------
# Safe Workflow Self-Editing Engine (auto-backup, validate, import & publish)
# ---------------------------------------------------------------------------

_WORKFLOW_LOCK = threading.Lock()


def _import_and_publish_workflow(wf_path: Path, wf_id: str) -> tuple[bool, str]:
    tmp_container_path = f"/tmp/{wf_path.name}"
    try:
        subprocess.run(
            ["docker", "cp", str(wf_path), f"nightshift_n8n:{tmp_container_path}"],
            capture_output=True, text=True, timeout=20, check=True,
        )
        imp_cmd = [
            "docker", "exec", "-u", "node", "nightshift_n8n",
            "n8n", "import:workflow",
            f"--input={tmp_container_path}",
        ]
        if N8N_PROJECT_ID and not N8N_PROJECT_ID.startswith("<"):
            imp_cmd.append(f"--projectId={N8N_PROJECT_ID}")
        imp = subprocess.run(
            imp_cmd,
            capture_output=True, text=True, timeout=60, check=False,
        )
        subprocess.run(
            ["docker", "exec", "-u", "node", "nightshift_n8n", "rm", "-f", tmp_container_path],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if imp.returncode != 0:
            return False, f"n8n import failed: {(imp.stderr or imp.stdout).strip()[:300]}"

        pub = subprocess.run(
            ["docker", "exec", "-u", "node", "nightshift_n8n", "n8n", "publish:workflow", f"--id={wf_id}"],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if pub.returncode != 0:
            return False, f"n8n publish failed: {(pub.stderr or pub.stdout).strip()[:300]}"
        return True, "imported and published"
    except Exception as exc:
        return False, str(exc)


@app.get("/workflows/summary")
def get_workflows_summary() -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    for p in sorted(WORKFLOWS_DIR.glob("*.json")):
        try:
            wf = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        nodes_brief = []
        for n in wf.get("nodes") or []:
            params = n.get("parameters") or {}
            info: Dict[str, Any] = {"name": n.get("name"), "type": n.get("type")}
            if "scheduleTrigger" in str(n.get("type")):
                info["schedule"] = (params.get("rule") or {}).get("interval")
            if params.get("model"):
                info["model"] = params.get("model")
            jb = str(params.get("jsonBody") or "")
            m = re.search(r"model:\s*'([^']+)'", jb)
            if m:
                info["model"] = m.group(1)
            if params.get("url"):
                info["url"] = params.get("url")
            if params.get("topK") is not None:
                info["topK"] = params.get("topK")
            qps = (params.get("queryParameters") or {}).get("parameters")
            if isinstance(qps, list):
                info["query_params"] = {qp.get("name"): qp.get("value") for qp in qps if qp.get("name")}
            nodes_brief.append(info)
        items.append({
            "file": p.name,
            "id": wf.get("id"),
            "name": wf.get("name"),
            "node_count": len(nodes_brief),
            "nodes": nodes_brief,
        })
    return {"status": "ok", "count": len(items), "workflows": items}


class WorkflowOp(BaseModel):
    op: str  # set_schedule_interval | set_model | set_param | set_query_param | update_prompt | update_code | rename_workflow
    node_name: Optional[str] = None
    value: Any = None
    param_name: Optional[str] = None
    field: Optional[str] = None
    interval_value: Optional[int] = None
    trigger_at_hour: Optional[int] = None
    trigger_at_minute: Optional[int] = None


class WorkflowPatchRequest(BaseModel):
    workflow_file: str
    description: str = ""
    operations: List[WorkflowOp] = Field(default_factory=list)


@app.post("/workflows/patch")
def patch_workflow(req: WorkflowPatchRequest) -> Dict[str, Any]:
    fname = Path(req.workflow_file).name
    if not fname.endswith(".json"):
        raise HTTPException(status_code=400, detail="workflow_file must end with .json")
    wf_path = WORKFLOWS_DIR / fname
    if not wf_path.is_file():
        raise HTTPException(status_code=404, detail=f"Workflow file not found: {fname}")

    with _WORKFLOW_LOCK:
        orig_text = wf_path.read_text(encoding="utf-8")
        wf = json.loads(orig_text)
        wf_id = str(wf.get("id") or "")
        if not wf_id:
            raise HTTPException(status_code=400, detail="Workflow JSON missing id.")

        WORKFLOW_BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_name = f"{ts}__{fname}"
        backup_path = WORKFLOW_BACKUPS_DIR / backup_name
        backup_path.write_text(orig_text, encoding="utf-8")

        applied: List[str] = []
        nodes_by_name = {str(n.get("name")): n for n in wf.get("nodes") or []}

        for op_item in req.operations:
            op = op_item.op.strip().lower()
            if op == "rename_workflow" and op_item.value:
                wf["name"] = str(op_item.value).strip()
                applied.append(f"Renamed workflow to '{wf['name']}'")
                continue

            target_node = None
            if op_item.node_name:
                target_node = nodes_by_name.get(op_item.node_name)
                if target_node is None:
                    # case-insensitive / substring match fallback
                    low = op_item.node_name.lower()
                    for nm, nd in nodes_by_name.items():
                        if low in nm.lower():
                            target_node = nd
                            break
            if target_node is None:
                continue

            params = target_node.setdefault("parameters", {})
            n_name = target_node.get("name")

            if op == "set_schedule_interval":
                field = (op_item.field or "seconds").strip()
                if field == "seconds":
                    iv = max(2, min(59, int(op_item.interval_value or op_item.value or 5)))
                    params["rule"] = {"interval": [{"field": "seconds", "secondsInterval": iv}]}
                    applied.append(f"{n_name}: interval -> every {iv}s")
                elif field == "minutes":
                    iv = max(1, min(59, int(op_item.interval_value or op_item.value or 1)))
                    params["rule"] = {"interval": [{"field": "minutes", "minutesInterval": iv}]}
                    applied.append(f"{n_name}: interval -> every {iv}m")
                elif field == "days":
                    hr = max(0, min(23, int(op_item.trigger_at_hour if op_item.trigger_at_hour is not None else (op_item.value or 12))))
                    mn = max(0, min(59, int(op_item.trigger_at_minute or 0)))
                    params["rule"] = {"interval": [{"field": "days", "daysInterval": 1, "triggerAtHour": hr, "triggerAtMinute": mn}]}
                    applied.append(f"{n_name}: daily at {hr:02d}:{mn:02d}")
            elif op == "set_model" and op_item.value:
                new_model = str(op_item.value).strip()
                if "model" in params:
                    params["model"] = new_model
                    applied.append(f"{n_name}: model -> {new_model}")
                elif "jsonBody" in params:
                    jb = str(params["jsonBody"])
                    new_jb, cnt = re.subn(r"model:\s*'[^']+'", f"model: '{new_model}'", jb)
                    if cnt > 0:
                        params["jsonBody"] = new_jb
                        applied.append(f"{n_name}: model -> {new_model}")
            elif op == "set_query_param" and op_item.param_name is not None:
                qps = (params.setdefault("queryParameters", {})).setdefault("parameters", [])
                updated_qp = False
                for qp in qps:
                    if qp.get("name") == op_item.param_name:
                        qp["value"] = str(op_item.value)
                        updated_qp = True
                if not updated_qp:
                    qps.append({"name": op_item.param_name, "value": str(op_item.value)})
                applied.append(f"{n_name}: query param {op_item.param_name} -> {op_item.value}")
            elif op == "set_param" and op_item.param_name:
                params[op_item.param_name] = op_item.value
                applied.append(f"{n_name}: {op_item.param_name} -> {op_item.value}")
            elif op == "update_prompt" and op_item.value:
                new_prompt = str(op_item.value).strip()
                if isinstance(params.get("options"), dict) and "systemMessage" in params["options"]:
                    params["options"]["systemMessage"] = new_prompt
                    applied.append(f"{n_name}: updated systemMessage")
                elif "jsonBody" in params:
                    jb = str(params["jsonBody"])
                    safe_p = new_prompt.replace("\\", "\\\\").replace("'", "\\'")
                    new_jb, cnt = re.subn(r"role:\s*'system',\s*content:\s*'[^']*'", f"role: 'system', content: '{safe_p}'", jb, count=1)
                    if cnt > 0:
                        params["jsonBody"] = new_jb
                        applied.append(f"{n_name}: updated system prompt")
            elif op == "update_code" and op_item.value and "jsCode" in params:
                params["jsCode"] = str(op_item.value)
                applied.append(f"{n_name}: updated jsCode")

        if not applied:
            backup_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="No matching workflow operations could be applied.")

        # Validate structure & write atomically
        tmp = wf_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(wf, indent=2), encoding="utf-8")
        tmp.replace(wf_path)

        ok, msg = _import_and_publish_workflow(wf_path, wf_id)
        if not ok:
            # Automatic rollback on import/publish failure
            wf_path.write_text(orig_text, encoding="utf-8")
            _import_and_publish_workflow(wf_path, wf_id)
            raise HTTPException(status_code=500, detail=f"Auto-rolled back because n8n rejected patch: {msg}")

    git_snap = _safe_git_snapshot(f"Auto-snapshot: patched {fname} ({req.description or ', '.join(applied[:2])})")

    return {
        "status": "patched_and_published",
        "workflow_file": fname,
        "workflow_id": wf_id,
        "backup_file": backup_name,
        "applied": applied,
        "git_snapshot": git_snap,
    }


@app.post("/workflows/rollback")
def rollback_workflow() -> Dict[str, Any]:
    with _WORKFLOW_LOCK:
        if not WORKFLOW_BACKUPS_DIR.is_dir():
            raise HTTPException(status_code=404, detail="No workflow backups available.")
        backups = sorted(WORKFLOW_BACKUPS_DIR.glob("*.json"), reverse=True)
        if not backups:
            raise HTTPException(status_code=404, detail="No workflow backups available.")
        latest = backups[0]
        parts = latest.name.split("__", 1)
        if len(parts) != 2:
            raise HTTPException(status_code=500, detail=f"Unexpected backup filename: {latest.name}")
        target_fname = parts[1]
        wf_path = WORKFLOWS_DIR / target_fname
        restored_text = latest.read_text(encoding="utf-8")
        wf_obj = json.loads(restored_text)
        wf_id = str(wf_obj.get("id") or "")
        wf_path.write_text(restored_text, encoding="utf-8")
        ok, msg = _import_and_publish_workflow(wf_path, wf_id)
        if not ok:
            raise HTTPException(status_code=500, detail=f"Rollback import/publish failed: {msg}")
        latest.unlink(missing_ok=True)

    git_snap = _safe_git_snapshot(f"Auto-snapshot: rolled back {target_fname} from {latest.name}")

    return {
        "status": "rolled_back",
        "workflow_file": target_fname,
        "workflow_id": wf_id,
        "restored_from": latest.name,
        "git_snapshot": git_snap,
    }


# ---------------------------------------------------------------------------
# Persistent Token Usage Counter (per-request + cumulative session totals)
# ---------------------------------------------------------------------------


def _load_token_stats() -> Dict[str, Any]:
    if not TOKEN_STATS_FILE.is_file():
        return {
            "total_tokens": 0,
            "total_prompt_tokens": 0,
            "total_completion_tokens": 0,
            "total_requests": 0,
            "chats": {},
        }
    try:
        data = json.loads(TOKEN_STATS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "total_tokens": 0,
        "total_prompt_tokens": 0,
        "total_completion_tokens": 0,
        "total_requests": 0,
        "chats": {},
    }


def _save_token_stats(stats: Dict[str, Any]) -> None:
    TOKEN_STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOKEN_STATS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stats, indent=2), encoding="utf-8")
    tmp.replace(TOKEN_STATS_FILE)


class TokenMetricsRequest(BaseModel):
    chat_id: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    extra_tokens: int = 0
    model: str = ""


@app.post("/metrics/tokens")
def record_token_metrics(req: TokenMetricsRequest) -> Dict[str, Any]:
    p_tok = max(0, int(req.prompt_tokens))
    c_tok = max(0, int(req.completion_tokens))
    e_tok = max(0, int(req.extra_tokens))
    req_total = p_tok + c_tok + e_tok

    with _TOKEN_LOCK:
        stats = _load_token_stats()
        stats["total_prompt_tokens"] = int(stats.get("total_prompt_tokens", 0)) + p_tok
        stats["total_completion_tokens"] = int(stats.get("total_completion_tokens", 0)) + c_tok
        stats["total_tokens"] = int(stats.get("total_tokens", 0)) + req_total
        stats["total_requests"] = int(stats.get("total_requests", 0)) + 1
        stats["updated_at"] = datetime.now(timezone.utc).isoformat()

        chat_total = stats["total_tokens"]
        if req.chat_id:
            chats = stats.setdefault("chats", {})
            c_entry = chats.setdefault(str(req.chat_id), {"total_tokens": 0, "requests": 0})
            c_entry["total_tokens"] = int(c_entry.get("total_tokens", 0)) + req_total
            c_entry["requests"] = int(c_entry.get("requests", 0)) + 1
            chat_total = c_entry["total_tokens"]

        _save_token_stats(stats)

    return {
        "status": "ok",
        "request_tokens": req_total,
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "total_tokens": stats["total_tokens"],
        "chat_total_tokens": chat_total,
        "total_requests": stats["total_requests"],
    }


@app.get("/metrics/tokens")
def get_token_metrics() -> Dict[str, Any]:
    with _TOKEN_LOCK:
        return _load_token_stats()


# ---------------------------------------------------------------------------
# Phase 3B: System Health Watchdog & Safe Allowlisted Git Auto-Snapshots
# ---------------------------------------------------------------------------


def _safe_git_snapshot(commit_msg: str) -> Dict[str, Any]:
    """Stage ONLY explicit allowlisted NightShift files, guard against secrets/DBs, commit & push."""
    allowlist_rel: List[str] = [
        "infra/docker-compose.yml",
        "runner/deploy_runner.py",
        "secrets.env.example",
    ]
    for wf_json in sorted(WORKFLOWS_DIR.glob("*.json")):
        allowlist_rel.append(f"infra/workflows/{wf_json.name}")

    existing_rel = [rel for rel in allowlist_rel if (BASE_DIR / rel).is_file()]
    if not existing_rel:
        return {"status": "skipped", "reason": "no allowlisted files found"}

    try:
        subprocess.run(
            ["git", "add", "--", *existing_rel],
            cwd=str(BASE_DIR),
            capture_output=True, text=True, timeout=20, check=True,
        )
        diff_proc = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=str(BASE_DIR),
            capture_output=True, text=True, timeout=15, check=True,
        )
        staged = [line.strip() for line in diff_proc.stdout.splitlines() if line.strip()]
        if not staged:
            return {"status": "no_changes", "staged": []}

        for fname in staged:
            low = fname.lower().replace("\\", "/")
            if low == "secrets.env.example":
                continue
            if any(bad in low for bad in (".env", "secret", ".sqlite", "backup", "prototypes/")):
                subprocess.run(["git", "reset"], cwd=str(BASE_DIR), capture_output=True, text=True, timeout=15, check=False)
                return {"status": "aborted_safety_guard", "blocked_file": fname}

        full_msg = (
            f"{commit_msg}\n\n"
            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
        )
        cproc = subprocess.run(
            ["git", "commit", "-m", full_msg],
            cwd=str(BASE_DIR),
            capture_output=True, text=True, timeout=20, check=False,
        )
        if cproc.returncode != 0:
            return {"status": "commit_failed", "detail": (cproc.stderr or cproc.stdout).strip()[:240]}

        pproc = subprocess.run(
            ["git", "push", "origin", "main"],
            cwd=str(BASE_DIR),
            capture_output=True, text=True, timeout=30, check=False,
        )
        if pproc.returncode != 0:
            return {
                "status": "committed_push_warning",
                "files": staged,
                "warning": (pproc.stderr or pproc.stdout).strip()[:240],
            }
        return {"status": "committed_and_pushed", "files": staged}
    except Exception as exc:
        return {"status": "warning", "detail": str(exc)[:240]}


@app.get("/system/health")
def system_health_watchdog() -> Dict[str, Any]:
    """Protected comprehensive watchdog endpoint for Telegram /health."""
    ollama_info: Dict[str, Any] = {"ok": False, "version": None, "loaded_models": [], "gpu": None}
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/version", timeout=5) as r:
            ollama_info["version"] = json.loads(r.read().decode("utf-8")).get("version")
            ollama_info["ok"] = True
    except Exception as exc:
        ollama_info["error"] = str(exc)[:160]

    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5) as r:
            models = json.loads(r.read().decode("utf-8")).get("models") or []
            ollama_info["loaded_models"] = [
                {
                    "name": m.get("name"),
                    "size_vram_mb": round(int(m.get("size_vram") or 0) / (1024 * 1024)),
                    "size_total_mb": round(int(m.get("size") or 0) / (1024 * 1024)),
                    "context": m.get("context_length"),
                }
                for m in models
            ]
    except Exception:
        pass

    try:
        smi = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if smi.returncode == 0 and smi.stdout.strip():
            parts = [p.strip() for p in smi.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 5:
                ollama_info["gpu"] = {
                    "name": parts[0],
                    "driver": parts[1],
                    "vram_used_mb": int(parts[2]),
                    "vram_total_mb": int(parts[3]),
                    "gpu_util_pct": int(parts[4]),
                }
    except Exception:
        pass

    qdrant_stats = _get_qdrant_stats()

    core_names = ["nightshift_n8n", "nightshift_crawl4ai", "nightshift_qdrant", "nightshift_speaches"]
    containers_status: Dict[str, Any] = {}
    prototypes_list: List[Dict[str, Any]] = []
    open_funnels: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc)

    try:
        client = docker.from_env()
        for cname in core_names:
            try:
                c = client.containers.get(cname)
                health_str = ((c.attrs.get("State") or {}).get("Health") or {}).get("Status")
                containers_status[cname] = {
                    "status": c.status,
                    "health": health_str or ("healthy" if c.status == "running" else "unhealthy"),
                }
            except NotFound:
                containers_status[cname] = {"status": "missing", "health": "missing"}
            except Exception as exc:
                containers_status[cname] = {"status": "error", "health": str(exc)[:80]}

        with _STATE_LOCK:
            state = _reconcile_state(client, _load_ports_state())
            for entry in sorted(state.values(), key=lambda x: int(x.get("port", 0))):
                prototypes_list.append({
                    "project_name": entry.get("project_name"),
                    "port": entry.get("port"),
                    "stack": entry.get("stack"),
                    "url": entry.get("url"),
                })
                if entry.get("public_url") and entry.get("funnel_port"):
                    rem_min: Optional[int] = None
                    if entry.get("expires_at"):
                        try:
                            exp = datetime.fromisoformat(str(entry["expires_at"]))
                            if exp.tzinfo is None:
                                exp = exp.replace(tzinfo=timezone.utc)
                            rem_min = max(0, int((exp - now).total_seconds() // 60))
                        except ValueError:
                            rem_min = None
                    open_funnels.append({
                        "project_name": entry.get("project_name"),
                        "funnel_port": entry.get("funnel_port"),
                        "public_url": entry.get("public_url"),
                        "remaining_minutes": rem_min,
                        "expires_at": entry.get("expires_at"),
                    })
    except Exception as exc:
        containers_status["docker_error"] = str(exc)[:160]

    all_core_up = all(
        isinstance(containers_status.get(c), dict) and containers_status[c].get("status") == "running"
        for c in core_names
    )

    return {
        "status": "ok" if (ollama_info["ok"] and all_core_up) else "degraded",
        "timestamp": now.isoformat(),
        "ollama": ollama_info,
        "qdrant": qdrant_stats,
        "containers": containers_status,
        "active_prototypes": prototypes_list,
        "open_funnels": open_funnels,
    }


if __name__ == "__main__":
    PROTOTYPES_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=9000)
