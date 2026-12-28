#!/usr/bin/env python3
"""
dealfinder.py - second-hand gaming laptop deal finder (Morocco). Python 3.11+, deps: httpx.

Usage:
  export DISCORD_WEBHOOK="https://discord.com/api/webhooks/..."
  python dealfinder.py --input dump.jsonl --dry-run            # JSONL or "--- SAMPLE" text dump
  python dealfinder.py --watch ./inbox --interval 60           # poll a folder for new dumps
  python dealfinder.py --avito-url "<search URL copied from your browser>" --pages 2 --dry-run
Useful flags: --min-score 60  --discount 0.10  --no-dedupe  --fetch-details  --delay 3
JSONL line: {"id":"1","title":"...","description":"...","price":9500,"city":"Marrakech","url":"https://..."}
Text dump block: "--- anything ---" then "Title: ...", "Price: 11000 MAD", "Description:" + lines.
"""
from __future__ import annotations

import argparse
import hashlib
import html as htmllib
import json
import logging
import os
import random
import re
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import httpx

# ---------------- config ----------------
BUDGET_CEILING = 10_000      # hard max on effective price (expected deal price + upgrades)
SCAN_LIMIT = 11_500          # ignore listings priced above this
EXPECTED_DISCOUNT = 0.10     # conservative cash discount used for gating
OPENING_DISCOUNT = 0.15      # opening offer shown in the alert
RAM_KIT_COST = {"DDR4": 300, "DDR5": 450}   # one 16GB SODIMM
SSD_UPGRADE = 550            # 1TB NVMe
LOQ_PENALTY = 40
DB_PATH, FAILED_LOG = "seen_listings.db", "failed_parse.log"
UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
log = logging.getLogger("dealfinder")


# ---------------- storage ----------------
def db_open(path: str = DB_PATH) -> sqlite3.Connection:
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY, price INT, ts REAL)")
    return c


def is_new(c: sqlite3.Connection, id_: str, price: int) -> bool:
    row = c.execute("SELECT price FROM seen WHERE id=?", (id_,)).fetchone()
    return row is None or price < row[0]  # re-alert on price drops


def mark(c: sqlite3.Connection, id_: str, price: int) -> None:
    c.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?)", (id_, price, time.time()))
    c.commit()


def log_failed(item: dict, missing: list[str]) -> None:
    rec = {"ts": time.strftime("%F %T"), "id": item["id"], "missing": missing,
           "title": item["title"], "description": item.get("description", "")}
    with open(FAILED_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---------------- parser (regex only; tuned on 5 real listings) ----------------
CPU_AMD = re.compile(r"ryzen\s*([3579])\s*(\d{4})(?:\s?(hx|hs|h|u))?(?![a-z0-9])")
CPU_INTEL = re.compile(r"\bi([3579])[\s-]?(\d{4,5})(hx|hk|h|p|u)?(?![a-z0-9])")
GPU = re.compile(r"\b(rtx|gtx)\s*(\d{4})(\s*ti)?\b")
DDR = re.compile(r"(?<!g)(?:lp)?ddr\s*([45])")
CAP = re.compile(r"(\d+(?:[.,]\d+)?)\s*(tb|to|t|gb|go)\b(?:\s*go\b)?")
SLOTS = re.compile(r"\b(\d)\s*x\s*(\d{1,2})\s*(?:gb|go)\b")
QHD = re.compile(r"2560\s*x\s*1[46]00|\bqhd\b|\b2k\b|1440p|1600p|wqxga")
FHD = re.compile(r"1920\s*x\s*1080|\bfhd\b|1080\s*p|full\s*hd")
R1610 = re.compile(r"16\s*:\s*10|2560\s*x\s*1600")
DUAL_M2 = re.compile(r"\b2\s*x?\s*m\.?2|dual\s*m\.?2|2\s*slots?\s*(?:m\.?2|ssd)|deux\s*slots")
SOLDERED = re.compile(r"sold[eé]|soldered|on-?board")
FIXED = re.compile(r"\bfixe?\b|prix\s*ferme|non\s*n[eé]gociable|dernier\s*prix|ثابت|نهائي")


def parse_capacities(t: str) -> tuple[int | None, int | None, tuple[int, int] | None]:
    """Return (ram_gb, storage_gb, populated_slots) from free text."""
    ram_c: list[tuple[int, bool]] = []
    sto_c: list[int] = []
    slots, spans = None, []
    m = SLOTS.search(t)
    if m:
        slots = (int(m.group(1)), int(m.group(2)))
        spans.append(m.span())
    for m in CAP.finditer(t):
        if any(a <= m.start() < b for a, b in spans):
            continue
        n, unit = float(m.group(1).replace(",", ".")), m.group(2)
        if unit in ("tb", "to", "t"):
            if unit == "t" and n not in (1, 2, 4):
                continue
            n *= 1000
        n = int(n)
        before, after = t[max(0, m.start() - 25):m.start()], t[m.end():m.end() + 25]
        if re.match(r"\s*(gddr|vram)", after):
            continue                                              # GPU memory
        if re.search(r"(jusqu\S*|up\s*to|max\S*|extensible|upgradable)\s*$", before):
            continue                                              # "extensible jusqu'à 32 Go"
        if re.match(r"\s*(ram|ddr|lpddr|m[eé]moire)", after) or re.search(r"(ram|m[eé]moire)\W*$", before):
            ram_c.append((n, True))
        elif re.search(r"(rtx|gtx)\s*\d{3,4}\s*(ti)?\s*$", before) and n <= 12:
            continue                                              # "RTX 3070 8 GB" = VRAM
        elif re.match(r"\s*(ssd|nvme|m\.?2)", after) or n >= 128:
            if "hdd" not in before[-12:] + after[:12]:
                sto_c.append(n)
        elif n in (4, 8, 12, 16, 24, 32, 48, 64):
            ram_c.append((n, False))                              # bare "16 gb", weaker evidence
    ram = next((n for n, ex in ram_c if ex), None) or next((n for n, _ in ram_c), None)
    return ram, (sto_c[0] if sto_c else None), slots


def ram_layout(t: str, s: dict) -> tuple[str | None, list[str]]:
    """Hardcoded soldered-RAM knowledge. Returns (None | 'partial' | 'full', flags)."""
    if re.search(r"razer\s*blade\s*14", t):
        return "full", ["Razer Blade 14: RAM 100% soldered"]
    if re.search(r"zephyrus\s*g14|rog\s*g14|\bga40[123]", t):
        y = None
        if (m := re.search(r"\b(20[12]\d)\b", t)):
            y = int(m.group(1))
        for code, year in (("ga403", 2024), ("ga402x", 2023), ("ga402", 2022), ("ga401", 2021)):
            if y is None and code in t:
                y = year
        if y is None and s["vendor"] == "amd" and s["cpu_num"]:
            y = {4: 2020, 5: 2021, 6: 2022, 7: 2023, 8: 2024}.get(s["cpu_num"] // 1000)
        if y and y >= 2024:
            return "full", ["Zephyrus G14 2024: RAM 100% soldered"]
        if y in (2020, 2021, 2022):
            return "partial", ["Zephyrus G14 2020-22: 8/16GB soldered + 1 open SODIMM slot"]
        return "partial", ["Zephyrus G14 (2023/year unknown): layout not in your list, verify"]
    if SOLDERED.search(t):
        return "full", ["Listing says RAM is soldered"]
    return None, []


def parse_specs(text: str) -> dict:
    t = re.sub(r"[ \t]+", " ", text.lower())
    s: dict = {"cpu": "", "vendor": "", "suffix": "", "cpu_num": None, "gpu": "", "gpu_num": None,
               "flags": [], "penalty": 0}
    m = CPU_AMD.search(t)
    if m:
        suf = (m[3] or "").upper()
        s.update(vendor="amd", suffix=suf, cpu_num=int(m[2]), cpu=f"Ryzen {m[1]} {m[2]}{suf}")
    elif (m := CPU_INTEL.search(t)):
        suf = (m[3] or "").upper()
        s.update(vendor="intel", suffix=suf, cpu_num=int(m[2]), cpu=f"Core i{m[1]}-{m[2]}{suf}")
    if (g := GPU.search(t)):
        s.update(gpu=f"{g[1].upper()} {g[2]}{' Ti' if g[3] else ''}", gpu_num=int(g[2]))
    if (d := DDR.search(t)):
        s["ddr"] = f"DDR{d[1]}"
    else:  # infer from CPU generation when the listing doesn't say
        n, v = s["cpu_num"] or 0, s["vendor"]
        old = (v == "amd" and n // 1000 <= 5) or (v == "intel" and 0 < n // 1000 <= 11)
        s["ddr"] = "DDR4" if old else "DDR5"
    s["ram_gb"], s["storage_gb"], s["slots"] = parse_capacities(t)
    s["ram_layout"], flags = ram_layout(t, s)
    s["flags"] += flags
    if re.search(r"\bloq\b", t) and s["cpu_num"] == 7435:
        s["flags"].append("Lenovo LOQ + Ryzen 7 7435HS: NO iGPU / severe battery penalty")
        s["penalty"] = LOQ_PENALTY
    if re.search(r"\[\s*ton prix\s*\]", t):
        s["flags"].append("Description has an unfilled '[Ton Prix]' placeholder; using the price field")
    s.update(qhd=bool(QHD.search(t)), fhd=bool(FHD.search(t)), r1610=bool(R1610.search(t)),
             srgb100=bool(re.search(r"100\s*%\s*srgb", t)), dual_m2=bool(DUAL_M2.search(t)),
             fixed_price=bool(FIXED.search(t)))
    return s


# ---------------- evaluator ----------------
def evaluate(s: dict, price: int, discount: float = EXPECTED_DISCOUNT) -> dict:
    no = lambda why: {"passed": False, "reason": why}  # noqa: E731
    if price > SCAN_LIMIT:
        return no(f"listed {price:,} > scan limit {SCAN_LIMIT:,}")
    if s["vendor"] == "intel" and s["suffix"] == "HX":
        return no("Intel HX (poor battery on Linux)")
    ram, sto = s["ram_gb"] or 16, s["storage_gb"] or 512
    extras, upgrades = 0, []
    if ram < 32:
        if s["ram_layout"] == "full":
            return no(f"RAM soldered at {ram}GB, cannot reach 32GB")
        populated = s["slots"][0] if s["slots"] else 1
        kits = 2 if (ram <= 8 or populated >= 2) else 1   # 2x8 must be replaced, 8GB needs a big stick
        cost = kits * RAM_KIT_COST[s["ddr"]]
        extras += cost
        upgrades.append(f"RAM to 32GB: {kits}x16GB {s['ddr']} (~{cost} MAD)")
    if sto < 1000:
        extras += SSD_UPGRADE
        upgrades.append(f"1TB NVMe (~{SSD_UPGRADE} MAD)")
    expected = price if s["fixed_price"] else round(price * (1 - discount), -1)
    opening = price if s["fixed_price"] else round(price * (1 - OPENING_DISCOUNT), -1)
    effective = int(expected + extras)
    if effective > BUDGET_CEILING:
        return no(f"effective {effective:,} MAD > ceiling {BUDGET_CEILING:,}")
    sc = 0
    if s["vendor"] == "amd":
        sc += 30 if s["suffix"] in ("H", "HS") else 18     # Linux battery: Ryzen H/HS best
    elif s["vendor"] == "intel":
        sc += 18
    screen = 15 if s["qhd"] else 8 if s["fhd"] else 0
    screen += 5 * s["r1610"] + 5 * s["srgb100"]
    sc += min(screen, 25)
    sc += 10 if s["dual_m2"] else 5                         # unknown 2nd M.2 slot: half credit
    sc += 20 if effective <= 9000 else 16 if effective <= 9500 else 10
    g = s["gpu_num"] or 0
    sc += 15 if (g >= 4060 or g in (3070, 3080)) else 10 if g in (3060, 4050) else 5 if g else 0
    sc = max(0, min(100, sc - s["penalty"]))
    return {"passed": True, "score": sc, "opening": int(opening), "expected": int(expected),
            "effective": effective, "upgrades": upgrades, "fixed": s["fixed_price"]}


# ---------------- notifier ----------------
def notify(webhook: str, item: dict, s: dict, ev: dict) -> None:
    emoji = "🟢" if ev["score"] >= 80 else "🟡"
    notes = list(s["flags"])
    if not s["slots"] and not s["dual_m2"]:
        notes.append("Verify a 2nd M.2 slot exists (needed for dual-boot)")
    if s["ram_gb"] is None or s["storage_gb"] is None:
        notes.append("RAM/SSD not found in listing, assumed 16GB/512GB")
    payload = {"username": "Laptop Radar", "embeds": [{
        "title": f"{emoji} [{ev['score']}/100] {item['title'][:200]}",
        "url": item.get("url") or None,
        "color": 3066993 if ev["score"] >= 80 else 16766720,
        "fields": [
            {"name": "💰 Price", "inline": True, "value":
             f"Listed: {item['price']:,} MAD\nOpening offer: {ev['opening']:,}\n"
             f"Expected: {ev['expected']:,}{' (fixed)' if ev['fixed'] else ''}\nEffective: {ev['effective']:,}"},
            {"name": "⚙️ Specs", "inline": True, "value":
             f"CPU: {s['cpu']}\nGPU: {s['gpu'] or '?'}\nRAM: {s['ram_gb'] or '?'}GB {s['ddr']}\n"
             f"SSD: {s['storage_gb'] or '?'}GB"},
            {"name": "🔧 Upgrades", "inline": False, "value": "\n".join(ev["upgrades"]) or "none"},
            {"name": "⚠️ Notes", "inline": False, "value": "\n".join(notes)[:1000] or "none"},
        ],
        "footer": {"text": item.get("city") or ""},
    }]}
    for attempt in range(4):
        try:
            r = httpx.post(webhook, json=payload, timeout=15, headers={"User-Agent": UA})
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 2)))
                continue
            r.raise_for_status()
            return
        except httpx.HTTPError as e:
            wait = 2 ** attempt + random.random()
            log.warning("webhook failed (%s), retry in %.1fs", e, wait)
            time.sleep(wait)
    log.error("webhook gave up for %s", item["id"])


# ---------------- ingest: files ----------------
def _to_int(v) -> int | None:
    digits = re.sub(r"\D", "", str(v).split(".")[0]) if v is not None else ""
    return int(digits) if digits else None


def _fill_id(item: dict) -> dict:
    if not item.get("id"):
        item["id"] = hashlib.sha1(f"{item['title']}|{item['price']}".encode()).hexdigest()[:12]
    item["id"] = str(item["id"])
    return item


def load_items(path: Path) -> list[dict]:
    raw = path.read_text(encoding="utf-8")
    items: list[dict] = []
    if path.suffix.lower() == ".jsonl":
        for n, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                d = json.loads(line)
                d["price"] = _to_int(d["price"])
                items.append(_fill_id(d | {"title": d["title"]}))
            except (ValueError, KeyError, TypeError) as e:
                log.warning("%s:%d skipped (%s)", path.name, n, e)
        return items
    for block in re.split(r"(?m)^---.*$", raw):       # text dump
        t = re.search(r"(?im)^title:\s*(.+)$", block)
        p = re.search(r"(?im)^price:\s*([ \t\d.,]+)", block)
        d = re.search(r"(?ims)^description:\s*(.*)$", block)
        if t and p and _to_int(p.group(1)):
            items.append(_fill_id({"title": t.group(1).strip(), "price": _to_int(p.group(1)),
                                   "description": d.group(1).strip() if d else "", "city": "", "url": ""}))
    return items


# ---------------- ingest: Avito.ma (best effort, selectors UNVERIFIED) ----------------
class Blocked(RuntimeError):
    pass


def http_get(client: httpx.Client, url: str, retries: int = 3) -> str:
    for i in range(retries):
        try:
            r = client.get(url)
        except httpx.HTTPError as e:
            log.warning("GET failed (%s), retry", e)
            time.sleep(2 ** i + random.random())
            continue
        if r.status_code in (403, 429):
            raise Blocked(f"HTTP {r.status_code} for {url}. Stopping; not attempting to bypass.")
        if r.status_code >= 500:
            time.sleep(2 ** i + random.random())
            continue
        r.raise_for_status()
        return r.text
    raise RuntimeError(f"giving up on {url}")


def robots_ok(client: httpx.Client, url: str) -> bool:
    p = urlparse(url)
    rp = RobotFileParser()
    try:
        r = client.get(f"{p.scheme}://{p.netloc}/robots.txt")
    except httpx.HTTPError:
        return False                                   # cannot confirm -> do not crawl
    if r.status_code in (401, 403):
        return False
    rp.parse(r.text.splitlines() if r.status_code == 200 else [])
    return rp.can_fetch(UA, url)


def _blobs(page: str):
    pats = [r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',      # TODO: verify present
            r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>']                # TODO: verify present
    for pat in pats:
        for m in re.finditer(pat, page, re.S | re.I):
            try:
                yield json.loads(m.group(1))
            except ValueError:
                continue


def _walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def avito_items(page: str) -> list[dict]:
    """Heuristic: any JSON object with title/name + price + id/url is treated as a listing. TODO: verify."""
    out: dict[str, dict] = {}
    for blob in _blobs(page):
        for d in _walk(blob):
            title = d.get("title") or d.get("name")
            price = d.get("price")
            if isinstance(price, dict):
                price = price.get("value") or price.get("amount")
            if price is None and isinstance(d.get("offers"), dict):
                price = d["offers"].get("price")
            url = d.get("url") or d.get("href") or ""
            id_ = d.get("id") or d.get("listId") or d.get("list_id") or url
            if isinstance(title, str) and _to_int(price) and id_:
                loc = d.get("location")
                city = loc.get("city", "") if isinstance(loc, dict) else loc if isinstance(loc, str) else ""
                out[str(id_)] = {"id": str(id_), "title": title, "price": _to_int(price), "url": url,
                                 "description": str(d.get("description") or ""), "city": city}
    return list(out.values())


def fetch_description(client: httpx.Client, url: str) -> str:
    page = http_get(client, url)
    for blob in _blobs(page):
        for d in _walk(blob):
            if isinstance(d.get("description"), str) and len(d["description"]) > 40:
                return d["description"]
    m = re.search(r'<meta[^>]+(?:property="og:description"|name="description")[^>]+content="([^"]*)"', page, re.I)
    return htmllib.unescape(m.group(1)) if m else ""                              # TODO: verify


def with_page(url: str, key: str, page: int) -> str:
    u = urlparse(url)
    q = dict(parse_qsl(u.query))
    q[key] = str(page)
    return urlunparse(u._replace(query=urlencode(q)))


def avito_run(a: argparse.Namespace, known) -> list[dict]:
    items: list[dict] = []
    with httpx.Client(headers={"User-Agent": UA, "Accept-Language": "fr-MA,fr;q=0.9,ar;q=0.8"},
                      timeout=20, follow_redirects=True) as c:
        if not robots_ok(c, a.avito_url):
            raise Blocked("robots.txt disallows (or could not confirm) this URL. Check Avito's terms too.")
        for page in range(1, a.pages + 1):
            u = a.avito_url if page == 1 else with_page(a.avito_url, a.page_param, page)
            found = avito_items(http_get(c, u))
            log.info("page %d: %d listings extracted", page, len(found))
            items += found
            time.sleep(a.delay + random.random() * 2)
        if not items:
            log.error("No listings extracted. Save the results page as HTML and send it so I can fix extraction.")
        if a.fetch_details:
            for it in items:
                if it["url"] and not it["description"] and not known(it):
                    it["description"] = fetch_description(c, it["url"])
                    time.sleep(a.delay + random.random() * 2)
    return items


# ---------------- pipeline ----------------
def process(items: list[dict], db: sqlite3.Connection, a: argparse.Namespace, webhook: str) -> None:
    stats = {"seen": 0, "alerts": 0, "failed": 0}
    for item in items:
        price = item["price"]
        if not a.no_dedupe and not is_new(db, item["id"], price):
            continue
        stats["seen"] += 1
        s = parse_specs(f"{item['title']}\n{item.get('description', '')}")
        missing = [k for k in ("cpu", "gpu", "ram_gb", "storage_gb") if not s[k]]
        if missing:
            log_failed(item, missing)
        if not s["cpu"] or not s["gpu"]:
            stats["failed"] += 1
            log.info("SKIP (unparsed: %s) %s", ",".join(missing), item["title"][:60])
        else:
            ev = evaluate(s, price, a.discount)
            if not ev["passed"]:
                log.info("REJECT (%s) %s", ev["reason"], item["title"][:60])
            elif ev["score"] < a.min_score:
                log.info("LOW %d/100 %s (effective %s)", ev["score"], item["title"][:60], f"{ev['effective']:,}")
            else:
                stats["alerts"] += 1
                log.info("ALERT %d/100 %s", ev["score"], item["title"][:60])
                if a.dry_run:
                    print(json.dumps({"title": item["title"], "listed": price, **ev, "specs": {
                        k: s[k] for k in ("cpu", "gpu", "ram_gb", "ddr", "storage_gb", "flags")}},
                        ensure_ascii=False, indent=2))
                else:
                    notify(webhook, item, s, ev)
        if not a.dry_run:
            mark(db, item["id"], price)
    log.info("done: %(seen)d evaluated, %(alerts)d alerts, %(failed)d unparsed (see %(f)s)", {**stats, "f": FAILED_LOG})


def main() -> None:
    ap = argparse.ArgumentParser(description="Second-hand laptop deal finder")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--input", help=".jsonl or text dump")
    src.add_argument("--watch", help="folder to poll for .jsonl/.txt dumps")
    src.add_argument("--avito-url", help="Avito.ma search URL copied from your browser")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--page-param", default="o", help="TODO: verify Avito's pagination parameter")
    ap.add_argument("--fetch-details", action="store_true")
    ap.add_argument("--delay", type=float, default=3.0)
    ap.add_argument("--min-score", type=int, default=60)
    ap.add_argument("--discount", type=float, default=EXPECTED_DISCOUNT)
    ap.add_argument("--dry-run", action="store_true", help="print alerts, don't send or mark as seen")
    ap.add_argument("--no-dedupe", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    webhook = os.environ.get("DISCORD_WEBHOOK", "")
    if not webhook and not a.dry_run:
        sys.exit("Set DISCORD_WEBHOOK or use --dry-run")
    db = db_open()
    try:
        if a.input:
            process(load_items(Path(a.input)), db, a, webhook)
        elif a.avito_url:
            process(avito_run(a, lambda it: not is_new(db, it["id"], it["price"])), db, a, webhook)
        else:
            done: dict[Path, float] = {}
            while True:
                for f in sorted(Path(a.watch).glob("*")):
                    if f.suffix.lower() in (".jsonl", ".txt") and done.get(f) != f.stat().st_mtime:
                        log.info("ingesting %s", f.name)
                        process(load_items(f), db, a, webhook)
                        done[f] = f.stat().st_mtime
                time.sleep(a.interval)
    except Blocked as e:
        sys.exit(f"BLOCKED: {e}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()