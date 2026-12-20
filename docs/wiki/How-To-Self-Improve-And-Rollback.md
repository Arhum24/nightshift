# How to Self-Improve Ustaad & Edit Workflows From Telegram

[<- Back to Wiki Home](./Home.md)

The **Self-Improve Loop** (`09_self_improve.json`) lets you change Ustaad's personality, rules, AND live n8n workflow settings straight from Telegram - with automatic backups, safe Git snapshots, and one-command undo.

---

## 1. Change Ustaad's Tone, Rules, or Limits
Examples:
- `/improve keep replies under 5 short bullets unless I ask for detail`
- `/improve add https://hnrss.org/frontpage to my RSS feeds`
- `/improve change gemini_web_model to gemini-3.8-flash`

Changes are saved to `docs/jarvis_config.json` (with an automatic timestamped backup in `docs/config_backups/`) and take effect on your **very next message** with zero restart.

---

## 2. Edit Real n8n Workflows From Telegram
Because `09_self_improve.json` inspects `GET /workflows/summary` and applies structured operations via `POST /workflows/patch`, you can also edit live workflows safely:
- **Schedules:** `/improve change the daily RSS check time from 12 PM to 9 AM`
- **Polling speed:** `/improve change Telegram polling from 5 seconds to 10 seconds`
- **Models:** `/improve switch Content Scraper to use qwen3.5:9b for faster runs`
- **Query limits / parameters:** `/improve change Scholar to fetch 20 papers per search`

### Built-In Safety Guarantees
1. **Automatic Backup:** Every workflow edit saves a timestamped copy to `docs/workflow_backups/` before modifying anything.
2. **Auto-Import & Republish:** `deploy_runner.py` validates the JSON, imports it into `nightshift_n8n`, and republishes it automatically.
3. **Auto-Rollback on Failure:** If n8n ever rejects the patched workflow during import or publish, `deploy_runner.py` immediately restores the backup so your bot never breaks.
4. **Safe Git Auto-Snapshot:** After a successful workflow patch or rollback, `deploy_runner.py` stages ONLY an explicit allowlist of safe files (`docs/jarvis_config.json`, `docs/WORK_MEMORY.md`, `infra/workflows/*.json`, `infra/docker-compose.yml`, `runner/deploy_runner.py`, `secrets.env.example`), runs a pre-commit guard that aborts if any real `.env`, `secret`, `.sqlite`, `backup`, or `prototypes/` file is staged, commits, and pushes to `origin main`.

---

## 3. Undo Anytime (`/rollback`)
Don't like the last change? Simply send:
```text
/rollback
```
NightShift restores the most recent workflow and/or config backup, republishes cleanly, and creates a rollback Git snapshot.
