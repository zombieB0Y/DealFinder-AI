"""Background job runner for Avito fetching, AI ranking, and auto-refresh."""
from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any

from app.ai import AIClient, AIError
from app.db import Database, content_hash
from app.sources import avito
from app.textparse import (
    effective_keywords,
    has_conflicting_spec,
    keyword_tokens,
    matches_keywords,
    title_keyword_hits,
)

log = logging.getLogger("dealfinder.ranker")

MAX_PER_RUN = 60
BUDGET_MULTIPLIER = 2.0


class JobManager:
    def __init__(self, db: Database, ai: AIClient) -> None:
        self.db = db
        self.ai = ai
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._auto_threads: dict[int, threading.Event] = {}

    def _create_job(self, kind: str, hunt_id: int) -> str:
        jid = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[jid] = {
                "id": jid,
                "kind": kind,
                "hunt_id": hunt_id,
                "state": "queued",
                "progress": 0,
                "total": 0,
                "log": [],
                "error": None,
                "started": time.time(),
                "finished": None,
            }
        return jid

    def _update(self, jid: str, **kwargs: Any) -> None:
        with self._lock:
            if jid in self._jobs:
                self._jobs[jid].update(kwargs)

    def _append_log(self, jid: str, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            if jid in self._jobs:
                self._jobs[jid]["log"].append(f"[{stamp}] {msg}")
                if len(self._jobs[jid]["log"]) > 200:
                    self._jobs[jid]["log"] = self._jobs[jid]["log"][-200:]

    def get_job(self, jid: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(jid)
            if not j:
                return None
            return {**j, "log": list(j["log"])}

    def start_fetch(self, hunt_id: int) -> str:
        jid = self._create_job("fetch", hunt_id)
        t = threading.Thread(target=self._run_fetch, args=(jid, hunt_id), daemon=True)
        t.start()
        return jid

    def start_rank(self, hunt_id: int) -> str:
        jid = self._create_job("rank", hunt_id)
        t = threading.Thread(target=self._run_rank, args=(jid, hunt_id), daemon=True)
        t.start()
        return jid

    def _run_fetch(self, jid: str, hunt_id: int) -> str:
        hunt = self.db.get_hunt(hunt_id)
        if not hunt:
            self._update(jid, state="error", error="Hunt not found", finished=time.time())
            return "error"

        base_url = (hunt.get("avito_url") or "").strip() or avito.default_search_url(
            effective_keywords(hunt) or hunt["query"]
        )
        budget = hunt.get("budget_max")
        max_price = int(budget * BUDGET_MULTIPLIER) if budget else None
        url = avito.with_price_range(base_url, max_price) if max_price else base_url
        self._update(jid, state="running", total=5, progress=0)
        self._append_log(jid, f"Fetching Avito: {url}")
        try:
            items = avito.fetch(
                url,
                pages=5,
                delay=1.5,
                max_price=max_price,
                on_log=lambda m: self._append_log(jid, m),
                on_progress=lambda p, t: self._update(jid, progress=p, total=t),
            )
            new_count = 0
            for it in items:
                if self.db.upsert_listing(hunt_id, it):
                    new_count += 1
            self._append_log(jid, f"Fetched {len(items)} listings ({new_count} new).")
            if not items:
                self._append_log(
                    jid,
                    "No listings extracted. Avito may have changed layout or returned an empty page.",
                )
            job = self.get_job(jid)
            total = (job or {}).get("total") or 1
            self._update(jid, state="done", progress=total, finished=time.time())
            return "done"
        except avito.Blocked as e:
            msg = str(e)
            self._append_log(jid, f"BLOCKED: {msg}")
            self._update(jid, state="blocked", error=msg, progress=1, finished=time.time())
            return "blocked"
        except Exception as e:
            msg = f"Fetch error: {e}"
            log.exception("fetch job failed")
            self._append_log(jid, msg)
            self._update(jid, state="error", error=msg, finished=time.time())
            return "error"

    def _run_rank(self, jid: str, hunt_id: int) -> str:
        hunt = self.db.get_hunt(hunt_id)
        if not hunt:
            self._update(jid, state="error", error="Hunt not found", finished=time.time())
            return "error"
        if not self.ai.configured:
            msg = "GEMINI_API_KEY is not configured in .env."
            self._append_log(jid, msg)
            self._update(jid, state="error", error=msg, finished=time.time())
            return "error"

        self._update(jid, state="running")
        listings = self.db.list_listings(hunt_id)
        if not listings:
            self._append_log(jid, "No listings to rank yet. Fetch or send listings first.")
            self._update(jid, state="done", progress=0, total=0, finished=time.time())
            return "done"

        budget = hunt.get("budget_max")
        max_allowed = budget * BUDGET_MULTIPLIER if budget else None
        candidates: list[dict[str, Any]] = []
        over_budget = 0
        for it in listings:
            p = it.get("price")
            if max_allowed and p is not None and p > max_allowed:
                over_budget += 1
                continue
            candidates.append(it)

        if over_budget:
            self._append_log(jid, f"Skipped {over_budget} listings priced > 200% of budget ({int(max_allowed):,} MAD).")

        eff_kw = effective_keywords(hunt)
        tokens = keyword_tokens(eff_kw)
        request_text = f"{hunt.get('query') or ''} {hunt.get('keywords') or ''}"
        kept: list[dict[str, Any]] = []
        off_topic = 0
        incompatible = 0
        for it in candidates:
            listing_text = f"{it.get('title') or ''} {str(it.get('description') or '')[:600]}"
            if has_conflicting_spec(request_text, listing_text):
                incompatible += 1
                continue
            if tokens and not matches_keywords(it, tokens):
                off_topic += 1
                continue
            kept.append(it)
        if incompatible:
            self._append_log(jid, f"Skipped {incompatible} incompatible generation/model listing(s).")
        if off_topic:
            self._append_log(
                jid,
                f"Skipped {off_topic} off-topic listings (don't match keywords: {eff_kw}).",
            )
        candidates = kept

        if not candidates:
            self._append_log(jid, "No matching listings left after filtering.")
            self._update(jid, state="done", progress=0, total=0, finished=time.time())
            return "done"

        # Prioritize priced in-budget items, then stronger title keyword matches, then cheapest/newest
        candidates.sort(
            key=lambda x: (
                x["price"] is None,
                -title_keyword_hits(x, tokens),
                x["price"] or 0,
                -(x["last_seen"] or 0),
            )
        )
        max_per_run = 24 if self.ai.provider == "ollama" else MAX_PER_RUN
        if len(candidates) > max_per_run:
            capped = len(candidates) - max_per_run
            candidates = candidates[:max_per_run]
            self._append_log(jid, f"Capped run at {max_per_run} listings ({capped} deferred).")

        existing_hashes = self.db.get_analysis_hashes(hunt_id)
        to_analyze: list[tuple[dict[str, Any], str]] = []
        cached = 0
        for it in candidates:
            ch = content_hash(
                it.get("title") or "",
                it.get("price"),
                it.get("description") or "",
                it.get("condition") or "",
                it.get("posted_at") or "",
            )
            if existing_hashes.get(it["id"]) == ch:
                cached += 1
            else:
                to_analyze.append((it, ch))

        if cached:
            self._append_log(jid, f"Using cached analysis for {cached} unchanged listing(s).")

        total_steps = len(to_analyze) + 1  # +1 for summary step
        self._update(jid, total=total_steps, progress=0)

        try:
            done_count = 0
            batch_size = self.ai.batch_size
            for i in range(0, len(to_analyze), batch_size):
                chunk = to_analyze[i : i + batch_size]
                batch_items = [pair[0] for pair in chunk]
                hash_map = {pair[0]["id"]: pair[1] for pair in chunk}
                self._append_log(
                    jid,
                    f"Analyzing batch {i // batch_size + 1} ({len(batch_items)} listing(s)) with {self.ai.provider} ({self.ai.model})...",
                )
                results = self.ai.analyze_batch(
                    hunt,
                    batch_items,
                    on_log=lambda m: self._append_log(jid, m),
                )
                saved = 0
                for lid, res in results.items():
                    self.db.save_analysis(hunt_id, lid, hash_map[lid], res)
                    saved += 1
                self._append_log(jid, f"Saved {saved}/{len(batch_items)} AI evaluations.")
                done_count += len(chunk)
                self._update(jid, progress=done_count)

            all_results = self.db.get_results(hunt_id)
            analysed = [r for r in all_results if r.get("analysis")]
            if analysed:
                self._append_log(jid, f"Generating buying advice summary from top {min(15, len(analysed))} listing(s)...")
                summary = self.ai.summarize(
                    hunt,
                    analysed[:15],
                    on_log=lambda m: self._append_log(jid, m),
                )
                self.db.save_summary(hunt_id, summary)
                self._append_log(jid, "Summary ready.")
            else:
                self._append_log(jid, "No analysed listings available for summary.")

            self._update(jid, state="done", progress=total_steps, finished=time.time())
            return "done"
        except AIError as e:
            msg = str(e)
            self._append_log(jid, f"AI ERROR: {msg}")
            self._update(jid, state="error", error=msg, finished=time.time())
            return "error"
        except Exception as e:
            msg = f"Rank error: {e}"
            log.exception("rank job failed")
            self._append_log(jid, msg)
            self._update(jid, state="error", error=msg, finished=time.time())
            return "error"

    def ensure_auto_loop(self, hunt_id: int, minutes: int) -> None:
        self.stop_auto_loop(hunt_id)
        if minutes <= 0:
            return
        stop_evt = threading.Event()
        self._auto_threads[hunt_id] = stop_evt

        def _loop() -> None:
            interval = max(1, minutes) * 60
            log.info("auto-refresh started for hunt %d every %dm", hunt_id, minutes)
            while not stop_evt.wait(interval):
                hunt = self.db.get_hunt(hunt_id)
                if not hunt or (hunt.get("auto_minutes") or 0) <= 0:
                    break
                fjid = self._create_job("fetch", hunt_id)
                status = self._run_fetch(fjid, hunt_id)
                if status == "blocked":
                    log.info("auto-refresh stopped for hunt %d (blocked)", hunt_id)
                    break
                rjid = self._create_job("rank", hunt_id)
                self._run_rank(rjid, hunt_id)
            self._auto_threads.pop(hunt_id, None)

        threading.Thread(target=_loop, daemon=True).start()

    def stop_auto_loop(self, hunt_id: int) -> None:
        evt = self._auto_threads.pop(hunt_id, None)
        if evt:
            evt.set()
