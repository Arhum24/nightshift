# How to Monitor Health, Lock Down Firewall & Troubleshoot

[<- Back to Wiki Home](./Home.md)

---

## 1. Check Everything in One Tap (`/health`)
Send **`/health`** in Telegram to get a live status card from `GET /system/health`:
- **Ollama & GPU:** API version, loaded model, RTX 5060 VRAM used/total, and GPU utilization %
- **Qdrant Memory:** Disk usage vs. your **1024 MB (1 GB)** auto-prune cap + vector count
- **Core 4 Containers:** Running & health state of `nightshift_n8n`, `nightshift_crawl4ai`, `nightshift_qdrant`, and `nightshift_speaches`
- **Active Prototypes & Open Funnels:** Running ports + remaining minutes before any public Funnel auto-closes

---

## 2. Lock Down Port `9000` in Windows Firewall (Recommended)
`deploy_runner.py` already requires the `X-NightShift-Token` header on every endpoint except `GET /health`. For defense-in-depth, restrict TCP port `9000` to your local Docker/WSL2 subnet only.

Find your current WSL2 vEthernet IP/prefix:
```powershell
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -match "WSL|Docker|vEthernet" }
```

Then run in **PowerShell as Administrator** (replacing `172.30.144.0/20` if WSL2 assigned a different subnet after a reboot):
```powershell
New-NetFirewallRule `
  -DisplayName "NightShift Runner - Allow WSL2 Docker Subnet (TCP 9000)" `
  -Direction Inbound `
  -Action Allow `
  -Protocol TCP `
  -LocalPort 9000 `
  -RemoteAddress 172.30.144.0/20 `
  -Profile Any
```
*(Ensure no broad "Allow Python on Private/Public port 9000" rule exists so Windows Firewall's default inbound block rejects LAN/Wi-Fi traffic while allowing WSL2 Docker traffic.)*

---

## 3. Restarting Services After a PC Reboot
1. Open **Docker Desktop** (starts `nightshift_n8n`, `nightshift_crawl4ai`, `nightshift_qdrant`, and `nightshift_speaches` automatically via `restart: unless-stopped`).
2. Confirm **Ollama** is running in the system tray (`curl.exe http://127.0.0.1:11434/`).
3. Start the Deploy Runner:
   ```powershell
   & C:\NightShift\runner\start_runner.ps1
   ```
   *(Tip: Add a Windows Task Scheduler task at logon pointing to `start_runner.ps1` so it launches automatically after every reboot.)*

---

## 4. Common Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `docker compose up` fails reading `secrets.env` | Comment starts with `//` instead of `#`, or two keys merged onto one line | Use `#` for comments and ensure one `KEY=VALUE` per line, then run `docker compose up -d --force-recreate nightshift_n8n` |
| `401 Unauthorized` in runner logs from n8n | `nightshift_n8n` hasn't been recreated after adding/changing `RUNNER_INTERNAL_TOKEN` | Run `docker compose up -d --force-recreate nightshift_n8n` in `C:\NightShift\infra` |
| Ollama CUDA `0xc0000409` error on RTX 5060 | Missing `CUDA_MODULE_LOADING=EAGER` | Confirm Windows User env vars (`CUDA_MODULE_LOADING=EAGER`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_VULKAN=0`) and restart Ollama |
| Qdrant disk usage nears 1 GB | Heavy Scholar / RSS / Scrape indexing | `deploy_runner.py` auto-prunes the oldest 15% of points above `1024 MB` automatically (or trigger manually via `POST /memory/prune` with `X-NightShift-Token`) |
| Telegram `/` menu doesn't show new commands | Telegram client cached the old menu | Close the bot chat back to the chat list and reopen `@<YourNightShiftBot>` |
| Docker or n8n restarts mid-question | In-flight message was never acknowledged | `deploy_runner.py` tracks unacknowledged messages in `runner/pending_messages.json` (4-minute lease, max 1 retry), automatically cleans up orphaned progress bubbles on startup, and replays the interrupted message automatically once n8n is back up |
