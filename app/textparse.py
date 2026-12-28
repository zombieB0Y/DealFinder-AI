"""Price, ID, title, and city extraction from raw classifieds text."""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

CURRENCY = r"(?:mad|dhs?|dirhams?|درهم|د\.?\s?م\.?)"
NUMBER = r"\d{1,3}(?:[\s.,\u00a0\u202f]\d{3})+|\d+"

# Currency after number: "9 500 DH", "12.000 MAD", "8500 dhs"
PRICE_AFTER = re.compile(rf"(?<!\d)({NUMBER})\s*{CURRENCY}\b", re.IGNORECASE)
# Arabic currency tokens don't play nicely with \b on some edges
PRICE_AFTER_AR = re.compile(rf"(?<!\d)({NUMBER})\s*(?:درهم|د\.?\s?م\.?)", re.IGNORECASE)
# Currency before number: "MAD9,500", "DH 12 000", "Dhs 7800"
PRICE_BEFORE = re.compile(rf"\b{CURRENCY}\s*({NUMBER})(?!\d)", re.IGNORECASE)
PRICE_BEFORE_AR = re.compile(rf"(?:درهم|د\.?\s?م\.?)\s*({NUMBER})(?!\d)", re.IGNORECASE)
BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e]")

AVITO_ID_RE = re.compile(r"_?(\d{6,})\.htm", re.IGNORECASE)
LONG_NUM_RE = re.compile(r"(\d{6,})")
FB_ID_RE = re.compile(r"/marketplace/item/(\d+)", re.IGNORECASE)

TIME_NOISE_RE = re.compile(
    r"\b(il y a|ago|hier|yesterday|aujourd'?hui|today|maintenant|just now|min|mins|minute|minutes|heure|heures|hour|hours|jour|jours|day|days|semaine|semaines|mois)\b",
    re.IGNORECASE,
)

MOROCCAN_CITIES = (
    "casablanca", "rabat", "marrakech", "marrakesh", "fes", "fès", "tanger", "tangier",
    "agadir", "meknes", "meknès", "oujda", "kenitra", "kénitra", "tetouan", "tétouan",
    "safi", "mohammedia", "el jadida", "beni mellal", "béni mellal", "nador", "taza",
    "settat", "berrechid", "khemisset", "khémisset", "khouribga", "larache", "sale", "salé",
    "temara", "témara", "essaouira", "ouarzazate", "laayoune", "laâyoune", "dakhla",
    "errachidia", "guelmim", "inegzane", "inezzgane", "inezgane", "ait melloul", "aït melloul",
    "al hoceima", "taroudant", "sidi slimane", "sidi kacem", "taourirt", "berkane", "fquih ben salah",
    "الدار البيضاء", "الرباط", "مراكش", "فاس", "طنجة", "أكادير", "مكناس", "وجدة", "القنيطرة", "تطوان",
)

BADGE_NOISE = {
    "nouveau", "new", "urgent", "bonne affaire", "boutique", "pro", "livraison",
    "livraison gratuite", "gratuit", "free", "just listed", "pending", "sold", "vendu",
}


def _clean_int(raw: str) -> int | None:
    digits = re.sub(r"[\s.,\u00a0\u202f]", "", raw)
    if not digits.isdigit():
        return None
    val = int(digits)
    return val if val >= 10 else None


def parse_price(text: str) -> int | None:
    """Extract a MAD/DH price from free text. Returns None if no currency marker is found."""
    if not text:
        return None
    norm = BIDI_RE.sub("", text).replace("\u00a0", " ").replace("\u202f", " ")
    for pat in (PRICE_AFTER, PRICE_AFTER_AR, PRICE_BEFORE, PRICE_BEFORE_AR):
        m = pat.search(norm)
        if m:
            val = _clean_int(m.group(1))
            if val is not None:
                return val
    return None


def parse_condition(text: str) -> str:
    """Extract common English/French condition labels (e.g., Facebook Marketplace)."""
    if not text:
        return ""
    norm = BIDI_RE.sub("", text)
    if re.search(r"used\s*[-–]\s*like\s*new|d['’]occasion\s*[-–]\s*comme\s*neuf|comme\s*neuf", norm, re.I):
        return "Comme neuf"
    if re.search(r"used\s*[-–]\s*good|d['’]occasion\s*[-–]\s*bon\s*[eé]tat", norm, re.I):
        return "Bon état"
    if re.search(r"used\s*[-–]\s*fair|d['’]occasion\s*[-–]\s*assez\s*bon\s*[eé]tat", norm, re.I):
        return "État correct"
    if re.search(r"(?:condition|[eé]tat)\s*[:\n\r\t ]+\s*(?:new|neuf)\b", norm, re.I):
        return "Neuf"
    if re.search(r"(?:condition|[eé]tat)\s*[:\n\r\t ]+\s*(?:used|occasion)\b", norm, re.I):
        return "Occasion"
    return ""


_REL_EN_RE = re.compile(
    r"\blisted\s+(?:about\s+)?(\d+|a|an)\s+(minute|hour|day|week|month|year)s?\s+ago\b",
    re.I,
)
_REL_FR_RE = re.compile(
    r"(?:publi[eé]e?\s+)?\bil\s+y\s+a\s+(?:environ\s+)?(\d+|un|une)\s+(minute|heure|jour|semaine|mois|an)s?\b",
    re.I,
)
_REL_NOW_EN_RE = re.compile(r"\blisted\s+(just\s+now|today|yesterday)\b", re.I)
_REL_NOW_FR_RE = re.compile(r"\bpubli[eé]e?\s+(aujourd['’]hui|hier)\b", re.I)


def parse_relative_posted(text: str) -> tuple[str, str]:
    """Parse English/French relative listing age into (iso_utc, matched_label)."""
    if not text:
        return "", ""
    norm = BIDI_RE.sub("", text)
    now = datetime.now(timezone.utc)

    m = _REL_EN_RE.search(norm)
    if m:
        raw_n, unit = m.group(1).lower(), m.group(2).lower()
        n = 1 if raw_n in ("a", "an") else int(raw_n)
        secs = {
            "minute": n * 60,
            "hour": n * 3600,
            "day": n * 86400,
            "week": n * 7 * 86400,
            "month": n * 30 * 86400,
            "year": n * 365 * 86400,
        }[unit]
        dt = now - timedelta(seconds=secs)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), m.group(0).strip()

    m = _REL_FR_RE.search(norm)
    if m:
        raw_n, unit = m.group(1).lower(), m.group(2).lower()
        n = 1 if raw_n in ("un", "une") else int(raw_n)
        secs = {
            "minute": n * 60,
            "heure": n * 3600,
            "jour": n * 86400,
            "semaine": n * 7 * 86400,
            "mois": n * 30 * 86400,
            "an": n * 365 * 86400,
        }[unit]
        dt = now - timedelta(seconds=secs)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), m.group(0).strip()

    m = _REL_NOW_EN_RE.search(norm)
    if m:
        tok = m.group(1).lower()
        dt = now - timedelta(days=1 if tok == "yesterday" else 0)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), m.group(0).strip()

    m = _REL_NOW_FR_RE.search(norm)
    if m:
        tok = m.group(1).lower()
        dt = now - timedelta(days=1 if tok == "hier" else 0)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), m.group(0).strip()

    return "", ""


def _is_price_only_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    norm = BIDI_RE.sub("", s).replace("\u00a0", " ").replace("\u202f", " ").strip()
    if re.fullmatch(
        r"(?:free|gratuit|مجاني|0\s*(?:mad|dhs?|dirhams?|درهم|د\.?\s?م\.?)|(?:mad|dhs?|dirhams?|درهم|د\.?\s?م\.?)\s*0)",
        norm,
        re.I,
    ):
        return True
    p = parse_price(norm)
    if p is None:
        return False
    # Strip price tokens and punctuation; if almost nothing remains, it's a price-only line
    stripped = PRICE_AFTER.sub("", norm)
    stripped = PRICE_AFTER_AR.sub("", stripped)
    stripped = PRICE_BEFORE.sub("", stripped)
    stripped = PRICE_BEFORE_AR.sub("", stripped)
    stripped = re.sub(r"[\s\d.,/:-]+", "", stripped)
    return len(stripped) <= 3


def detect_source(url: str) -> str:
    host = urlparse(url).netloc.lower() if url else ""
    if "avito.ma" in host:
        return "avito"
    if "facebook.com" in host or "fb.com" in host:
        return "facebook"
    return "other"


def listing_id(url: str, text: str = "") -> str:
    """Compute a stable listing identifier from URL (or fallback hash)."""
    if url:
        m = FB_ID_RE.search(url)
        if m:
            return f"fb:{m.group(1)}"
        m = AVITO_ID_RE.search(url)
        if m:
            return f"avito:{m.group(1)}"
        path = urlparse(url).path
        if "avito.ma" in urlparse(url).netloc.lower():
            nums = LONG_NUM_RE.findall(path)
            if nums:
                return f"avito:{nums[-1]}"
    seed = (url or text or "").strip()
    return "h:" + hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:12]


def guess_city(lines: list[str]) -> str:
    """Best-effort Moroccan city extraction from card lines."""
    for raw in lines:
        line = raw.strip()
        if not line or len(line) > 48:
            continue
        low = line.lower()
        for city in MOROCCAN_CITIES:
            if low == city or low.startswith(city + ",") or low.startswith(city + " -") or low.endswith(", " + city):
                return line
    for raw in lines:
        line = raw.strip()
        if not line or len(line) > 45:
            continue
        if _is_price_only_line(line) or TIME_NOISE_RE.search(line):
            continue
        low = line.lower()
        if any(city in low for city in MOROCCAN_CITIES):
            # Avoid returning full listing titles that happen to mention a city
            if len(line.split()) <= 4:
                return line
    return ""


def _is_city_only_line(line: str) -> bool:
    low = line.strip().lower()
    if len(low) > 40:
        return False
    for city in MOROCCAN_CITIES:
        if low == city or low.startswith(city + ",") or low.endswith(", " + city):
            return True
    return False


def guess_title(lines: list[str]) -> str:
    """Return the first line that looks like a listing title."""
    for raw in lines:
        line = raw.strip()
        if len(line) < 4:
            continue
        low = line.lower()
        if low in BADGE_NOISE:
            continue
        if _is_price_only_line(line):
            continue
        if TIME_NOISE_RE.search(line) and len(line) <= 32:
            continue
        if _is_city_only_line(line):
            continue
        # Skip pure numeric/counter lines like "5" or "1/8"
        if re.fullmatch(r"[\d\s/.,+:-]+", line):
            continue
        return line[:220]
    for raw in lines:
        line = raw.strip()
        if len(line) >= 4:
            return line[:220]
    return "Untitled listing"


def parse_card_text(text: str, url: str = "") -> dict[str, object]:
    """Extract structured hints from a card/block of listing text."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return {
        "id": listing_id(url, text),
        "source": detect_source(url),
        "url": url,
        "title": guess_title(lines),
        "price": parse_price(text),
        "city": guess_city(lines),
        "raw_text": (text or "").strip(),
    }


STOPWORDS = frozenset({
    "de", "la", "le", "les", "du", "des", "for", "with", "and", "the",
    "pour", "avec", "en", "a", "un", "une", "et", "of", "in", "to",
})


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_for_match(text: str) -> str:
    s = strip_accents((text or "").lower())
    s = re.sub(r"(\d+)\s*go\b", r"\1gb", s)
    s = re.sub(r"(\d+)\s*to\b", r"\1tb", s)
    s = re.sub(r"(\d+)\s+(gb|tb|mhz)\b", r"\1\2", s)
    return s


def effective_keywords(hunt: dict) -> str:
    kw = str(hunt.get("keywords") or "").strip()
    if kw:
        return kw
    query = str(hunt.get("query") or "").strip()
    if len(query.split()) <= 6:
        return query
    return ""


def keyword_tokens(keywords: str) -> list[str]:
    norm = normalize_for_match(keywords)
    words = re.findall(r"[0-9a-z]+", norm)
    return [w for w in words if len(w) >= 2 and w not in STOPWORDS]


def title_keyword_hits(listing: dict, tokens: list[str]) -> int:
    if not tokens:
        return 0
    title_norm = normalize_for_match(str(listing.get("title") or ""))
    return sum(1 for tok in tokens if tok in title_norm)


def matches_keywords(listing: dict, tokens: list[str]) -> bool:
    if not tokens:
        return True
    need = max(1, math.ceil(len(tokens) / 2))
    if listing.get("price") is None and len(tokens) >= 2:
        return title_keyword_hits(listing, tokens) >= need
    hay = normalize_for_match(
        f"{listing.get('title') or ''} {str(listing.get('description') or '')[:600]} {str(listing.get('raw_text') or '')[:400]}"
    )
    hits = sum(1 for tok in tokens if tok in hay)
    return hits >= need


_DDR_RE = re.compile(r"\bddr([345])\b")
_PS_RE = re.compile(r"\bps([345])\b")
_IPHONE_RE = re.compile(r"\biphone\s*(\d{1,2})\b")


def has_conflicting_spec(request_text: str, listing_text: str) -> str | None:
    """Detect mutually exclusive hardware/model generations between buyer request and listing."""
    req_norm = normalize_for_match(request_text)
    got_norm = normalize_for_match(listing_text)

    req_ddr = set(_DDR_RE.findall(req_norm))
    got_ddr = set(_DDR_RE.findall(got_norm))
    if req_ddr and got_ddr and req_ddr.isdisjoint(got_ddr):
        got_s = "/".join(f"DDR{x}" for x in sorted(got_ddr))
        req_s = "/".join(f"DDR{x}" for x in sorted(req_ddr))
        return f"Incompatible type: listing is {got_s}, requested {req_s}"

    req_ps = set(_PS_RE.findall(req_norm))
    got_ps = set(_PS_RE.findall(got_norm))
    if req_ps and got_ps and req_ps.isdisjoint(got_ps):
        got_s = "/".join(f"PS{x}" for x in sorted(got_ps))
        req_s = "/".join(f"PS{x}" for x in sorted(req_ps))
        return f"Incompatible console: listing is {got_s}, requested {req_s}"

    req_ip = set(_IPHONE_RE.findall(req_norm))
    got_ip = set(_IPHONE_RE.findall(got_norm))
    if req_ip and got_ip and req_ip.isdisjoint(got_ip):
        got_s = "/".join(f"iPhone {x}" for x in sorted(got_ip))
        req_s = "/".join(f"iPhone {x}" for x in sorted(req_ip))
        return f"Incompatible model: listing is {got_s}, requested {req_s}"

    return None
