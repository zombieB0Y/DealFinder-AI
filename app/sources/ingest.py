"""Normalize payloads from the Chrome extension or manual paste into DB listings."""
from __future__ import annotations

import re
from typing import Any

from app.db import Database
from app.textparse import (
    detect_source,
    guess_city,
    guess_title,
    listing_id,
    parse_condition,
    parse_price,
    parse_relative_posted,
)


FB_CUTOFF_RE = re.compile(
    r"^\s*(?:today['’]s\s+picks|s[eé]lection\s+du\s+jour|similar\s+listings|annonces\s+similaires|"
    r"more\s+from\s+this\s+seller|plus\s+d['’]annonces\s+de\s+ce\s+vendeur|related\s+searches|"
    r"recherches\s+associ[eé]es|send\s+seller\s+a\s+message|envoyer\s+un\s+message\s+au\s+vendeur|"
    r"اختيارات\s+اليوم|عمليات\s+بحث\s+ذات\s+صلة)\s*$",
    re.I,
)


def clean_fb_detail_text(text: str) -> str:
    """Strip Facebook Marketplace footer/related sections from detail text."""
    kept: list[str] = []
    for line in (text or "").splitlines():
        if FB_CUTOFF_RE.match(line):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def _clean_url(url: str, source: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if source == "facebook" and "/marketplace/item/" in u:
        return u.split("?")[0]
    if source == "avito":
        return u.split("#")[0]
    return u


def normalize_card(raw: dict[str, Any], default_source: str = "other") -> dict[str, Any] | None:
    url = str(raw.get("url") or "").strip()
    text = str(raw.get("text") or "").strip()
    if not url and not text:
        return None
    source = detect_source(url) if url else default_source
    if source == "other" and default_source in ("avito", "facebook"):
        source = default_source
    url = _clean_url(url, source)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    title = str(raw.get("title") or "").strip() or guess_title(lines)
    price = raw.get("price")
    if price is None:
        price = parse_price(text)
    elif isinstance(price, str):
        price = parse_price(price) or (int(re.sub(r"\D", "", price)) if re.search(r"\d", price) else None)
    city = str(raw.get("city") or "").strip() or guess_city(lines)
    lid = str(raw.get("id") or "").strip() or listing_id(url, text)
    images = _clean_images(raw.get("images"))
    condition = str(raw.get("condition") or "").strip() or parse_condition(text)
    posted_at = str(raw.get("posted_at") or "").strip()
    posted_label = str(raw.get("posted_label") or "").strip()
    if not posted_at:
        posted_at, rel_label = parse_relative_posted(text)
        if rel_label and not posted_label:
            posted_label = rel_label
    return {
        "id": lid,
        "source": source,
        "url": url,
        "title": title[:220],
        "price": price,
        "city": city,
        "description": str(raw.get("description") or "").strip(),
        "raw_text": text[:3000],
        "posted_at": posted_at,
        "posted_label": posted_label,
        "condition": condition,
        "category": str(raw.get("category") or "").strip(),
        "images": images,
    }


def _clean_images(raw_imgs: Any, limit: int = 6) -> list[str]:
    out: list[str] = []
    if not isinstance(raw_imgs, list):
        return out
    for u in raw_imgs:
        us = str(u or "").strip()
        if us.startswith(("http://", "https://")) and us not in out:
            out.append(us)
        if len(out) >= limit:
            break
    return out


def ingest_payload(db: Database, hunt_id: int, payload: dict[str, Any]) -> dict[str, int]:
    """Upsert cards and optional detail page from the Chrome extension."""
    src_hint = str(payload.get("source") or "other").lower()
    if src_hint not in ("avito", "facebook", "other"):
        src_hint = "other"

    received = 0
    new_count = 0

    for card in payload.get("items") or []:
        if not isinstance(card, dict):
            continue
        item = normalize_card(card, default_source=src_hint)
        if not item:
            continue
        received += 1
        if db.upsert_listing(hunt_id, item):
            new_count += 1

    detail = payload.get("detail")
    if isinstance(detail, dict) and (detail.get("url") or detail.get("text")):
        url = str(detail.get("url") or "").strip()
        text = str(detail.get("text") or "").strip()
        source = detect_source(url) if url else src_hint
        url = _clean_url(url, source)
        if source == "facebook":
            text = clean_fb_detail_text(text)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        title = str(detail.get("title") or "").strip() or guess_title(lines)
        price = parse_price(text)
        city = guess_city(lines)
        condition = str(detail.get("condition") or "").strip() or parse_condition(text)
        posted_at = str(detail.get("posted_at") or "").strip()
        posted_label = str(detail.get("posted_label") or "").strip()
        if not posted_at:
            posted_at, rel_label = parse_relative_posted(text)
            if rel_label and not posted_label:
                posted_label = rel_label
        item = {
            "id": listing_id(url, text),
            "source": source,
            "url": url,
            "title": title[:220],
            "price": price,
            "city": city,
            "description": text[:20000],
            "raw_text": text[:3000],
            "posted_at": posted_at,
            "posted_label": posted_label,
            "condition": condition,
            "category": str(detail.get("category") or "").strip(),
            "images": _clean_images(detail.get("images")),
        }
        received += 1
        if db.upsert_listing(hunt_id, item, replace_detail=True):
            new_count += 1

    return {"received": received, "new": new_count}


def ingest_pasted_text(db: Database, hunt_id: int, raw_text: str) -> dict[str, int]:
    """Split pasted text on `---` dividers or blank-line-separated blocks and upsert."""
    text = (raw_text or "").strip()
    if not text:
        return {"received": 0, "new": 0}

    if re.search(r"(?m)^---+\s*.*$", text):
        blocks = [b.strip() for b in re.split(r"(?m)^---+.*$", text) if b.strip()]
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n+", text) if b.strip()]

    received = 0
    new_count = 0
    url_re = re.compile(r"https?://\S+")
    for block in blocks:
        if len(block) < 4:
            continue
        m_url = url_re.search(block)
        url = m_url.group(0).rstrip(").,;\"'") if m_url else ""
        # Check legacy Title:/Price:/Description: format
        m_t = re.search(r"(?im)^title:\s*(.+)$", block)
        m_p = re.search(r"(?im)^price:\s*(.+)$", block)
        m_d = re.search(r"(?ims)^description:\s*(.*)$", block)
        item = normalize_card(
            {
                "url": url,
                "text": block,
                "title": m_t.group(1).strip() if m_t else "",
                "price": m_p.group(1).strip() if m_p else None,
                "description": m_d.group(1).strip() if m_d else (block if len(block) > 120 else ""),
            }
        )
        if not item:
            continue
        received += 1
        if db.upsert_listing(hunt_id, item):
            new_count += 1

    return {"received": received, "new": new_count}
