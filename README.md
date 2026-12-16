# DealFinder-AI

Python 3.11+ CLI that parses second-hand gaming laptop listings in Morocco, scores upgrade-adjusted value against a configurable MAD budget ceiling, tracks price drops in SQLite, and sends Discord webhook alerts.

## Architecture & Engineering Decisions

- **Deterministic Spec Extraction (`parse_specs` / `parse_capacities`):** Uses compiled regular expressions tuned for bilingual French/English/Arabic Moroccan classifieds to extract AMD Ryzen and Intel Core CPUs, NVIDIA GTX/RTX GPUs, DDR4/DDR5 generation (inferred from CPU generation when omitted), RAM/SSD capacities, soldered-RAM chassis models (Razer Blade 14, Zephyrus G14 generations), display specs (QHD/FHD, 16:10, 100% sRGB), dual M.2 slots, and fixed-price markers.
- **Upgrade-Adjusted Scoring (`evaluate`):** Factors in expected negotiation discounts (`--discount`), hardware upgrade costs to reach 32 GB RAM and 1 TB NVMe, hard filters (Intel HX Linux battery exclusion, fully soldered <32 GB RAM, effective price above 10,000 MAD ceiling), and a 0–100 weighted rubric across CPU efficiency, display, expandability, effective price, and GPU tier.
- **SQLite Price-Drop Deduplication:** Persists `(id, price, ts)` in `seen_listings.db` and re-triggers alerts only when a previously seen listing drops in price (unless `--no-dedupe` is passed). Unparsed listings are logged as JSON lines to `failed_parse.log` for parser iteration.
- **Flexible Ingestion & Rate-Safe Notifications:** Supports `.jsonl` or `---`-delimited text dumps (`--input`), continuous directory polling (`--watch`), and `robots.txt`-checked Avito.ma search pages (`--avito-url`, halting cleanly on HTTP 403/429 without bypass attempts). Discord alerts handle HTTP 429 `retry_after` headers and exponential backoff retries.

## Tech Stack

- **Language:** Python 3.11+
- **Dependencies:** `httpx` (HTTP client), Python standard library (`sqlite3`, `argparse`, `re`, `urllib.robotparser`)

## Quick Start

```bash
git clone https://github.com/zombieB0Y/DealFinder-AI.git
cd DealFinder-AI

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Usage

```bash
# Dry-run against a JSONL or text dump (prints qualifying JSON alerts without sending webhooks)
python dealfinder.py --input dump.jsonl --dry-run

# Send Discord alerts for listings scoring >= 60
export DISCORD_WEBHOOK="https://discord.com/api/webhooks/<id>/<token>"
python dealfinder.py --input dump.jsonl --min-score 60

# Watch a directory for new .jsonl or .txt dumps every 60 seconds
python dealfinder.py --watch ./inbox --interval 60

# Fetch from an Avito.ma search URL (respects robots.txt)
python dealfinder.py --avito-url "<search_url>" --pages 2 --delay 3 --dry-run
```

### Input Formats

- **JSONL (`.jsonl`):** One JSON object per line: `{"id":"1","title":"...","description":"...","price":9500,"city":"Marrakech","url":"https://..."}`
- **Text dump (`.txt`):** Blocks separated by `--- ... ---` containing `Title:`, `Price:`, and `Description:` fields.

## Project Structure

```text
DealFinder-AI/
├── dealfinder.py       # Parser, upgrade-cost evaluator, SQLite store, ingestors, and Discord notifier
├── requirements.txt
├── .gitignore
└── README.md
```
