# How to Build, Test & Share Live Prototypes

[<- Back to Wiki Home](./Home.md)

NightShift lets you go from an idea texted on your phone to a live running web app in an isolated Docker container in ~1-2 minutes.

---

## 1. Build & Deploy an App (`/build`)
Send:
```text
/build a dark-mode pomodoro timer web app with start, pause, reset, and session counter
```

What happens behind the scenes:
1. `qwen3-coder:30b` generates the app files, dependencies, and startup command.
2. `deploy_runner.py` writes the files to `C:\NightShift\prototypes\<project-name>\`.
3. It launches an ephemeral Docker container (`auto_remove=True`, capped at `512m` RAM) on `127.0.0.1:<8100-8199>`.
4. It creates a private **Tailscale Serve TCP** proxy (`http://<PC_TAILSCALE_IP>:<port>`) so it bypasses Windows Firewall and works straight on your phone with zero DNS issues.
5. Ustaad sends you the clickable link right in Telegram.

---

## 2. Check Running Prototypes (`/list`)
Send:
```text
/list
```
Shows every running prototype name, stack, port, and URL.

---

## 3. Share a Prototype With Family or Friends (`/share`)
By default, prototypes are **100% private** to your Tailscale devices. When you want to show a prototype to your brother, cousin, or a friend who does **not** have Tailscale:

```text
/share basic-calculator
```

What happens:
- `deploy_runner.py` opens a temporary **Tailscale Funnel HTTPS** link (on port `8443`, `10000`, or `443` - supporting up to 3 shared demos at once), such as `https://<your-host>.ts.net:8443`.
- Your n8n dashboard (`:5678`) remains **100% private** (`tailnet only`).
- **Auto-Expiry Safety Net:** Every shared link has a **120-minute TTL** stored in `runner/ports.json`. A background watchdog checks every 5 minutes, automatically closes expired Funnels, and texts you on Telegram: `Auto-closed public Funnel for <app> after 120m`.

---

## 4. Close a Public Link Early (`/unshare`)
```text
/unshare basic-calculator
```
Immediately turns off the public Tailscale Funnel while keeping the container running privately for you.

---

## 5. Stop and Remove a Prototype (`/stop`)
```text
/stop basic-calculator
```
Stops the container (Docker auto-removes it because `auto_remove=True`), removes the private Tailscale TCP proxy, AND closes any open public Funnel port automatically.
