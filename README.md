# DealFinder-AI

A local web app that collects second-hand listings from **Avito.ma** and **Facebook Marketplace**, uses **local Ollama (default)** or **Gemini (optional)** to extract specs, spot hidden details and red flags (French, Arabic, Darija, and English), rank listings against your budget, and give buying and negotiation advice.

No containers, no build step — just Python and a browser.

## Setup

```bash
git clone https://github.com/zombieB0Y/DealFinder-AI.git
cd DealFinder-AI

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Defaults to local Ollama. Only set GEMINI_API_KEY if you want to switch to Gemini API.
```

Start the app:

```bash
python dealfinder.py
```

Then open **http://127.0.0.1:8000** (it tries to open automatically unless you pass `--no-browser`).

Optional flags: `--host 127.0.0.1`, `--port 8000`, `--no-browser`.

## Features

- **Hunt management (create & edit):** Save searches with plain-language description, search keywords, max budget in MAD, preferred city, notes/priorities, optional custom Avito URL, and optional auto-refresh interval. Edit any active hunt anytime via **Edit hunt** (`PATCH`/`PUT /api/hunts/{id}`).
- **Smart Avito.ma fetching:**
  - Parses Avito's `__NEXT_DATA__` payload directly — capturing full untruncated descriptions, unpriced ads (`Demander le prix`), official **condition tags** (`Neuf`, `Très bon`, `Bon état`), **category**, exact **posted timestamps** (`listTime`), and **photos**.
  - Normalizes unit spacing (`32 gb` → `32gb`) and French/English units (`32Go`/`32gb`, `1To`/`1tb`) when building URLs and filtering off-topic listings.
  - Automatically applies Avito's native server-side price range filter (`?price=0-<200% of budget>`) when a max budget is set (leaving custom `price=` filters untouched), and paginates up to 5 pages automatically.
  - Detects Cloudflare challenges and stops cleanly with a `BLOCKED` banner (never attempts to bypass bot checks).
- **Chrome extension (`extension/`):** Automatically sends Avito.ma and Facebook Marketplace listing cards, full detail pages, and photos to your local server as you browse normally.
- **AI ranking, guardrails & freshness scoring:**
  - Switch live between **Local (Ollama)** (`qwen9b-cc:latest` default, batch size 4, capped at 24 candidates/run) and **Gemini API** (batch size 12, automatic throttling/retries/fallback) from the top status bar.
  - Evaluates **condition tags**, **category** (penalizing full PCs when searching for a component), **photo count**, and title/description mismatches (e.g., DDR5 in title vs. DDR4 in description).
  - **Freshness scoring** (deterministic on top of AI scores, never boosts scams/off-topic scores `≤ 15`):
    - `0–3 days`: `+5` | `4–14 days`: `+3` | `15–30 days`: `0`
    - `31–60 days`: `-5` | `61–120 days`: `-10` | `>120 days`: `-15` (plus stale-listing availability warning)
  - **Scam guardrail:** Upfront deposit requests (`acompte`, `عربون`, `تسبيق`, Western Union, Wafacash, Cash Plus, etc.) are capped at `≤ 10/100` with `suggested_offer_mad` cleared; bank transfer mentions are flagged.
  - Results are cached in SQLite (`dealfinder.db`) and tie-broken by newest `posted_at` first. Price changes are tracked and displayed as price drops.
- **Web UI:**
  - **Ranked / Skipped / All** tabs with clear skip reasons (`over budget >200%`, `off-topic`, `pending`) and a budget tip banner.
  - Clickable **photo thumbnails** (`+N` badge), thumbnail strip inside details, and a **photo lightbox gallery**.
  - Color-coded **condition** (`Neuf`), **fresh/stale date**, and **age adjustment** (`Age: +5` / `Age: -15`) badges, plus an **AI Buyer Advice** summary card.

## Local AI with Ollama (default)

DealFinder talks directly to Ollama's HTTP API — no Claude Code or other agent wrapper is needed at runtime.

1. Install **Ollama** on Windows and pull a model that fits your GPU VRAM (≤ 8 GB for an 8 GB RTX 4060):
   ```powershell
   ollama pull qwen3:8b
   # or use your existing model, e.g. qwen9b-cc:latest
   ```
2. Configure `.env` (copied from `.env.example`):
   ```env
   AI_PROVIDER=ollama
   OLLAMA_URL=http://127.0.0.1:11434
   OLLAMA_MODEL=qwen9b-cc:latest
   OLLAMA_NUM_CTX=8192
   ```
3. **If running DealFinder inside WSL:** enable WSL mirrored networking so WSL can reach Ollama on `127.0.0.1:11434`. Create `C:\Users\<you>\.wslconfig`:
   ```ini
   [wsl2]
   networkingMode=mirrored
   ```
   Then run `wsl --shutdown` once in PowerShell and reopen WSL.
4. Switch between **Local (Ollama)** and **Gemini API** anytime using the dropdown in the top status bar (persisted in SQLite).

## Load the Chrome Extension (Recommended)

Avito.ma can serve a Cloudflare "verify you are human" check to automated HTTP requests, and Facebook Marketplace has no public search API. DealFinder **does not bypass bot checks**.

1. Open `chrome://extensions` in Chrome.
2. Turn on **Developer mode** (top-right toggle).
3. Click **Load unpacked**.
4. Select the `extension/` folder inside this project.
   - On Windows with WSL, you can select `\\wsl.localhost\Ubuntu\home\<user>\DealFinder-AI\extension` (or copy the `extension/` folder to Windows first).
5. Pin **DealFinder Sender** to your toolbar to see server connection status, toggle auto-send, or click **Send this page now**.

## Usage Flow

1. **Create a hunt** in the left sidebar: describe what you want in plain words, fill in **Search keywords** (e.g., `ram 32gb ddr5` or `iphone 13 pro max`), set a max budget in MAD, optional city, and notes/priorities.
2. **Collect listings:**
   - Click **Fetch from Avito** (direct fetch with native `?price=0-<200% of budget>` filtering; stops cleanly with `BLOCKED` if Cloudflare appears). Note that Avito's `?price=` filter hides unpriced (`Demander le prix`) listings — leave Max budget blank temporarily if you want those too.
   - Browse Avito.ma or Facebook Marketplace normally with **DealFinder Sender** enabled (search pages add cards; opening a listing page enriches it with full description and photos).
   - Click **Paste listings** to add text blocks manually (separated by blank lines or `---`).
3. **Click "Rank with AI"** to extract specs, hidden details, red flags, seller questions, suggested offers, freshness adjustments, and a buying-advice summary.

## Limitations & Notes

- **Avito.ma Cloudflare:** Automated requests may hit Cloudflare managed challenges depending on network/environment. DealFinder detects this cleanly and points you to the extension.
- **Facebook Marketplace:** Meta does not provide a public API to search consumer Marketplace listings; use the extension while logged in normally.
- **Gemini free tier:** Free-tier models can be slow or return temporary `429`/`503` responses. DealFinder throttles calls and automatically retries/falls back across `GEMINI_MODEL` and `GEMINI_FALLBACK_MODELS`.
- **Legacy script:** The original gaming-laptop regex CLI is preserved at `legacy/dealfinder_v2.py` for reference.

## Project Structure

```text
DealFinder-AI/
├── dealfinder.py           # Entrypoint (loads .env, starts FastAPI/uvicorn)
├── app/
│   ├── config.py           # Environment configuration
│   ├── db.py               # Thread-safe SQLite store & migrations
│   ├── textparse.py        # MAD/DH price, ID, city, title, and keyword matching
│   ├── ai.py               # Ollama & Gemini clients, prompts, scam & freshness guardrails
│   ├── ranker.py           # Background fetch/rank/auto-refresh jobs
│   ├── server.py           # FastAPI routes (hunts, edit, fetch, rank, ingest, skip counts)
│   ├── sources/
│   │   ├── avito.py        # Avito __NEXT_DATA__ fetcher, ?price= filter, Cloudflare detection
│   │   └── ingest.py       # Extension & manual paste normalization
│   └── static/             # Vanilla HTML/CSS/JS frontend (tabs, thumbnails, lightbox)
├── extension/              # Chrome MV3 extension ("DealFinder Sender")
├── legacy/dealfinder_v2.py # Previous laptop-only regex CLI
├── .env.example
└── requirements.txt
```
