# How to Run the RSS Flywheel, Scholar, Scraper & LinkedIn

[<- Back to Wiki Home](./Home.md)

Every research and content workflow writes **both** a linked leaflet into `docs/WORK_MEMORY.md` **and** searchable vector chunks into Qdrant (`nightshift_memory`) so Ustaad remembers everything across sessions.

---

## 1. Run the Full RSS Flywheel (`/rss`) - or Headlines Only (`/rss_only`)
NightShift monitors your Google Alerts Reddit feed (`r/SaaS`, `r/webdev`, `r/Entrepreneur`) automatically every day at **12:00 PM**, or anytime on demand:

- **Full Flywheel (`/rss`):**
  1. Reads up to **20 items** from your feed.
  2. `qwen3.5:9b` triages the feed and picks the **#1 standout opportunity**.
  3. Automatically chains into **Content Scraper** (Crawl4AI) to read the full article/thread.
  4. `gemma4:e4b` drafts a **2-sentence Prototype Pitch** (ready for `/build`) AND a **LinkedIn Hook + Post** saved as `pending_confirmation` (nothing is published automatically!).
  5. Indexes all 20 items + the deep dive into Qdrant.
- **Headlines Only (`/rss_only` or `/rss-only`):**
  Runs just the fast `qwen3.5:9b` headline triage + Qdrant indexing without scraping or drafting a LinkedIn post.

---

## 2. Search Academic Papers (`/scholar`)
```text
/scholar speculative decoding for local LLMs
```
- Fetches the top **15 most-cited papers** from the OpenAlex API.
- Reconstructs full abstracts and indexes all 15 into Qdrant `nightshift_memory`.
- Synthesizes a clean Telegram brief with key takeaways, citations, and DOI links.

---

## 3. Deep-Scrape Any Webpage (`/scrape`)
```text
/scrape https://example.com focus on pricing and technical architecture
```
- Calls `nightshift_crawl4ai` (`POST /md` with Bearer token) to render JavaScript pages into clean Markdown.
- Summarizes according to your instructions and indexes the scraped page into Qdrant.

---

## 4. Safe 2-Step LinkedIn Posting (`/linkedin` -> `/post`)
NightShift **never** publishes to LinkedIn without your explicit confirmation.

1. **Draft or Revise (`/linkedin`):**
   - `/linkedin write a post about building a private local AI agent on an 8GB laptop GPU`
   - Or reference shared memory: *"Draft a LinkedIn post based on the top RSS topic we found today"*
   - `gemma4:e4b` writes the post, saves it as `pending_confirmation` in `WORK_MEMORY.md` + Qdrant, and sends you the exact word-for-word preview in Telegram.
   - Want edits? Just reply `/linkedin make the hook shorter and add a bullet list`.
2. **Confirm & Publish (`/post`):**
   - When you're happy with the preview, reply **`/post`** (or `/confirm`).
   - NightShift fetches the exact pending draft, publishes it to your LinkedIn profile via your n8n LinkedIn OAuth2 credential, and logs a linked `root/linkedin/published` leaflet.
   - *(Tip: LinkedIn OAuth2 tokens expire every ~60 days. If LinkedIn ever rejects a post due to an expired token, your draft stays saved in memory - just click **Reconnect** on your LinkedIn credential in n8n and send `/post` again.)*
