# How to Set Up NightShift From Scratch

[<- Back to Wiki Home](./Home.md)

This guide walks through reproducing the complete **NightShift** stack on a Windows 11 PC with an NVIDIA GPU (tested on an RTX 5060 Laptop 8 GB VRAM).

---

## 1. Prerequisites
Install these four tools on Windows:
1. **Docker Desktop** (Linux containers / WSL2 backend enabled)
2. **Ollama** (Windows native installer)
3. **Python 3.12+**
4. **Tailscale** (signed into the same tailnet on your PC and phone)

---

## 2. Create Your External `secrets.env` File
Copy [secrets.env.example](../../secrets.env.example) to a folder **outside** `C:\NightShift` (for example, `C:\Users\<you>\secrets.env`) and fill in your values.

> **Important formatting rule:** Comments in `.env` files MUST start with `#` (never `//`), and every `KEY=VALUE` must be on its own line.

Required keys:
- `TELEGRAM_BOT_TOKEN` - Bot token from Telegram `@BotFather`
- `CRAWL4AI_API_TOKEN` - Random 64-character hex string (required so Crawl4AI binds outside container loopback)
- `RUNNER_INTERNAL_TOKEN` - Long random shared secret for `X-NightShift-Token` authentication between n8n and `deploy_runner.py`
- `PC_TAILSCALE_IP` - Your PC's Tailscale IPv4 (`tailscale ip -4`)
- `GEMINI_CONNECTION_API_KEY` *(optional)* - Free or paid key from [Google AI Studio](https://aistudio.google.com/apikey) for live Gemini web grounding

Update the `env_file` path in `infra/docker-compose.yml` to point to your external `secrets.env`.

---

## 3. Configure Ollama for Native CUDA (8 GB VRAM)
Run these commands in PowerShell, then quit and reopen Ollama from the system tray:

```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_HOST", "0.0.0.0", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_VULKAN", "0", "User")
[Environment]::SetEnvironmentVariable("CUDA_MODULE_LOADING", "EAGER", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "32768", "User")
```

Pull the 5 local models:
```powershell
ollama pull qwen3.5:9b
ollama pull gemma4:e4b
ollama pull nomic-embed-text
ollama pull qwen3-coder:30b
ollama pull qwen3.8:27b
```

---

## 4. Boot the 4 Docker Services
```powershell
Set-Location C:\NightShift\infra
docker compose up -d
```

Initialize the Qdrant vector collection (`768` dimensions for `nomic-embed-text`) and download the CPU Whisper model into Speaches:
```powershell
Invoke-RestMethod -Method Put -Uri "http://127.0.0.1:6333/collections/nightshift_memory" `
  -ContentType "application/json" -Body '{"vectors":{"size":768,"distance":"Cosine"}}'

curl.exe -s -X POST "http://127.0.0.1:8001/v1/models/Systran%2Ffaster-whisper-small"
```

---

## 5. Set Up and Start the Deploy Runner
```powershell
python -m venv C:\NightShift\runner\.venv
& C:\NightShift\runner\.venv\Scripts\pip.exe install -r C:\NightShift\runner\requirements.txt
& C:\NightShift\runner\start_runner.ps1
```

On startup, `deploy_runner.py` verifies `RUNNER_INTERNAL_TOKEN`, launches the 5-minute Tailscale Funnel TTL watchdog, and registers all 17 slash commands into your Telegram bot's `/` menu automatically.

---

## 6. Import & Publish All 9 n8n Workflows
```powershell
docker exec -u node nightshift_n8n mkdir -p /tmp/ns_import
docker cp C:\NightShift\infra\workflows\. nightshift_n8n:/tmp/ns_import/
docker exec -u node nightshift_n8n n8n import:workflow --separate --input=/tmp/ns_import
docker exec -u node nightshift_n8n rm -rf /tmp/ns_import

# Publish sub-workflows first, then the Orchestrator
foreach ($id in @("NS124MemI0000007","NS124Build000002","NS124Schol000003","NS124Scrap000004","NS124Link0000005","NS124Rss00000006","NS124Web00000008","NS124Impr0000009","NS124Orch0000001")) {
    docker exec -u node nightshift_n8n n8n publish:workflow --id=$id
}
docker restart nightshift_n8n
```

---

## 7. Serve n8n Privately Over Tailscale
```powershell
& "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=5678 http://127.0.0.1:5678
```

Open n8n from your PC or phone, connect your **Telegram**, **Ollama**, **Qdrant** (`http://nightshift_qdrant:6333`), and **LinkedIn** credentials under **Credentials**, and send `/health` to your bot on Telegram!
