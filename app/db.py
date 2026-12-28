"""Thread-safe SQLite storage for hunts, listings, analyses, and settings."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from typing import Any


SCHEMA = """
CREATE TABLE IF NOT EXISTS hunts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,
    budget_max INTEGER,
    city TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '',
    avito_url TEXT NOT NULL DEFAULT '',
    auto_minutes INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT,
    created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS listings (
    id TEXT NOT NULL,
    hunt_id INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'other',
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    price INTEGER,
    city TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL DEFAULT '',
    posted_label TEXT NOT NULL DEFAULT '',
    condition TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    images_json TEXT NOT NULL DEFAULT '[]',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    prev_price INTEGER,
    PRIMARY KEY (id, hunt_id),
    FOREIGN KEY (hunt_id) REFERENCES hunts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS analyses (
    hunt_id INTEGER NOT NULL,
    listing_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    result_json TEXT NOT NULL,
    overall INTEGER NOT NULL DEFAULT 0,
    ts REAL NOT NULL,
    PRIMARY KEY (hunt_id, listing_id),
    FOREIGN KEY (hunt_id) REFERENCES hunts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def content_hash(
    title: str,
    price: int | None,
    description: str,
    condition: str = "",
    posted_at: str = "",
) -> str:
    raw = f"{title or ''}|{'' if price is None else price}|{description or ''}|{condition or ''}|{posted_at or ''}|v3"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(hunts)").fetchall()}
            if "keywords" not in cols:
                self._conn.execute("ALTER TABLE hunts ADD COLUMN keywords TEXT NOT NULL DEFAULT ''")
            lcols = {r[1] for r in self._conn.execute("PRAGMA table_info(listings)").fetchall()}
            for col_name, col_def in (
                ("posted_at", "TEXT NOT NULL DEFAULT ''"),
                ("posted_label", "TEXT NOT NULL DEFAULT ''"),
                ("condition", "TEXT NOT NULL DEFAULT ''"),
                ("category", "TEXT NOT NULL DEFAULT ''"),
                ("images_json", "TEXT NOT NULL DEFAULT '[]'"),
            ):
                if col_name not in lcols:
                    self._conn.execute(f"ALTER TABLE listings ADD COLUMN {col_name} {col_def}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- settings ----------
    def get_setting(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else None

    def set_setting(self, key: str, value: str | None) -> None:
        with self._lock:
            if value is None:
                self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                self._conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                    (key, str(value)),
                )
            self._conn.commit()

    def get_active_hunt_id(self) -> int | None:
        val = self.get_setting("active_hunt_id")
        if val is None:
            return None
        try:
            hid = int(val)
        except ValueError:
            return None
        with self._lock:
            row = self._conn.execute("SELECT id FROM hunts WHERE id = ?", (hid,)).fetchone()
            return hid if row else None

    def set_active_hunt_id(self, hunt_id: int | None) -> None:
        self.set_setting("active_hunt_id", str(hunt_id) if hunt_id is not None else None)

    # ---------- hunts ----------
    def create_hunt(
        self,
        query: str,
        budget_max: int | None = None,
        city: str = "",
        notes: str = "",
        keywords: str = "",
        avito_url: str = "",
        auto_minutes: int = 0,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO hunts(query, budget_max, city, notes, keywords, avito_url, auto_minutes, created)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    query.strip(),
                    budget_max,
                    city.strip(),
                    notes.strip(),
                    keywords.strip(),
                    avito_url.strip(),
                    int(auto_minutes or 0),
                    now,
                ),
            )
            hid = int(cur.lastrowid)
            self._conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('active_hunt_id', ?)",
                (str(hid),),
            )
            self._conn.commit()
            return self.get_hunt(hid)  # type: ignore[return-value]

    def _hunt_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        raw_sum = d.pop("summary_json", None)
        d["summary"] = json.loads(raw_sum) if raw_sum else None
        return d

    def get_hunt(self, hunt_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM hunts WHERE id = ?", (hunt_id,)).fetchone()
            return self._hunt_row_to_dict(row) if row else None

    def update_hunt(
        self,
        hunt_id: int,
        query: str,
        budget_max: int | None = None,
        city: str = "",
        notes: str = "",
        keywords: str = "",
        avito_url: str = "",
        auto_minutes: int = 0,
    ) -> dict[str, Any] | None:
        with self._lock:
            cur = self._conn.execute(
                """UPDATE hunts
                   SET query = ?, budget_max = ?, city = ?, notes = ?, keywords = ?, avito_url = ?, auto_minutes = ?
                   WHERE id = ?""",
                (
                    query.strip(),
                    budget_max,
                    city.strip(),
                    notes.strip(),
                    keywords.strip(),
                    avito_url.strip(),
                    int(auto_minutes or 0),
                    hunt_id,
                ),
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            return self.get_hunt(hunt_id)

    def list_hunts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT h.*,
                          (SELECT COUNT(*) FROM listings l WHERE l.hunt_id = h.id) AS listing_count,
                          (SELECT COUNT(*) FROM analyses a WHERE a.hunt_id = h.id) AS analysed_count
                   FROM hunts h
                   ORDER BY h.created DESC"""
            ).fetchall()
            return [self._hunt_row_to_dict(r) for r in rows]

    def delete_hunt(self, hunt_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM hunts WHERE id = ?", (hunt_id,))
            active = self.get_setting("active_hunt_id")
            if active == str(hunt_id):
                nxt = self._conn.execute("SELECT id FROM hunts ORDER BY created DESC LIMIT 1").fetchone()
                if nxt:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO settings(key, value) VALUES ('active_hunt_id', ?)",
                        (str(nxt["id"]),),
                    )
                else:
                    self._conn.execute("DELETE FROM settings WHERE key = 'active_hunt_id'")
            self._conn.commit()
            return cur.rowcount > 0

    def save_summary(self, hunt_id: int, summary: dict[str, Any] | None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE hunts SET summary_json = ? WHERE id = ?",
                (json.dumps(summary, ensure_ascii=False) if summary is not None else None, hunt_id),
            )
            self._conn.commit()

    # ---------- listings ----------
    def upsert_listing(self, hunt_id: int, item: dict[str, Any], replace_detail: bool = False) -> bool:
        """Insert or update a listing. Returns True if newly inserted."""
        now = time.time()
        lid = str(item["id"])
        source = str(item.get("source") or "other")
        url = str(item.get("url") or "")
        title = str(item.get("title") or "").strip()
        price = item.get("price")
        if price is not None:
            try:
                price = int(price)
            except (TypeError, ValueError):
                price = None
        city = str(item.get("city") or "").strip()
        description = str(item.get("description") or "").strip()
        raw_text = str(item.get("raw_text") or "").strip()
        posted_at = str(item.get("posted_at") or "").strip()
        posted_label = str(item.get("posted_label") or "").strip()
        condition = str(item.get("condition") or "").strip()
        category = str(item.get("category") or "").strip()
        raw_imgs = item.get("images") or []
        images: list[str] = []
        if isinstance(raw_imgs, list):
            for u in raw_imgs:
                us = str(u or "").strip()
                if us.startswith(("http://", "https://")) and us not in images:
                    images.append(us)
                if len(images) >= 6:
                    break

        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM listings WHERE id = ? AND hunt_id = ?",
                (lid, hunt_id),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """INSERT INTO listings
                       (id, hunt_id, source, url, title, price, city, description, raw_text,
                        posted_at, posted_label, condition, category, images_json,
                        first_seen, last_seen, prev_price)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
                    (
                        lid, hunt_id, source, url, title, price, city, description, raw_text,
                        posted_at, posted_label, condition, category,
                        json.dumps(images, ensure_ascii=False),
                        now, now,
                    ),
                )
                self._conn.commit()
                return True

            old_price = existing["price"]
            prev_price = existing["prev_price"]
            new_price = price if price is not None else old_price
            if price is not None and old_price is not None and price != old_price:
                prev_price = old_price

            new_desc = (
                description if (replace_detail and description)
                else (description if len(description) > len(existing["description"] or "") else existing["description"])
            )
            new_raw = (
                raw_text if (replace_detail and raw_text)
                else (raw_text if len(raw_text) > len(existing["raw_text"] or "") else existing["raw_text"])
            )
            new_title = title if (title and (not existing["title"] or len(title) >= len(existing["title"]) and len(existing["title"]) < 8)) else existing["title"]
            new_city = existing["city"] or city
            new_url = existing["url"] or url
            new_source = existing["source"] if existing["source"] != "other" else source
            new_posted_at = posted_at or (existing["posted_at"] or "")
            new_posted_label = posted_label or (existing["posted_label"] or "")
            new_condition = condition or (existing["condition"] or "")
            new_category = category or (existing["category"] or "")
            try:
                old_images = json.loads(existing["images_json"] or "[]")
                if not isinstance(old_images, list):
                    old_images = []
            except (TypeError, ValueError):
                old_images = []
            new_images = (
                images if (replace_detail and images)
                else (images if len(images) >= len(old_images) and images else old_images)
            )

            self._conn.execute(
                """UPDATE listings
                   SET source = ?, url = ?, title = ?, price = ?, city = ?, description = ?,
                       raw_text = ?, posted_at = ?, posted_label = ?, condition = ?, category = ?,
                       images_json = ?, last_seen = ?, prev_price = ?
                   WHERE id = ? AND hunt_id = ?""",
                (
                    new_source, new_url, new_title, new_price, new_city, new_desc,
                    new_raw, new_posted_at, new_posted_label, new_condition, new_category,
                    json.dumps(new_images, ensure_ascii=False), now, prev_price, lid, hunt_id,
                ),
            )
            self._conn.commit()
            return False

    def _listing_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        raw_imgs = d.pop("images_json", "[]")
        try:
            imgs = json.loads(raw_imgs or "[]")
            d["images"] = imgs if isinstance(imgs, list) else []
        except (TypeError, ValueError):
            d["images"] = []
        return d

    def list_listings(self, hunt_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM listings WHERE hunt_id = ? ORDER BY last_seen DESC",
                (hunt_id,),
            ).fetchall()
            return [self._listing_row_to_dict(r) for r in rows]

    # ---------- analyses ----------
    def get_analysis_hashes(self, hunt_id: int) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT listing_id, content_hash FROM analyses WHERE hunt_id = ?",
                (hunt_id,),
            ).fetchall()
            return {r["listing_id"]: r["content_hash"] for r in rows}

    def save_analysis(self, hunt_id: int, listing_id: str, chash: str, result: dict[str, Any]) -> None:
        overall = int(max(0, min(100, round(float(result.get("overall") or 0)))))
        with self._lock:
            self._conn.execute(
                """INSERT OR REPLACE INTO analyses(hunt_id, listing_id, content_hash, result_json, overall, ts)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (hunt_id, listing_id, chash, json.dumps(result, ensure_ascii=False), overall, time.time()),
            )
            self._conn.commit()

    def get_results(self, hunt_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT l.*,
                          a.result_json,
                          a.overall,
                          a.ts AS analysed_ts
                   FROM listings l
                   LEFT JOIN analyses a
                     ON a.hunt_id = l.hunt_id AND a.listing_id = l.id
                   WHERE l.hunt_id = ?
                   ORDER BY (a.overall IS NULL) ASC, a.overall DESC, l.posted_at DESC, l.last_seen DESC""",
                (hunt_id,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = self._listing_row_to_dict(r)
                raw = d.pop("result_json", None)
                d["analysis"] = json.loads(raw) if raw else None
                out.append(d)
            return out

    # ---------- counts ----------
    def counts(self, hunt_id: int | None = None) -> dict[str, int]:
        with self._lock:
            total_hunts = self._conn.execute("SELECT COUNT(*) FROM hunts").fetchone()[0]
            if hunt_id is None:
                total_listings = self._conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
                total_analysed = self._conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
                return {
                    "hunts": total_hunts,
                    "listings": total_listings,
                    "analysed": total_analysed,
                    "hunt_listings": 0,
                    "hunt_analysed": 0,
                }
            hl = self._conn.execute("SELECT COUNT(*) FROM listings WHERE hunt_id = ?", (hunt_id,)).fetchone()[0]
            ha = self._conn.execute("SELECT COUNT(*) FROM analyses WHERE hunt_id = ?", (hunt_id,)).fetchone()[0]
            return {
                "hunts": total_hunts,
                "listings": hl,
                "analysed": ha,
                "hunt_listings": hl,
                "hunt_analysed": ha,
            }
