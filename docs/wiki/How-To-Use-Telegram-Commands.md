# How to Use Telegram Commands, Voice & Vision

[<- Back to Wiki Home](./Home.md)

Your Telegram bot (`@<YourNightShiftBot>`) polls privately every **5 seconds** with **zero public ports** exposed.

---

## Finding Your Shortcuts Inside Telegram
You never need to memorize commands:
1. **Tap the `/` (Menu) button** next to the Telegram message box to see a clickable list of all 17 commands with descriptions.
2. **Send `/help`** anytime for a grouped cheat sheet right inside the chat.

---

## Supported Input Types

### 1. Plain Text (Natural Language)
Just chat normally with **Ustaad**. He searches both your recent `WORK_MEMORY.md` graph leaflets and your long-term **Qdrant** vector memory before replying.
- Example: *"What did Scholar find earlier about speculative decoding?"*
- Example: *"What in the RSS feeds could be turned into a small mobile app?"*

### 2. Voice Notes (CPU-Only Whisper via Speaches)
Hold the microphone icon in Telegram and speak normally.
- NightShift downloads your voice note, transcribes it locally on CPU (`Systran/faster-whisper-small`, using **0 MB** of GPU VRAM), and sends the transcript straight into Ustaad.
- Example: Say *"Hey Ustaad, check my RSS headlines and give me two prototype ideas."*

### 3. Photos & Screenshots (Gemma 4 Vision)
Send any photo (whiteboard sketch, app UI screenshot, error message, receipt) with or without a caption.
- `gemma4:e4b` extracts visible text, diagrams, and context on your RTX 5060, automatically indexes the extraction into Qdrant (`nightshift_memory`), and hands it to Ustaad so you can ask follow-up questions later!

### 4. Live Internet & Gemini Grounded Search (`/web` or `/gemini`)
Open-source local models have a fixed training cutoff. Whenever you need up-to-date news, release versions, or market info:
- Send: `/web what is the latest stable Python version?`
- Or: `/gemini compare the top baby color-learning apps on the App Store`
- NightShift calls the configured Gemini model (`gemini_web_model` in `docs/jarvis_config.json`, with automatic fallback if a model deprecates) using live **Google Search Grounding** and cites real source links. If Gemini is unavailable, it falls back automatically to live Google News RSS + Wikipedia.

### 5. Website Tech-Stack & Architecture Audit (`/audit <url>`)
Want to see how a cool portfolio, resume site, or SaaS landing page was built so you can learn from or replicate it?
- Send: `/audit https://astro.build` (or `/audit stripe.com`)
- NightShift inspects real HTTP headers, HTML DOM, script/CSS bundles, hosting/CDN, frameworks, UI/animation libraries, security headers, and rendered layout via Crawl4AI, then gives you a clear tech breakdown + step-by-step replication guide + a ready-to-use `/build` prompt — and indexes it into Qdrant so you can reference it later!

---

## Reading the Progress Indicator & Reply Footer
- **While working:** You will see Telegram's *"typing..."* indicator plus a single updating status line (for example, `Thinking through your question, hang tight... (5s)`). Once the answer is ready, that temporary bubble disappears cleanly.
- **At the bottom of every reply:** You get an italicized runtime and token summary:
  `Time: 14s  |  Tokens: 1,420 (Total: 12,850)`
  This shows exact elapsed seconds, tokens used for that request, and your cumulative token count.
