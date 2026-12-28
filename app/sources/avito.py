"""Best-effort Avito.ma fetcher with clean Cloudflare challenge detection.

Never attempts to bypass Cloudflare, bot checks, or rate limits.
"""
from __future__ import annotations

import html as htmllib
import json
import logging
import math
import random
import re
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import httpx

from app.textparse import guess_city, guess_title, listing_id, parse_price, strip_accents

log = logging.getLogger("dealfinder.avito")

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
BLOCKED_MSG = (
    "Avito is showing a Cloudflare 'verify you are human' page to the script. "
    "DealFinder does not bypass this. Use the browser extension: browse Avito "
    "normally and listings are sent automatically."
)

CHALLENGE_MARKERS = (
    "just a moment",
    "cf_chl",
    "challenge-platform",
    "attention required! | cloudflare",
)

NEXT_DATA_RE = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S | re.I)
ANCHOR_RE = re.compile(
    r'<a\b[^>]*href="((?:https?://(?:www\.)?avito\.ma)?/[^"]*?_\d{6,}\.htm[^"]*)"[^>]*>(.*?)</a>',
    re.S | re.I,
)
TAG_RE = re.compile(r"<[^>]+>")
ADS_PER_PAGE = 35


class Blocked(RuntimeError):
    """Raised when Avito blocks automated requests or serves a challenge page."""


def default_search_url(keywords: str) -> str:
    s = strip_accents((keywords or "").lower())
    s = re.sub(r"(\d+)\s+(gb|go|tb|to|mhz|mt/s)\b", r"\1\2", s)
    slug = re.sub(r"[^0-9a-z]+", "_", s).strip("_")
    if not slug:
        return "https://www.avito.ma/fr/maroc/%C3%A0_vendre"
    return f"https://www.avito.ma/fr/maroc/{slug}--%C3%A0_vendre"


def is_challenge(resp: httpx.Response) -> bool:
    if resp.status_code in (403, 429, 503):
        return True
    sample = (resp.text or "")[:8000].lower()
    return any(m in sample for m in CHALLENGE_MARKERS)


def _to_int(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        n = int(v)
        return n if n >= 10 else None
    digits = re.sub(r"\D", "", str(v).split(".")[0])
    if not digits:
        return None
    n = int(digits)
    return n if n >= 10 else None


def _http_get(client: httpx.Client, url: str, retries: int = 3) -> str:
    for i in range(retries):
        try:
            r = client.get(url)
        except httpx.HTTPError as e:
            log.warning("GET failed for %s (%s), retry %d", url, e, i + 1)
            time.sleep(2 ** i + random.random())
            continue
        if is_challenge(r):
            raise Blocked(BLOCKED_MSG)
        if r.status_code >= 500:
            time.sleep(2 ** i + random.random())
            continue
        r.raise_for_status()
        return r.text
    raise RuntimeError(f"Giving up on {url}")


def robots_ok(client: httpx.Client, url: str) -> bool:
    p = urlparse(url)
    rp = RobotFileParser()
    try:
        r = client.get(f"{p.scheme}://{p.netloc}/robots.txt")
    except httpx.HTTPError:
        return False
    if r.status_code in (401, 403):
        return False
    rp.parse(r.text.splitlines() if r.status_code == 200 else [])
    return rp.can_fetch(UA, url)


def _blobs(page: str):
    pats = (
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    )
    for pat in pats:
        for m in re.finditer(pat, page, re.S | re.I):
            try:
                yield json.loads(m.group(1))
            except ValueError:
                continue


def _walk(o: Any):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _extract_next_data_ads(page: str, base_url: str) -> tuple[list[dict[str, Any]], int | None]:
    m = NEXT_DATA_RE.search(page)
    if not m:
        return [], None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return [], None

    comp_props = (data.get("props") or {}).get("pageProps", {}).get("componentProps", {})
    ads_obj = comp_props.get("ads")
    if not isinstance(ads_obj, dict):
        return [], None

    list_time_by_id: dict[str, str] = {}
    fs_details = (
        ((comp_props.get("facetedSearchResponse") or {}).get("ads") or {}).get("details") or []
    )
    if isinstance(fs_details, list):
        for fd in fs_details:
            if not isinstance(fd, dict):
                continue
            lt = str(fd.get("listTime") or "").strip()
            if not lt:
                continue
            if fd.get("listId") is not None:
                list_time_by_id[str(fd["listId"])] = lt
            if fd.get("adId") is not None:
                list_time_by_id.setdefault(str(fd["adId"]), lt)

    total_ads = _to_int(ads_obj.get("totalListingAds"))
    raw_ads = ads_obj.get("ads") or []
    if not isinstance(raw_ads, list):
        return [], total_ads

    out: dict[str, dict[str, Any]] = {}
    for ad in raw_ads:
        if not isinstance(ad, dict):
            continue
        title = str(ad.get("subject") or ad.get("title") or "").strip()
        if len(title) < 2:
            continue

        url = str(ad.get("href") or ad.get("url") or "").strip()
        if url.startswith("/"):
            url = urljoin(base_url, url)
        url = url.split("#")[0]

        list_id = ad.get("listId") or ad.get("id")
        lid = f"avito:{list_id}" if list_id else listing_id(url, title)
        if lid in out:
            continue

        desc = str(ad.get("description") or "").strip()

        raw_price = ad.get("price")
        if isinstance(raw_price, dict):
            price_val = (
                raw_price.get("value")
                or raw_price.get("amount")
                or raw_price.get("withoutCurrency")
            )
        else:
            price_val = raw_price
        parsed_price = _to_int(price_val)
        if parsed_price is None:
            parsed_price = parse_price(title)
        if parsed_price is None:
            parsed_price = parse_price(desc)

        loc = ad.get("location")
        if isinstance(loc, str):
            city = loc.strip()
        elif isinstance(loc, dict):
            city_obj = loc.get("city")
            if isinstance(city_obj, dict):
                city = str(city_obj.get("name") or "").strip()
            else:
                city = str(city_obj or loc.get("name") or "").strip()
        else:
            city = str(ad.get("cityName") or ad.get("city") or "").strip()

        cat_obj = ad.get("category")
        category = str(cat_obj.get("name") or "").strip() if isinstance(cat_obj, dict) else ""

        condition = ""
        params = ad.get("params")
        if isinstance(params, dict):
            for p in params.get("secondary") or []:
                if isinstance(p, dict) and p.get("key") == "misc_condition":
                    condition = str(p.get("value") or p.get("fullValue") or "").strip()
                    break

        posted_at = (
            list_time_by_id.get(str(list_id), "")
            or list_time_by_id.get(str(ad.get("id") or ""), "")
            or str(ad.get("listTime") or "").strip()
        )
        posted_label = str(ad.get("date") or "").strip()

        images: list[str] = []
        raw_imgs = ad.get("images")
        if isinstance(raw_imgs, list):
            for im in raw_imgs:
                if isinstance(im, str):
                    u = im.strip()
                elif isinstance(im, dict):
                    paths = im.get("paths") or {}
                    u = str(paths.get("standard") or paths.get("largeThumbnail") or paths.get("smallThumbnail") or "").strip()
                else:
                    u = ""
                if u.startswith(("http://", "https://")) and u not in images:
                    images.append(u)
                if len(images) >= 6:
                    break
        if not images:
            for fallback_key in ("defaultImage", "smallThumbnail"):
                u = str(ad.get(fallback_key) or "").strip()
                if u.startswith(("http://", "https://")) and u not in images:
                    images.append(u)

        meta_parts = []
        if category:
            meta_parts.append(f"[Category: {category}]")
        if condition:
            meta_parts.append(f"[Condition: {condition}]")
        meta_parts.append(title)
        meta_parts.append(f"{parsed_price} MAD" if parsed_price is not None else "Price not specified")
        if city:
            meta_parts.append(city)
        raw_text = " | ".join(meta_parts)

        out[lid] = {
            "id": lid,
            "source": "avito",
            "url": url,
            "title": title[:220],
            "price": parsed_price,
            "city": city,
            "description": desc,
            "raw_text": raw_text,
            "posted_at": posted_at,
            "posted_label": posted_label,
            "condition": condition,
            "category": category,
            "images": images,
        }

    return list(out.values()), total_ads


def _extract_from_blobs(page: str, base_url: str) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for blob in _blobs(page):
        for d in _walk(blob):
            title = d.get("title") or d.get("subject") or d.get("name")
            price = d.get("price")
            if isinstance(price, dict):
                price = price.get("value") or price.get("amount") or price.get("withoutCurrency")
            if price is None and isinstance(d.get("offers"), dict):
                price = d["offers"].get("price")
            url = d.get("url") or d.get("href") or ""
            if isinstance(url, str) and url.startswith("/"):
                url = urljoin(base_url, url)
            raw_id = d.get("listId") or d.get("id") or d.get("list_id")
            if not (isinstance(title, str) and len(title.strip()) >= 3 and (raw_id or url)):
                continue
            if not url and not raw_id:
                continue
            parsed_price = _to_int(price)
            if parsed_price is None:
                parsed_price = parse_price(title)
            loc = d.get("location")
            if isinstance(loc, dict):
                city_obj = loc.get("city")
                if isinstance(city_obj, dict):
                    city = str(city_obj.get("name") or "")
                else:
                    city = str(city_obj or loc.get("name") or "")
            elif isinstance(loc, str):
                city = loc
            else:
                city = str(d.get("cityName") or d.get("city") or "")
            lid = f"avito:{raw_id}" if raw_id else listing_id(url, title)
            out[lid] = {
                "id": lid,
                "source": "avito",
                "url": str(url).split("#")[0],
                "title": title.strip()[:220],
                "price": parsed_price,
                "city": city.strip(),
                "description": str(d.get("description") or "").strip(),
                "raw_text": f"{title}\n{f'{parsed_price} MAD' if parsed_price is not None else 'Price not specified'}\n{city}".strip(),
            }
    return list(out.values())


def _extract_from_anchors(page: str, base_url: str) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for m in ANCHOR_RE.finditer(page):
        href = urljoin(base_url, htmllib.unescape(m.group(1)))
        inner = htmllib.unescape(TAG_RE.sub("\n", m.group(2)))
        lines = [ln.strip() for ln in inner.splitlines() if ln.strip()]
        if not lines:
            continue
        lid = listing_id(href, inner)
        if lid in out:
            continue
        out[lid] = {
            "id": lid,
            "source": "avito",
            "url": href.split("?")[0],
            "title": guess_title(lines),
            "price": parse_price(inner),
            "city": guess_city(lines),
            "description": "",
            "raw_text": "\n".join(lines)[:1500],
        }
    return list(out.values())


def parse_avito_page_with_meta(
    page: str,
    base_url: str = "https://www.avito.ma",
) -> tuple[list[dict[str, Any]], int | None]:
    items, total_ads = _extract_next_data_ads(page, base_url)
    if items:
        return items, total_ads
    blob_items = _extract_from_blobs(page, base_url)
    if blob_items:
        return blob_items, total_ads
    return _extract_from_anchors(page, base_url), total_ads


def parse_avito_page(page: str, base_url: str = "https://www.avito.ma") -> list[dict[str, Any]]:
    items, _ = parse_avito_page_with_meta(page, base_url)
    return items


def with_page(url: str, key: str, page: int) -> str:
    u = urlparse(url)
    q = dict(parse_qsl(u.query))
    q[key] = str(page)
    return urlunparse(u._replace(query=urlencode(q)))


def with_price_range(url: str, max_price: int, min_price: int = 0) -> str:
    """Append Avito's native ?price=<min>-<max> filter if not already set."""
    if not max_price or max_price <= 0:
        return url
    u = urlparse(url)
    q = dict(parse_qsl(u.query))
    if "price" in q:
        return url
    q["price"] = f"{max(0, int(min_price))}-{int(max_price)}"
    return urlunparse(u._replace(query=urlencode(q)))


def fetch_description(client: httpx.Client, url: str) -> str:
    page = _http_get(client, url)
    for blob in _blobs(page):
        for d in _walk(blob):
            if isinstance(d.get("description"), str) and len(d["description"].strip()) > 40:
                return d["description"].strip()
    m = re.search(
        r'<meta[^>]+(?:property="og:description"|name="description")[^>]+content="([^"]*)"',
        page,
        re.I,
    )
    return htmllib.unescape(m.group(1)).strip() if m else ""


def fetch(
    url: str,
    pages: int = 5,
    delay: float = 1.5,
    page_param: str = "o",
    max_price: int | None = None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, Any]]:
    """Fetch search result pages from Avito.ma. Raises Blocked on Cloudflare/403/429/503."""
    if max_price is not None and max_price > 0:
        filtered = with_price_range(url, max_price)
        if filtered != url:
            url = filtered
            if on_log:
                on_log(f"Applied Avito price filter: {url}")
    max_pages = max(1, pages)
    eff_pages = max_pages
    items_by_id: dict[str, dict[str, Any]] = {}
    headers = {
        "User-Agent": UA,
        "Accept-Language": "fr-MA,fr;q=0.9,ar;q=0.8,en;q=0.7",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    with httpx.Client(headers=headers, timeout=20.0, follow_redirects=True) as client:
        if not robots_ok(client, url):
            raise Blocked(
                "robots.txt disallows (or could not confirm) this URL. "
                "Use the browser extension instead."
            )
        p = 1
        while p <= eff_pages:
            page_url = url if p == 1 else with_page(url, page_param, p)
            html = _http_get(client, page_url)
            found, total_ads = parse_avito_page_with_meta(html, page_url)
            if p == 1 and total_ads is not None:
                eff_pages = min(max_pages, max(1, math.ceil(total_ads / ADS_PER_PAGE)))
                msg = f"Avito reports {total_ads} total ads; fetching up to {eff_pages} page(s)."
                log.info(msg)
                if on_log:
                    on_log(msg)

            priced = sum(1 for it in found if it.get("price") is not None)
            unpriced = len(found) - priced
            before_count = len(items_by_id)
            for it in found:
                items_by_id[it["id"]] = it
            added = len(items_by_id) - before_count

            msg = f"Page {p}/{eff_pages}: {len(found)} listings ({priced} priced, {unpriced} no price listed)."
            log.info(msg)
            if on_log:
                on_log(msg)
            if on_progress:
                on_progress(p, eff_pages)

            if not found or p >= eff_pages:
                break
            if total_ads is None and len(found) < ADS_PER_PAGE:
                break
            if p > 1 and added == 0:
                break
            p += 1
            time.sleep(max(0.5, delay) + random.random() * 1.0)
    return list(items_by_id.values())
