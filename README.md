# NightShift - Private Local AI Agent Platform (Ustaad)

A **private, token-hardened, zero-public-exposure** local AI agent suite running on a Windows laptop (RTX 5060 8 GB VRAM, native CUDA) controlled from your phone via **Telegram** and **Tailscale** - featuring **voice notes (Speaches CPU Whisper), photo vision (Gemma 4), semantic vector memory (Qdrant with 1 GB auto-pruning), ephemeral Docker app deployment with auto-expiring public demo sharing, live Gemini grounded web search, 2-step LinkedIn drafting, an RSS startup flywheel, a live `/health` watchdog, and a self-improving workflow loop with safe Git auto-snapshots**.

> **Security by Design:** Zero open router ports, zero public webhooks, zero committed secrets. Core containers bind strictly to `127.0.0.1`, all internal n8n-to-runner calls require a constant-time `X-NightShift-Token` header, and optional public prototype Funnels auto-expire after 120 minutes.

---

## Architecture Overview

```mermaid
flowchart TB
    Phone["Phone (Telegram App + Tailscale)"]
    Poll["Deploy Runner :9000 (X-NightShift-Token)<br/>GET /telegram/poll (5s, zero exposure)<br/>POST /telegram/progress/* + /metrics/tokens"]
    Orch["01 Orchestrator (Ustaad)<br/>qwen3.5:9b (100% VRAM) + Qdrant RAG Tool"]

    Phone -->|"Text / Voice / Photo"| Poll
    Poll --> Orch

    Orch -->|"Voice Note"| Speaches["Speaches STT (:8001, CPU-only)<br/>Systran/faster-whisper-small"]
    Orch -->|"Photo"| Vision["Ollama Vision (gemma4:e4b)<br/>100% VRAM"]

    Orch -->|"/build /share /stop"| Builder["02 Builder (qwen3-coder:30b)<br/>-> Ephemeral Docker App (:8100-8199)<br/>+ Auto-Expiring Tailscale Funnel"]
    Orch -->|"/scholar"| Scholar["03 Scholar (OpenAlex 15 papers)<br/>+ qwen3.8:27b"]
    Orch -->|"/scrape"| Scraper["04 Content Scraper (Crawl4AI :11235)<br/>+ qwen3.8:27b"]
    Orch -->|"/linkedin & /post"| LinkedIn["05 LinkedIn (gemma4:e4b)<br/>2-Step Confirm -> LinkedIn OAuth2"]
    Orch -->|"/rss or /rss-only"| RSS["06 RSS Flywheel (qwen3.5:9b)<br/>-> Crawl4AI -> gemma4:e4b Pitch + Hook"]
    Orch -->|"/web or /gemini"| Web["08 Live Web & Gemini Grounding<br/>(Configurable Model + Live News Fallback)"]
    Orch -->|"/improve or /rollback"| Improve["09 Self-Improve Loop<br/>Config + Workflow Patching + Git Auto-Snapshot"]
    Orch -->|"/health"| Watchdog["System Health Watchdog<br/>Ollama/GPU + Qdrant + Containers + Funnel TTLs"]

    Scholar --> Ingest["07 Memory Ingest<br/>Splitter -> nomic-embed-text"]
    Scraper --> Ingest
    LinkedIn --> Ingest
    RSS --> Ingest
    Web --> Ingest
    Vision --> Ingest

    Ingest --> Qdrant[("Qdrant :6333<br/>nightshift_memory (768d, 1 GB Auto-Prune)")]
    Orch <--> Qdrant
    Orch <--> Graph[("docs/WORK_MEMORY.md<br/>Shared Graph Leaflets")]
    Builder -->|"Private Tailscale / Optional Funnel URL"| Phone
```

---

## Hardware & Local Model Lineup (RTX 5060 Laptop — 8 GB VRAM)

All local models run on **native `CUDA0`** (`CUDA_MODULE_LOADING=EAGER`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_CONTEXT_LENGTH=32768`, `OLLAMA_MAX_LOADED_MODELS=1`):

| Model | Size | VRAM Fit | Assigned Role |
|---|---|---|---|
| `qwen3.5:9b` | 6.6 GB | **100% VRAM** | Fast Orchestrator routing, Jarvis Qdrant AI Agent, RSS triage, Self-Improve planner |
| `gemma4:e4b` | 6.6 GB | **100% VRAM** | LinkedIn post drafting, RSS flywheel pitches & hooks, Telegram photo vision |
| `nomic-embed-text` | 274 MB | **100% VRAM** | 768-dimension embeddings for Qdrant `nightshift_memory` |
| `qwen3-coder:30b` | 18 GB | Split GPU/CPU | Autonomous web prototype code generation (`Builder`) |
| `qwen3.8:27b` | 17 GB | Split GPU/CPU | Deep academic synthesis (`Scholar`) & long-form web analysis (`Content Scraper`) |
| `Systran/faster-whisper-small` | CPU-only | **0 MB VRAM** | Telegram voice-note transcription via `nightshift_speaches` |

---

## Services & Containers

| Service | Runtime | Port Binding | Role |
|---|---|---|---|
| `nightshift_n8n` | Docker (`n8nio/n8n:latest`) | `127.0.0.1:5678` | Orchestrates all 9 workflows (privately served over Tailscale HTTPS `:5678`) |
| `nightshift_crawl4ai` | Docker (`unclecode/crawl4ai:latest`) | `127.0.0.1:11235` | Headless browser web-to-markdown scraper (Bearer-token gated) |
| `nightshift_qdrant` | Docker (`qdrant/qdrant:latest`) | `127.0.0.1:6333-6334` | Long-term vector database (`nightshift_memory`, 1 GB auto-pruned) |
| `nightshift_speaches` | Docker (`speaches:latest-cpu`) | `127.0.0.1:8001` | Local CPU-only OpenAI-compatible Whisper speech-to-text |
| `deploy_runner.py` | Windows Python 3.12 `.venv` | `0.0.0.0:9000` (`X-NightShift-Token`) | Token-protected FastAPI runner: ephemeral Docker deployer (`:8100-8199`), auto-expiring Tailscale Funnels, zero-exposure Telegram poller, live progress & token counters, `/system/health` watchdog, Qdrant 1 GB pruner & safe Git auto-snapshots |

---

## Telegram Commands

| Command / Input | What It Runs |
|---|---|
| *Plain text / Voice note / Photo* | Ustaad (`qwen3.5:9b`) transcribes voice or analyzes photos (`gemma4:e4b`), searches Qdrant + `WORK_MEMORY.md`, and replies with elapsed time & token count |
| `/web <question>` or `/gemini <question>` | Searches live internet via configurable Gemini model (`gemini_web_model` + automatic fallback) with Google Search grounding (or free live News/Wiki fallback) |
| `/build <idea>` | `qwen3-coder:30b` generates a web app and launches an isolated 512 MB Docker container over private Tailscale TCP |
| `/list` / `/stop <name or port>` | Lists or shuts down running prototype containers |
| `/share <name>` / `/unshare <name>` | Opens a temporary public Tailscale Funnel HTTPS link (auto-expires after 120m TTL) or closes it early |
| `/health` | Runs the full NightShift system health watchdog (Ollama/GPU VRAM, Qdrant 1 GB cap, all 4 core containers, active prototypes & open Funnel TTLs) |
| `/scholar <topic>` | Pulls 15 OpenAlex papers into Qdrant and returns a concise synthesis |
| `/scrape <url> [question]` | Deep-scrapes any webpage via Crawl4AI and indexes it into Qdrant |
| `/audit <url>` | Audits a website's real HTTP headers, tech stack (hosting, framework, styling, animations, fonts/analytics), layout patterns, and gives a ready-to-use `/build` replication blueprint |
| `/rss` | Full Flywheel: scans 20 RSS items -> scrapes #1 pick -> drafts Prototype Pitch + pending LinkedIn Hook |
| `/rss-only` | Quick RSS headline scan only (skips scraping & LinkedIn drafting) |
| `/linkedin <topic or edits>` | Drafts or revises a LinkedIn post using `gemma4:e4b` (never publishes automatically) |
| `/post` (or `/confirm`) | Publishes the latest pending LinkedIn draft after your review |
| `/improve <change>` / `/rollback` | Safely updates `docs/jarvis_config.json` and/or live n8n workflows with automatic backups, safe Git auto-snapshots & instant undo |

---

## Documentation & How-To Wiki

- **[How-To Wiki Home](./docs/wiki/Home.md)**
  - [How to Set Up NightShift From Scratch](./docs/wiki/How-To-Setup-From-Scratch.md)
  - [How to Use Telegram Commands, Voice & Vision](./docs/wiki/How-To-Use-Telegram-Commands.md)
  - [How to Build, Test & Share Live Prototypes](./docs/wiki/How-To-Build-And-Share-Prototypes.md)
  - [How to Run the RSS Flywheel, Scholar, Scraper & LinkedIn](./docs/wiki/How-To-RSS-Flywheel-And-LinkedIn.md)
  - [How to Self-Improve Ustaad & Edit Workflows From Telegram](./docs/wiki/How-To-Self-Improve-And-Rollback.md)
  - [How to Monitor Health, Lock Down Firewall & Troubleshoot](./docs/wiki/How-To-Troubleshoot-And-Maintain.md)
- Full system manifest: [docs/MANIFEST.md](./docs/MANIFEST.md)
- Phase 2 architecture reference: [docs/nightshift_work_memory.md](./docs/nightshift_work_memory.md)
- Living agent handoff memory: [docs/WORK_MEMORY.example.md](./docs/WORK_MEMORY.example.md)
- Required environment variable template (no real values): [secrets.env.example](./secrets.env.example)
