# NightShift — System Manifest & Repeatable Setup Guide

> **Overview:** Step-by-step architecture blueprint and reproducible setup guide for NightShift.
>
> **Strict Security Rule:** Never print, copy, or commit the real `secrets.env` file or any token/password/IP inside it. Only variable **names** are documented here.

---

## 1. What This System Does (Plain-English Overview)

NightShift is a private, local AI automation pipeline running on a Windows PC that you control from your phone via **Telegram** and **Tailscale**:

```text
[Phone: Telegram App]
        │  (message: /build, /scholar, /scrape, /list, /stop, or plain text)
        ▼
[n8n Orchestrator (Docker, 127.0.0.1:5678)]
        │  uses local Ollama (qwen3.8:27b) to pick the right workflow
        ├──► 02 Builder ──► Ollama (qwen3-coder:30b) ──► Deploy Runner (0.0.0.0:9000)
        │                                                       │
        │                                                       ▼
        │                                       [Ephemeral Docker App on PC_TAILSCALE_IP:8100-8199]
        │                                       (viewable privately from your phone over Tailscale)
        │
        ├──► 03 Scholar ──► OpenAlex Academic API ──► Ollama (qwen3.8:27b) ──► Telegram summary
        │
        └──► 04 Content Scraper ──► Crawl4AI (Docker, :11235) ──► Ollama (qwen3.8:27b) ──► Telegram summary
```

**Why it is safe by default:**
- `n8n` and `Crawl4AI` are bound only to `127.0.0.1` (localhost), so nothing on your Wi-Fi or the public internet can reach them directly.
- Prototype apps launched by the Deploy Runner run inside disposable Docker containers (`auto_remove=True`, capped at `512m` RAM) and bind **only** to `PC_TAILSCALE_IP` (your private Tailscale network).
- All secrets live in one external file outside `C:\NightShift` and are blocked by `.gitignore`.

---

## 2. Folder Layout (`C:\NightShift`)

```text
C:\NightShift\
├── .gitignore                        # Blocks *.env, n8n_data/, .venv/, prototypes/
├── docs\
│   ├── MANIFEST.md                   # This blueprint & repeatable setup guide
│   └── WORK_MEMORY.md                # Living handoff log for future agents & runs
├── infra\
│   ├── docker-compose.yml            # Runs nightshift_n8n and nightshift_crawl4ai
│   ├── n8n_data\                     # Persistent n8n SQLite DB & config (gitignored)
│   └── workflows\                    # Exportable/importable n8n workflow JSON files
│       ├── 01_orchestrator.json
│       ├── 02_builder.json
│       ├── 03_scholar.json
│       ├── 04_content_scraper.json
│       ├── 05_linkedin.json
│       └── 06_rss_feed.json
├── runner\
│   ├── .venv\                        # Local Python 3.12 virtual environment (gitignored)
│   ├── deploy_runner.py              # FastAPI service on port 9000 that deploys prototypes
│   ├── ports.json                    # Runtime tracking file of active prototype ports
│   ├── requirements.txt              # Python package list for the runner
│   └── start_runner.ps1              # One-line helper script to start deploy_runner.py
├── prototypes\                       # Generated prototype source folders (gitignored)
│   └── _archive\                     # Folder for archived prototypes
└── research\                         # Mounted into n8n at /data/research
    ├── papers\                       # Research paper summaries
    └── scrapes\                      # Scraped web content
```

---

## 3. Verified Host & Software Versions

| Component | Verified Value / Version | Purpose |
|---|---|---|
| OS | Windows 11 (PowerShell 5.1+ compatible) | Host machine |
| GPU / RAM | NVIDIA GeForce RTX 5060 Laptop GPU (8 GB VRAM), ~32 GB RAM | Runs local LLMs (split GPU/CPU) |
| Docker Desktop | Running with Linux containers | Runs n8n, Crawl4AI, and ephemeral prototypes |
| Python | 3.12.10 (`C:\Users\<your-user>\AppData\Local\Programs\Python\Python312`) | Runs `deploy_runner.py` inside `.venv` |
| Ollama | 0.40.24 | Local LLM server on port `11434` |
| Local Models | `qwen3.8:27b` (17 GB), `qwen3-coder:30b` (18 GB) | Routing/summaries + code generation |
| n8n Image | `docker.n8n.io/n8nio/n8n:latest` (v3.6.6) | Workflow orchestration engine |
| Crawl4AI Image | `unclecode/crawl4ai:latest` (v0.9.6) | Headless browser web-to-markdown scraper |
| Tailscale | `C:\Program Files\Tailscale\tailscale.exe` | Private mesh VPN between PC and phone |

---

## 4. Environment Variables (Names Only — No Secret Values)

### A. External Secrets File
Location: `C:\Users\<your-user>\secrets.env`

Required keys inside `secrets.env`:
- `TELEGRAM_BOT_TOKEN` — Telegram bot token from BotFather
- `CRAWL4AI_API_TOKEN` — Bearer token required by Crawl4AI so it binds outside container loopback
- `PC_TAILSCALE_IP` — This Windows PC's Tailscale IPv4 address (`100.x.y.z`), used by `deploy_runner.py`
- `PHONE_TAILSCALE_IP` — Phone's Tailscale IPv4 address (reference)
- `LOCAL_N8N_HOST`, `LOCAL_N8N_EMAIL_USER`, `LOCAL_N8N_EMAIL_PASS` — Local n8n login reference

### B. Windows User Environment Variables (for Ollama)
Set permanently at User scope:
- `OLLAMA_HOST=0.0.0.0` — Allows Docker containers (`host.docker.internal:11434`) to reach Ollama on the host
- `OLLAMA_MAX_LOADED_MODELS=1` — Ensures only 1 large model is in RAM/VRAM at a time so models swap cleanly
- `OLLAMA_CONTEXT_LENGTH=16384` — Sets a 16k context window for long scraped pages and multi-paper prompts
- `OLLAMA_VULKAN=1` + `OLLAMA_LLM_LIBRARY=vulkan` — Forces Ollama's Vulkan GPU backend on the RTX 5060 Laptop GPU instead of CUDA v13 (fixes the `cudaFuncSetAttribute` crash; see Section 8)

---

## 5. Service & Port Map

| Service | Runs In | Host Bind | Internal URL (from inside n8n) | Health Check |
|---|---|---|---|---|
| `nightshift_n8n` | Docker Compose | `127.0.0.1:5678` | `http://localhost:5678` | `GET http://127.0.0.1:5678/healthz` |
| `nightshift_crawl4ai` | Docker Compose | `127.0.0.1:11235` | `http://nightshift_crawl4ai:11235` | `GET http://127.0.0.1:11235/health` |
| `deploy_runner.py` | Windows `.venv` | `0.0.0.0:9000` | `http://host.docker.internal:9000` | `GET http://127.0.0.1:9000/health` |
| Ollama | Windows Native | `0.0.0.0:11434` | `http://host.docker.internal:11434` | `GET http://127.0.0.1:11434/` |
| Deployed Prototypes | Ephemeral Docker | `PC_TAILSCALE_IP:8100-8199` | n/a | `GET http://<PC_TAILSCALE_IP>:<port>` |
| Tailscale Serve (n8n UI) | Tailscale Daemon | Tailnet HTTPS `:5678` | Proxies to `127.0.0.1:5678` | `tailscale serve status` |

---

## 6. n8n Workflow Catalog

All 4 workflows live as JSON files in `C:\NightShift\infra\workflows\` and are imported into `nightshift_n8n` with fixed IDs so the Orchestrator links directly to the 3 worker workflows:

| Workflow ID | File | Purpose | Model / API Used |
|---|---|---|---|
| `NS124Orch0000001` | `01_orchestrator.json` | **J.A.R.V.I.S. Orchestrator:** Polls Telegram every **5 seconds** via local `/telegram/poll` (zero public exposure), shows a live elapsed-seconds progress counter & typing indicator (`/telegram/progress/*`), loads shared `WORK_MEMORY.md` graph context, answers questions as Jarvis or routes to workers, records parent leaf, sends HTML-safe reply with `⏱️ Xs` runtime | `qwen3.8:27b` (`think: false`), Deploy Runner `:9000`, Telegram API |
| `NS124Build000002` | `02_builder.json` | Reads shared memory context, generates runnable web prototype JSON, calls `POST /deploy`, and writes a child `root/builder/<slug>` leaflet into `WORK_MEMORY.md` | `qwen3-coder:30b`, `http://host.docker.internal:9000/deploy`, `/memory/leaf` |
| `NS124Schol000003` | `03_scholar.json` | Queries top 5 cited academic papers from OpenAlex, rebuilds abstracts, synthesizes a Jarvis brief, and writes a child `root/scholar/<topic>` leaflet into `WORK_MEMORY.md` | `https://api.openalex.org/works`, `qwen3.8:27b` (`think: false`), `/memory/leaf` |
| `NS124Scrap000004` | `04_content_scraper.json` | Extracts URL, fetches clean markdown via Crawl4AI (`Authorization: Bearer $env.CRAWL4AI_API_TOKEN`), summarizes as Jarvis, and writes a child `root/scraper/<domain>` leaflet into `WORK_MEMORY.md` | `http://nightshift_crawl4ai:11235/md`, `qwen3.8:27b` (`think: false`), `/memory/leaf` |
| `NS124Link0000005` | `05_linkedin.json` | **2-Step LinkedIn Post Automation:** Drafts/revises posts into `root/linkedin/draft` (`pending_confirmation`) without publishing; publishes to your LinkedIn profile ONLY after explicit Telegram confirmation, recording `root/linkedin/published` | `qwen3.8:27b` (`think: false`), LinkedIn OAuth2 (`<YOUR_LINKEDIN_CRED_ID>`), `/memory/graph`, `/memory/leaf` |
| `NS124Rss00000006` | `06_rss_feed.json` | **RSS Feed Monitor:** Reads your Google Alerts Reddit (r/SaaS, r/webdev, r/Entrepreneur) feed on demand via Jarvis (`/rss`) AND automatically daily at 12:00 PM; summarizes topics with `qwen3.8:27b` and writes a `root/rss/google-alerts` leaflet into `WORK_MEMORY.md` | Google Alerts Atom/RSS, `qwen3.8:27b` (`think: false`), `/memory/leaf`, Telegram API |

**Shared Runner API Endpoints (`http://host.docker.internal:9000`):**
- `POST /deploy`, `POST /stop`, `GET /list`, `GET /health` — Ephemeral prototype container management
- `POST /memory/leaf`, `GET /memory/graph`, `GET /memory/context` — Thread-safe shared graph memory backed directly by `C:\NightShift\docs\WORK_MEMORY.md`
- `GET /telegram/poll` — Zero-exposure local Telegram `getUpdates` poller with persistent offset tracking (`C:\NightShift\runner\telegram_state.json`)
- `POST /telegram/progress/start`, `POST /telegram/progress/update`, `POST /telegram/progress/stop` — Live Telegram typing indicator + single self-editing elapsed-seconds status counter (`0s → 5s → 10s...`)

**Supported Telegram Commands (in Orchestrator):**
- `/build <idea>` — Builds and deploys a prototype container, returns Tailscale URL
- `/scholar <topic>` — Searches OpenAlex and summarizes top papers
- `/scrape <url> [question]` — Scrapes a web page with Crawl4AI and summarizes it
- `/rss` (or `/feed`, `/alerts`) — Checks your Google Alerts Reddit SaaS/webdev/Entrepreneur RSS feed and summarizes fresh topics
- `/linkedin <idea or edits>` (or `/draft <idea>`) — Drafts or revises a LinkedIn post and sends a preview for approval (never posts yet)
- `/post` (or `/confirm`, `/publish`, or *"yes, post it"*) — Publishes the latest pending LinkedIn draft to your profile
- `/list` — Lists currently running prototype apps and their ports/URLs
- `/stop <project_name or port>` — Stops and removes a running prototype container
- `/memory` (or `/history`, `/status`) — Asks Jarvis to summarize recent graph leaflets and active apps
- *Natural language (no slash command)* — Jarvis (`qwen3.8:27b`) answers directly from `WORK_MEMORY.md` or routes automatically to the right worker.

---

## 7. Repeatable Setup From Scratch (Step-by-Step)

Run these steps in PowerShell on a fresh Windows machine with Docker Desktop, Ollama, and Tailscale installed:

1. **Create directories and `.gitignore`:**
   ```powershell
   @("docs","infra\n8n_data","infra\workflows","runner","prototypes\_archive","research\papers","research\scrapes") |
     ForEach-Object { New-Item -Path "C:\NightShift\$_" -ItemType Directory -Force | Out-Null }
   ```
2. **(Optional) Migrate an existing n8n container without deleting it:**
   ```powershell
   docker stop n8n
   docker cp n8n:/home/node/.n8n/. C:\NightShift\infra\n8n_data\
   ```
3. **Prepare `secrets.env`** outside `C:\NightShift` with the keys listed in Section 4A (ensure `CRAWL4AI_API_TOKEN` is a random 64-char hex string and each `KEY=VALUE` is on its own line).
4. **Start the Docker Compose stack:**
   ```powershell
   Set-Location C:\NightShift\infra
   docker compose up -d
   ```
5. **Configure Windows User env vars for Ollama and restart Ollama:**
   ```powershell
   [Environment]::SetEnvironmentVariable("OLLAMA_HOST", "0.0.0.0", "User")
   [Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "1", "User")
   [Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "16384", "User")
   [Environment]::SetEnvironmentVariable("OLLAMA_VULKAN", "1", "User")
   [Environment]::SetEnvironmentVariable("OLLAMA_LLM_LIBRARY", "vulkan", "User")
   ```
   Then quit and reopen Ollama from the system tray, and ensure models exist (`ollama pull qwen3.8:27b` and `ollama pull qwen3-coder:30b`).
6. **Create the Deploy Runner `.venv` and start the runner:**
   ```powershell
   python -m venv C:\NightShift\runner\.venv
   & C:\NightShift\runner\.venv\Scripts\pip.exe install -r C:\NightShift\runner\requirements.txt
   & C:\NightShift\runner\start_runner.ps1
   ```
7. **Import and publish the 4 workflows in `nightshift_n8n` (sub-workflows first):**
   ```powershell
   docker exec -u node nightshift_n8n mkdir -p /tmp/nightshift_workflows
   docker cp C:\NightShift\infra\workflows\. nightshift_n8n:/tmp/nightshift_workflows/
   docker exec -u node nightshift_n8n n8n import:workflow --separate --input=/tmp/nightshift_workflows
   docker exec -u node nightshift_n8n rm -rf /tmp/nightshift_workflows
   docker exec -u node nightshift_n8n n8n publish:workflow --id=NS124Build000002
   docker exec -u node nightshift_n8n n8n publish:workflow --id=NS124Schol000003
   docker exec -u node nightshift_n8n n8n publish:workflow --id=NS124Scrap000004
   docker exec -u node nightshift_n8n n8n publish:workflow --id=NS124Orch0000001
   docker restart nightshift_n8n
   ```
   *(If migrating into an existing n8n database, pass `--projectId=<your-personal-project-id>` on `import:workflow` so workflows appear in your personal workspace.)*
8. **Expose n8n privately over Tailscale (zero public exposure):**
   ```powershell
   & "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=5678 http://127.0.0.1:5678
   ```

---

## 8. Known Gotchas & Solutions Already Solved

1. **Ollama CUDA crash on RTX 5060 Laptop (`CUDA error: shared object initialization failed`):**
   - *Cause:* Ollama 0.40.24's `cuda_v13` runner failed `cudaFuncSetAttribute(..., cudaFuncAttributeMaxDynamicSharedMemorySize, ...)` in Flash Attention and `mmq-few.cu` on RTX 5060 Laptop WDDM. Setting `OLLAMA_VULKAN=1` alone still let Ollama pick `cuda_v13`.
   - *Fix:* Set **both** `OLLAMA_VULKAN=1` and `OLLAMA_LLM_LIBRARY=vulkan`, then restart Ollama. Confirm `library=Vulkan` in `%LOCALAPPDATA%\Ollama\server.log`.
2. **Slow / timing-out replies from `qwen3.8:27b`:**
   - *Cause:* `qwen3.8:27b` defaults to long hidden `<think>` chains (5+ minutes at ~5.5 tokens/sec).
   - *Fix:* All `qwen3.8:27b` workflow nodes send `"think": false` in the `/api/chat` JSON payload, bringing replies down to ~15–60 seconds.
3. **Crawl4AI resets connections from host (`Empty reply from server`):**
   - *Cause:* Crawl4AI v0.9.6 intentionally binds to container-only loopback `127.0.0.1:11235` if `CRAWL4AI_API_TOKEN` is missing.
   - *Fix:* Define `CRAWL4AI_API_TOKEN=<random-hex>` on its own line in `secrets.env` and recreate the container (`docker compose up -d --force-recreate`).
4. **n8n cannot read `$env.CRAWL4AI_API_TOKEN` inside HTTP Request nodes:**
   - *Fix:* `docker-compose.yml` sets `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`.
5. **Testing n8n workflows from CLI fails with `Task Broker's port 5679 is already in use`:**
   - *Fix:* Pass an alternate broker port when running `n8n execute`:
     `docker exec -u node -e N8N_RUNNERS_BROKER_PORT=5680 nightshift_n8n n8n execute --id=NS124Schol000003`
6. **Docker `auto_remove=True` race condition on `POST /stop`:**
   - *Fix:* `deploy_runner.py` passes `ignore_removed=True` to `client.containers.list(...)` and catches `NotFound` cleanly.
7. **Zero-Exposure Telegram Inbound Messages (Option B):**
   - *Cause:* Telegram webhooks require a public HTTPS port 443 endpoint, which would require exposing n8n to the public internet.
   - *Fix:* `deploy_runner.py` exposes `GET /telegram/poll` locally on port `9000` using `getUpdates` + `telegram_state.json`, and `NightShift - 01 Orchestrator (Jarvis)` polls it every 1 minute via an n8n `Schedule Trigger`. Nothing is exposed publicly.
8. **Telegram `Bad Request: can't parse entities` on replies containing underscores/markdown:**
   - *Cause:* n8n's `Telegram` node defaults `parse_mode` to legacy `Markdown`, which fails whenever Jarvis outputs underscores (like `WORK_MEMORY.md` or `nightshift_n8n`).
   - *Fix:* `Send Telegram Reply` uses `parse_mode: "HTML"` and `Format Final Telegram Reply` escapes `&`, `<`, and `>`.
