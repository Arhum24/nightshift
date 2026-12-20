# NightShift — Phase 2 Work Memory (GPU, Qdrant RAG, Flywheel, Voice & Vision)

> **Overview:** Technical architecture and operations reference for NightShift (GPU/CUDA, Qdrant RAG, RSS Flywheel, Voice/Vision, and Security Hardening).
> **Strict Security Rule:** Never read, open, or print any real `secrets.env` file. Only environment variable names are documented below.
> **Live Workflow Leaflets Graph:** See [WORK_MEMORY.md](./WORK_MEMORY.md) (Section 6) for the live auto-updating parent/child workflow tree, and [MANIFEST.md](./MANIFEST.md) for the base bootstrap blueprint.

---

## 1. Phase 2A — Verified GPU Backend, Driver & Installed Models

### Hardware & Driver Snapshot (Verified `2026-12-19`)
| Field | Verified Value |
|---|---|
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU (`8,151 MiB` VRAM, WDDM) |
| NVIDIA Driver / KMD Version | `616.56` |
| CUDA UMD Version | `13.4` |
| Active Ollama Backend | **Native CUDA (`CUDA0`)** — Blackwell `0xc0000409` crash resolved! |
| Backup Before Phase 2 | `C:\NightShift\infra\workflows\backup\workflows_pre_phase2.json` (`8` workflows, `80,561` bytes) |

### Verified Windows User Environment Variables (Ollama)
- `OLLAMA_HOST=0.0.0.0` (allows Docker containers to reach Ollama at `http://host.docker.internal:11434`)
- `OLLAMA_VULKAN=0` (and `OLLAMA_LLM_LIBRARY` cleared so native `CUDA0` is active)
- `CUDA_MODULE_LOADING=EAGER` (key fix that eliminated the RTX 5060 Blackwell `cudaFuncSetAttribute` / `0xc0000409` crash!)
- `OLLAMA_KV_CACHE_TYPE=q8_0` (cuts KV cache VRAM usage in half so 32k context fits cleanly)
- `OLLAMA_MAX_LOADED_MODELS=1` (ensures smooth 1-model-at-a-time VRAM swapping)
- `OLLAMA_CONTEXT_LENGTH=32768`

### Installed Ollama Models (5 Total)
| Model | Size | Fit on RTX 5060 (8 GB VRAM) | Role |
|---|---|---|---|
| `qwen3.5:9b` | `6.6 GB` | **100% GPU VRAM (fast!)** | Orchestrator routing/triage, Jarvis Qdrant AI Agent, RSS Feed triage |
| `gemma4:e4b` | `6.6 GB` | **100% GPU VRAM (fast!)** | LinkedIn post drafting, RSS Flywheel pitches & hooks, Telegram photo Vision extraction |
| `nomic-embed-text:latest` | `274 MB` | **100% GPU VRAM** | 768-dimension semantic vector embeddings for Qdrant `nightshift_memory` |
| `qwen3-coder:30b` | `18 GB` | `71% CPU / 29% GPU` (`32768` ctx) | Builder code generation & container prototype authoring |
| `qwen3.8:27b` | `17 GB` | Split CPU/GPU | Deep academic synthesis (Scholar) & long-article analysis (Content Scraper) |

---

## 2. Phase 2B — Qdrant Vector Memory & Model-to-Workflow Architecture

### Qdrant Service (`nightshift_qdrant`)
- **Docker Service:** `qdrant` (`container_name: nightshift_qdrant`, `image: qdrant/qdrant:latest`, `restart: unless-stopped`)
- **Ports (Localhost Only):** `127.0.0.1:6333:6333` (HTTP API + Web Dashboard at `http://127.0.0.1:6333/dashboard`) and `127.0.0.1:6334:6334` (gRPC)
- **Internal URL from n8n:** `http://nightshift_qdrant:6333`
- **Persistent Storage:** `C:\NightShift\infra\qdrant_storage` → `/qdrant/storage`

### Qdrant Collection Schema (`nightshift_memory`)
- **Collection Name:** `nightshift_memory`
- **Vectors:** `size: 768`, `distance: "Cosine"` (matches `nomic-embed-text`)
- **Chunking Strategy (in `Memory_Ingest.json`):** `Recursive Character Text Splitter` (`chunkSize: 1000`, `chunkOverlap: 150`)
- **Stored Payload Metadata:**
  - `source_agent` (`scholar`, `content_scraper`, `linkedin_draft`, `linkedin_published`, `rss_flywheel`, `vision_gemma4`)
  - `title` (human-readable document title)
  - `url` (source article/paper URL if applicable)
  - `tags` (comma-separated topic tags)
  - `ingested_at` (ISO-8601 UTC timestamp)
- **Verified Live:** `status: green`, `points_count: 13`, `vectors_size: 768`

### Model-to-Workflow Mapping (All 7 Published & Active)
| Workflow ID | File | Name | Model(s) / Engine | Writes to Memory |
|---|---|---|---|---|
| `NS124Orch0000001` | `01_orchestrator.json` | NightShift - 01 Orchestrator (Jarvis) | `qwen3.5:9b` (Router + AI Agent w/ Qdrant `retrieve-as-tool` + `nomic-embed-text`), `Speaches` (Voice), `gemma4:e4b` (Vision) | `WORK_MEMORY.md` leaflets + Qdrant Vision ingest |
| `NS124Build000002` | `02_builder.json` | NightShift - 02 Builder (qwen3-coder) | `qwen3-coder:30b` + Deploy Runner `:9000` | `WORK_MEMORY.md` (`root/builder/<slug>`) |
| `NS124Schol000003` | `03_scholar.json` | NightShift - 03 Scholar (OpenAlex + qwen3.8) | OpenAlex API + `qwen3.8:27b` | `WORK_MEMORY.md` + `Memory_Ingest` (Qdrant) |
| `NS124Scrap000004` | `04_content_scraper.json` | NightShift - 04 Content Scraper (Crawl4AI + qwen3.8) | Crawl4AI `:11235` + `qwen3.8:27b` | `WORK_MEMORY.md` + `Memory_Ingest` (Qdrant) |
| `NS124Link0000005` | `05_linkedin.json` | NightShift - 05 LinkedIn Post Automation | `gemma4:e4b` (Draft/Revise) + LinkedIn OAuth2 (Publish after `/post`) | `WORK_MEMORY.md` + `Memory_Ingest` (Qdrant) |
| `NS124Rss00000006` | `06_rss_feed.json` | NightShift - 06 RSS Feed Monitor (Flywheel) | `qwen3.5:9b` triage → `Content_Scraper` (Crawl4AI) → `gemma4:e4b` Pitch + LinkedIn Hook | `WORK_MEMORY.md` (`rss` + pending `linkedin_draft`) + `Memory_Ingest` (Qdrant) |
| `NS124MemI0000007` | `Memory_Ingest.json` | NightShift - 07 Memory Ingest (Qdrant) | `Recursive Character Text Splitter` + `nomic-embed-text` → Qdrant `insert` | Qdrant `nightshift_memory` |
| `NS124Web00000008` | `08_web_gemini.json` | NightShift - 08 Live Web & Gemini Search | Configurable Gemini model (`gemini_web_model` + automatic fallback) with Google Search Grounding, or free live Google News + Wikipedia + `qwen3.5:9b` | `WORK_MEMORY.md` + `Memory_Ingest` (Qdrant) |
| `NS124Impr0000009` | `09_self_improve.json` | NightShift - 09 Self-Improve Loop | `qwen3.5:9b` planner -> `POST /config/jarvis/apply` & `POST /workflows/patch` (auto-backup + live republish + safe Git auto-snapshot) & `/rollback` | `docs/jarvis_config.json`, `infra/workflows/*.json`, `WORK_MEMORY.md` |
| `NS124Audit000010` | `10_site_audit.json` | NightShift - 10 Website Tech Stack Auditor | `POST /web/audit` (HTTP headers + DOM + security headers) + Crawl4AI rendered layout + `qwen3.5:9b` replication blueprint | `WORK_MEMORY.md` (`root/audit/<domain>`) + `Memory_Ingest` (Qdrant) |

### Phase 3A & 3B Hardening, Watchdog & UX Upgrades
- **Internal Runner Auth (`X-NightShift-Token`):** `deploy_runner.py` fails loudly at startup if `RUNNER_INTERNAL_TOKEN` is missing and validates every route except `GET /health` via `hmac.compare_digest`.
- **Auto-Expiring Tailscale Funnels (`/share`):** Default 120-minute TTL stored in `runner/ports.json`; FastAPI `lifespan` watchdog auto-closes expired public Funnels every 5 minutes and notifies Telegram.
- **System Health Watchdog (`/health`):** Protected `GET /system/health` checks Ollama/RTX 5060 VRAM, Qdrant 1 GB cap, all 4 core containers, active prototypes, and remaining Funnel TTLs.
- **Telegram UX:** Native `/` command menu registered automatically via `setMyCommands` (18 commands including `/audit`, `/health`, `/help`), human-friendly progress updates, and `Time: Xs | Tokens: X (Total: Y)` footer on every reply.

### Ingestion Limits & 1 GB Qdrant Auto-Pruner
- **Scholar:** Fetches up to **15 OpenAlex papers** per search (full abstracts indexed into Qdrant; top 5 summarized concisely for Telegram).
- **RSS Monitor:** Indexes all **20 Google Alerts items** into Qdrant; supports both `/rss` (full flywheel) and `/rss-only` (quick headlines only).
- **Qdrant 1 GB Cap (`qdrant_max_mb: 1024`):** `deploy_runner.py` checks `qdrant_storage` disk usage via `/memory/stats` and automatically prunes the oldest 15% of Qdrant points (by `metadata.ingested_at`) whenever disk usage exceeds 1 GB.

### Telegram Formatting & Informal Jarvis Persona
- `Format Final Telegram Reply` converts `**bold**`, headings, `` `code` ``, and `- bullets` into clean Telegram HTML (`<b>`, `<code>`, `•`) with generous paragraph spacing and zero `??` encoding artifacts.
- Jarvis's relaxed, informal persona and custom rules live in `C:\NightShift\docs\jarvis_config.json` and can be updated anytime via `/improve <request>` or undone via `/rollback`.

### How the RSS Flywheel Works (Plain English)
Every day at **12:00 PM** (or whenever you send `/rss` on Telegram):
1. `qwen3.5:9b` reads your Google Alerts Reddit feed (`r/SaaS`, `r/webdev`, `r/Entrepreneur`) and picks the **#1 highest-signal opportunity**.
2. It automatically calls **Content Scraper** (`NS124Scrap000004`) to fetch the full webpage via Crawl4AI and index it into Qdrant.
3. `gemma4:e4b` writes a **2-sentence Prototype Pitch** (ready for `/build ...`) AND a **ready-to-approve LinkedIn Post** saved as `pending_confirmation` in `WORK_MEMORY.md` (so you can simply reply `/post` if you like it, or `/linkedin <edits>` to tweak it).

---

## 3. Phase 2C — Telegram Voice & Vision Upgrade

### Speaches CPU-Only Speech-to-Text (`nightshift_speaches`)
- **Docker Service:** `speaches` (`container_name: nightshift_speaches`, `image: ghcr.io/speaches-ai/speaches:latest-cpu`, `restart: unless-stopped`)
- **Ports (Localhost Only):** `127.0.0.1:8001:8000`
- **Internal URL from n8n:** `http://nightshift_speaches:8000/v1/audio/transcriptions`
- **Pre-loaded Model:** `Systran/faster-whisper-small` (stored persistently in `C:\NightShift\infra\speaches_cache`)
- **VRAM Usage:** `0 MiB` (CPU-only, keeping your RTX 5060 8 GB VRAM 100% free for Ollama!)

### Orchestrator Modality Routing (Zero Public Exposure, 5-Second Polling)
`deploy_runner.py` (`GET /telegram/poll`) detects `message_type` (`text`, `voice`, or `photo`) and `01_orchestrator.json` branches immediately after starting the live Telegram progress counter:
- **Text (`message.text`):** Goes directly into shared memory lookup → Jarvis (`qwen3.5:9b`).
- **Voice Note (`message.voice`):** Shows `🎤 Transcribing voice note (Speaches)...` → downloads `.oga` via Telegram node → `POST http://nightshift_speaches:8000/v1/audio/transcriptions` (`Systran/faster-whisper-small`) → feeds transcript to Jarvis (so you can literally speak *"Jarvis, check my RSS feed"* or *"Jarvis, draft a LinkedIn post about..."*!).
- **Photo (`message.photo`):** Shows `👁️ Analyzing photo (gemma4:e4b)...` → downloads highest-res image via Telegram node → base64 encodes → sends to Ollama `gemma4:e4b` with your caption → indexes visual extraction into Qdrant via `Memory_Ingest` → feeds visual analysis + caption to Jarvis!

---

## 4. Credentials to Verify in the n8n UI (`https://<your-tailnet-host>.ts.net:5678`)

No existing credentials were deleted or modified. Please check these 4 credentials under **Credentials** in the n8n UI:
1. **`Telegram account`** (`<YOUR_TELEGRAM_CRED_ID>`) — Already verified & active on `Send Telegram Reply`, `Download Voice File`, `Download Photo File`, and `Send Scheduled RSS Digest`.
2. **`Ollama account`** (`<YOUR_OLLAMA_CRED_ID>`) — Already verified live by `Memory_Ingest` (`nomic-embed-text` → Qdrant); make sure its Base URL is `http://host.docker.internal:11434`.
3. **`NightShift Qdrant`** (`NS124Qdrant00001`) — Auto-imported for local Docker networking (`http://nightshift_qdrant:6333`, empty API key) and already verified live by `Memory_Ingest` (`points_count=13`).
4. **`LinkedIn account`** (`<YOUR_LINKEDIN_CRED_ID>`) — Used by `NightShift - 05 LinkedIn Post Automation` (`person: <YOUR_LINKEDIN_PERSON_ID>`). Open it and click **Reconnect** if your LinkedIn OAuth2 token has expired (tokens last ~60 days).

---

## 5. Quick Test Commands (Telegram & PowerShell)

### Test from Your Phone in Telegram (`@<YourNightShiftBot>`)
- **Fast Text + Qdrant RAG Recall:** `"Jarvis, what did the RSS flywheel just find and pitch?"` *(uses `qwen3.5:9b` + Qdrant `nightshift_memory` tool!)*
- **Voice Note Test:** Hold the mic icon in Telegram and say: *"Jarvis, check our shared memory and summarize our latest research."* *(watch the live `🎤 Transcribing...` counter!)*
- **Photo / Vision Test:** Send a photo of a whiteboard, code screenshot, or UI mockup with caption *"Explain what this architecture does and save it to memory."* *(uses `gemma4:e4b` + auto-indexes into Qdrant!)*
- **LinkedIn 2-Step Confirmation:** Send `/linkedin write a post about running voice, vision, and Qdrant locally on an 8GB laptop GPU` → review preview → reply `/post` only when you want it live.
- **RSS Flywheel On-Demand:** Send `/rss`
- **Prototype Builder:** Send `/build a clean pomodoro timer web app` → open Tailscale URL → `/list` → `/stop <name>`

### Local Health & Verification Commands (PowerShell)
```powershell
# 1. Check all 4 Docker containers
docker ps --filter "name=nightshift" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"

# 2. Check Qdrant health + indexed vector count
curl.exe -s http://127.0.0.1:6333/healthz
curl.exe -s http://127.0.0.1:6333/collections/nightshift_memory

# 3. Check Speaches CPU STT models
curl.exe -s http://127.0.0.1:8001/v1/models

# 4. Check Ollama GPU offload & installed models
ollama list
ollama ps

# 5. Check Deploy Runner + Shared Memory + Qdrant semantic search
curl.exe -s http://127.0.0.1:9000/health
curl.exe -s "http://127.0.0.1:9000/memory/context?query=SaaS+flywheel"
```
