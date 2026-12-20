# NightShift - Living Work Memory & Workflow Graph (Template)

Copy this file to `docs/WORK_MEMORY.md` (gitignored so your personal chat memory never gets committed to a public repo).

`deploy_runner.py` automatically appends Section 6 (a human-readable ASCII leaflet tree + synchronized JSON graph) to `docs/WORK_MEMORY.md` whenever your n8n workflows run.

---

## 1. Current Live State Snapshot

| Component | Status | Notes |
|---|---|---|
| `nightshift_n8n` | Running | `127.0.0.1:5678` (privately served over Tailscale HTTPS) |
| `nightshift_crawl4ai` | Running | `127.0.0.1:11235` (Bearer token gated) |
| `nightshift_qdrant` | Running | `127.0.0.1:6333-6334` (`nightshift_memory`, 768-dim Cosine, 1 GB cap) |
| `nightshift_speaches` | Running | `127.0.0.1:8001->8000` (CPU-only `Systran/faster-whisper-small`) |
| `deploy_runner.py` | Running | `0.0.0.0:9000` (`X-NightShift-Token` middleware, auto-expiring Funnels, `/system/health`, `/web/audit`, token counter, safe Git auto-snapshots) |
| Ollama | Running | Local CUDA (`OLLAMA_HOST=0.0.0.0`, `CUDA_MODULE_LOADING=EAGER`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_CONTEXT_LENGTH=32768`) |
| n8n Workflows | 10 Active | `01_orchestrator` through `10_site_audit` + `Memory_Ingest` |

---

## 2. Notes & Verification Log
- Record local setup milestones and verification runs here.
