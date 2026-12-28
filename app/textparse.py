"""Price, ID, title, and city extraction from raw classifieds text."""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from urllib.parse import urlparse

CURRENCY = r"(?:mad|dhs?|dirhams?|درهم|د\.?\s?م\.?)"
NUMBER = r"\d{1,3}(?:[\s.,\u00a0\u202f]\d{3})+|\d+"

# Currency after number: "9 500 DH", "12.000 MAD", "8500 dhs"
PRICE_AFTER = re.compile(rf"(?<!\d)({NUMBER})\s*{CURRENCY}\b", re.IGNORECASE)
# Arabic currency tokens don't play nicely with \b on some edges
PRICE_AFTER_AR = re.compile(rf"(?<!\d)({NUMBER})\s*(?:درهم|د\.?\s?م\.?)", re.IGNORECASE)
# Currency before number: "MAD9,500", "DH 12 000", "Dhs 7800"
PRICE_BEFORE = re.compile(rf"\b{CURRENCY}\s*({NUMBER})(?!\d)", re.IGNORECASE)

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
    norm = text.replace("\u00a0", " ").replace("\u202f", " ")
    for pat in (PRICE_AFTER, PRICE_AFTER_AR, PRICE_BEFORE):
        m = pat.search(norm)
        if m:
            val = _clean_int(m.group(1))
            if val is not None:
                return val
    return None


def _is_price_only_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    p = parse_price(s)
    if p is None:
        return False
    # Strip price tokens and punctuation; if almost nothing remains, it's a price-only line
    stripped = PRICE_AFTER.sub("", s)
    stripped = PRICE_AFTER_AR.sub("", stripped)
    stripped = PRICE_BEFORE.sub("", stripped)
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
