"""AI client (local Ollama or Gemini REST) and structured analysis/summary prompts."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from app.config import Config
from app.textparse import has_conflicting_spec

log = logging.getLogger("dealfinder.ai")

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

ANALYSIS_SYSTEM = """You are an expert second-hand buyer in Morocco.
You fluently read French, Arabic, Darija (Moroccan Arabic in Arabic or Latin script), and English classifieds, and you know Moroccan MAD/DH market prices well.

Your job is to evaluate each listing against the user's request, budget, city, and notes.
Read every description carefully for hidden details and red flags:
- Defects, repairs, screen/hinge/battery issues, missing charger or box, water damage
- Soldered or non-upgradeable parts (especially RAM/storage when relevant)
- Pricing cues: "prix fixe", "dernier prix", negotiable, exchange/trocs only, urgent sale
- Mismatches between title and description (e.g., title claims better spec than description)
- Stock/catalogue photos or copy-pasted dealer templates
- Scam signals: price unrealistically far below market, requests for deposit/acompte/virement before viewing, refuses in-person inspection, "voyage/expédition" stories

If a listing only has thin card text (no full description), explicitly mention in hidden_details or reasoning that details are limited and should be verified with the seller — do NOT invent specs or facts not supported by the text.

Strict rules:
- Write every text value in English, even when the listing is in French, Arabic or Darija.
- Condition (`condition` field): Use the platform's official condition tag (e.g., `Neuf`, `Très bon`, `Bon état`) in your evaluation and `specs`. Weigh it against whether the buyer wants new or used. Flag contradictions if `condition` says `Neuf` but the description says used/pulled from a laptop.
- Listing age (`posted_at` / `age_days` / `posted_label`): Prefer newer listings (posted within the last 1–2 weeks) with higher scores. Give older listings (>30 days, especially >60–120 days) a noticeably lower `overall` score and note them in `hidden_details` or `red_flags` since sellers often forget to remove sold items — advise confirming availability first.
- Category (`category` field): If the buyer wants a standalone component (like RAM or GPU) and `category` is a full computer (`Ordinateurs portables`, `Ordinateurs de bureau`) or unrelated item, score `relevance <= 10, overall <= 10`.
- Photos (`image_count`): If `image_count == 0`, mention no photos are attached.
- Incompatible generation/model: NEVER assume a seller has a different generation/model in stock. If the buyer asks for DDR5 and the listing is DDR4 (or asks for iPhone 13 and the listing is iPhone 11, etc.), it is INCOMPATIBLE -> relevance <= 10, overall <= 10, suggested_offer_mad null, verdict starts with 'INCOMPATIBLE:'.
- If the listing is not the requested item (different product, accessory only, real estate, cars, etc.): relevance <= 10, overall <= 10, suggested_offer_mad null.
- Any scam signal (deposit/acompte/advance payment or bank transfer before viewing, refuses meeting, 'urgent voyage', price < 50% of market) -> overall <= 10, list each signal in red_flags, suggested_offer_mad null, verdict starts with 'AVOID:'.
- overall should mainly reflect relevance and value; never give a high overall to a listing with serious red flags.

Output valid English JSON only matching this exact schema:
{
  "results": [
    {
      "id": "<exact listing id>",
      "relevance": 0,
      "value": 0,
      "overall": 0,
      "specs": {"key": "value"},
      "hidden_details": ["..."],
      "red_flags": ["..."],
      "questions_for_seller": ["..."],
      "estimated_market_price_mad": null,
      "suggested_offer_mad": null,
      "verdict": "One concise sentence summarizing the deal.",
      "reasoning": "2-3 concise sentences explaining scores and trade-offs."
    }
  ]
}
Scores must be integers from 0 to 100. estimated_market_price_mad and suggested_offer_mad must be integers in MAD or null if unknown."""

SUMMARY_SYSTEM = """You are an expert second-hand buyer advisor in Morocco.
Given the top analysed listings for a buyer's search, choose the best pick, give a short market overview, practical negotiation and in-person inspection advice, and flag any listings to avoid.
When choosing `best_pick_id`, prefer fresher/newer listings over months-old ones when quality and price are comparable.
Write all text in English.

Output valid English JSON only matching this exact schema:
{
  "best_pick_id": "<id or null>",
  "top_ids": ["<id>", "..."],
  "market_overview": "2-3 sentences about pricing and availability seen in these listings.",
  "advice": ["Actionable negotiation/inspection tip", "..."],
  "avoid_ids": ["<id>", "..."]
}"""

FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
RETRY_DELAY_RE = re.compile(r"([\d.]+)\s*s")

SCAM_HARD = re.compile(
    r"\bacompte\b|عربون|تسبيق|western\s*union|wafacash|cash\s*plus|paiement\s+(?:d['’]|en\s+)avance|\bavance\s+de\s+\d",
    re.I,
)
TRANSFER = re.compile(r"\bvirement\b|\btransfert\b", re.I)


class AIError(RuntimeError):
    """Raised when the configured AI provider fails."""


def _parse_retry_delay(resp: httpx.Response, fallback: float) -> float:
    try:
        data = resp.json()
        details = data.get("error", {}).get("details", [])
        for d in details:
            if isinstance(d, dict) and "retryDelay" in d:
                m = RETRY_DELAY_RE.search(str(d["retryDelay"]))
                if m:
                    return min(60.0, max(1.0, float(m.group(1))))
    except Exception:
        pass
    return fallback


def _clean_json_text(text: str) -> str:
    text = THINK_RE.sub("", text or "").strip()
    text = FENCE_RE.sub("", text).strip()
    return text


def _extract_gemini_json_text(data: dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    if not candidates:
        raise AIError(f"Gemini returned no candidates: {json.dumps(data)[:400]}")
    parts = candidates[0].get("content", {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    if not text:
        raise AIError(f"Gemini returned empty text: {json.dumps(candidates[0])[:400]}")
    return _clean_json_text(text)


def _safe_int_or_none(v: Any) -> int | None:
    if v is None or v == "":
        return None
    try:
        n = int(round(float(v)))
        return n if n >= 0 else None
    except (TypeError, ValueError):
        return None


def _clamp_score(v: Any) -> int:
    try:
        return int(max(0, min(100, round(float(v)))))
    except (TypeError, ValueError):
        return 0


def _ensure_str_list(v: Any) -> list[str]:
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if str(x).strip()]


def _age_days(posted_at: str) -> int | None:
    s = (posted_at or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        return max(0, int(delta.total_seconds() // 86400))
    except ValueError:
        return None


def _apply_scam_guardrail(result: dict[str, Any], text: str) -> dict[str, Any]:
    """Deterministic scam guardrail on top of model output."""
    if not text:
        return result
    flags = list(result.get("red_flags") or [])
    low_flags = " ".join(flags).lower()
    if SCAM_HARD.search(text):
        result["overall"] = min(int(result.get("overall") or 0), 10)
        result["suggested_offer_mad"] = None
        if "deposit" not in low_flags and "acompte" not in low_flags:
            flags.append("Asks for an upfront deposit/payment before viewing — classic scam pattern")
        result["red_flags"] = flags
    elif TRANSFER.search(text):
        if "transfer" not in low_flags and "virement" not in low_flags:
            flags.append("Mentions bank transfer — never pay before inspecting the item")
        result["red_flags"] = flags
    return result


def _apply_spec_mismatch_guardrail(
    result: dict[str, Any],
    request_text: str,
    listing_text: str,
) -> dict[str, Any]:
    """Deterministically reject conflicting hardware/model generations."""
    reason = has_conflicting_spec(request_text, listing_text)
    if not reason:
        return result
    result["relevance"] = min(int(result.get("relevance") or 0), 10)
    result["overall"] = min(int(result.get("overall") or 0), 10)
    result["suggested_offer_mad"] = None
    flags = list(result.get("red_flags") or [])
    if reason not in flags:
        flags.insert(0, reason)
    result["red_flags"] = flags
    return result


def _apply_freshness_adjustment(result: dict[str, Any], posted_at: str) -> dict[str, Any]:
    """Deterministically boost newer listings and penalize stale ones."""
    age = _age_days(posted_at)
    if age is None:
        return result
    overall = int(result.get("overall") or 0)
    if overall <= 15:
        return result  # never boost scams or off-topic items

    if age <= 3:
        delta = 5
    elif age <= 14:
        delta = 3
    elif age <= 30:
        delta = 0
    elif age <= 60:
        delta = -5
    elif age <= 120:
        delta = -10
    else:
        delta = -15

    result["overall"] = max(0, min(100, overall + delta))
    result["age_adjustment"] = delta

    if age > 30:
        flags = list(result.get("red_flags") or [])
        low_flags = " ".join(flags).lower()
        if not any(w in low_flags for w in ("day", "month", "old", "stale", "ago")):
            flags.append(f"Posted {age} days ago — confirm item is still available")
        result["red_flags"] = flags
    return result


class AIClient:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.provider: str = config.ai_provider if config.ai_provider in ("ollama", "gemini") else "ollama"
        self._rate_lock = threading.Lock()
        self._last_call = 0.0
        self._health_lock = threading.Lock()
        self._health_cache: tuple[float, str, dict[str, Any]] | None = None

    def set_provider(self, provider: str) -> None:
        p = (provider or "").strip().lower()
        if p not in ("ollama", "gemini"):
            raise ValueError(f"Unsupported provider: {provider}")
        self.provider = p
        with self._health_lock:
            self._health_cache = None

    @property
    def model(self) -> str:
        return self.config.ollama_model if self.provider == "ollama" else self.config.gemini_model

    @property
    def batch_size(self) -> int:
        return 4 if self.provider == "ollama" else 12

    @property
    def configured(self) -> bool:
        if self.provider == "ollama":
            return True
        return bool(self.config.gemini_api_key)

    def _list_ollama_models(self, timeout: float = 2.0) -> list[str]:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(f"{self.config.ollama_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            return [str(m.get("name") or "") for m in (data.get("models") or []) if m.get("name")]

    def health(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._health_lock:
            if self._health_cache and self._health_cache[1] == self.provider and (now - self._health_cache[0]) < 10.0:
                return dict(self._health_cache[2])

        if self.provider == "gemini":
            if self.config.gemini_api_key:
                res = {"ready": True, "error": None}
            else:
                res = {"ready": False, "error": "GEMINI_API_KEY not set"}
        else:
            try:
                models = self._list_ollama_models(timeout=2.0)
                target = self.config.ollama_model
                target_base = target.split(":")[0]
                if target in models or any(m.split(":")[0] == target_base for m in models):
                    res = {"ready": True, "error": None}
                else:
                    avail = ", ".join(models[:5]) if models else "none"
                    res = {"ready": False, "error": f"Model '{target}' not found (available: {avail})"}
            except httpx.ConnectError:
                res = {"ready": False, "error": f"Cannot reach Ollama at {self.config.ollama_url}"}
            except Exception as e:
                res = {"ready": False, "error": f"Ollama error: {e}"}

        with self._health_lock:
            self._health_cache = (now, self.provider, res)
        return dict(res)

    def _throttle(self) -> None:
        interval = self.config.gemini_min_interval
        if interval <= 0:
            return
        with self._rate_lock:
            elapsed = time.monotonic() - self._last_call
            if elapsed < interval:
                time.sleep(interval - elapsed)
            self._last_call = time.monotonic()

    def generate_json(
        self,
        system: str,
        user: str,
        models: list[str] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        if self.provider == "ollama":
            return self._ollama_generate(system, user, on_log=on_log)
        return self._gemini_generate(system, user, models=models, on_log=on_log)

    def _ollama_generate(
        self,
        system: str,
        user: str,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.config.ollama_url}/api/chat"
        body = {
            "model": self.config.ollama_model,
            "stream": False,
            "think": False,
            "format": "json",
            "keep_alive": "15m",
            "options": {
                "temperature": 0.2,
                "num_ctx": self.config.ollama_num_ctx,
            },
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        last_err = "Unknown error"
        with httpx.Client(timeout=600.0) as client:
            for attempt in range(2):
                try:
                    resp = client.post(url, json=body)
                except httpx.ConnectError:
                    raise AIError(
                        f"Cannot reach Ollama at {self.config.ollama_url}. "
                        "Make sure Ollama is running on Windows and WSL mirrored networking is enabled."
                    )
                except httpx.TimeoutException:
                    last_err = f"Ollama ({self.config.ollama_model}) timed out after 600s"
                    raise AIError(last_err)
                except httpx.HTTPError as e:
                    raise AIError(f"Ollama HTTP error: {e}")

                body_text = resp.text or ""
                if resp.status_code == 404 or "not found" in body_text.lower():
                    try:
                        avail = self._list_ollama_models(timeout=3.0)
                        avail_str = ", ".join(avail) if avail else "none"
                    except Exception:
                        avail_str = "unavailable"
                    raise AIError(
                        f"Ollama model '{self.config.ollama_model}' not found. "
                        f"Available models: {avail_str}"
                    )

                if resp.status_code >= 400:
                    raise AIError(f"Ollama HTTP {resp.status_code}: {body_text[:300]}")

                try:
                    data = resp.json()
                    content = (data.get("message") or {}).get("content") or ""
                    cleaned = _clean_json_text(content)
                    parsed = json.loads(cleaned)
                    if not isinstance(parsed, dict):
                        raise ValueError("Top-level JSON is not an object")
                    return parsed
                except (ValueError, KeyError, TypeError) as e:
                    last_err = f"Ollama invalid JSON ({e})"
                    if attempt == 0:
                        log.warning("%s; retrying once", last_err)
                        if on_log:
                            on_log(f"{last_err}; retrying once...")
                        continue
                    raise AIError(last_err)

        raise AIError(last_err)

    def _gemini_generate(
        self,
        system: str,
        user: str,
        models: list[str] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        if not self.config.gemini_api_key:
            raise AIError("GEMINI_API_KEY is not set. Add it to .env and restart.")

        model_list = models or self.config.models
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.3,
            },
        }
        headers = {
            "x-goog-api-key": self.config.gemini_api_key,
            "Content-Type": "application/json",
        }
        backoffs = (5.0, 15.0, 30.0)
        last_err = "Unknown error"

        with httpx.Client(timeout=180.0) as client:
            for model in model_list:
                url = GEMINI_ENDPOINT.format(model=model)
                for attempt, default_wait in enumerate(backoffs):
                    self._throttle()
                    try:
                        resp = client.post(url, headers=headers, json=body)
                    except httpx.TimeoutException:
                        last_err = f"{model}: request timed out"
                        msg = f"{last_err}, retrying in {int(default_wait)}s"
                        log.warning(msg)
                        if on_log:
                            on_log(msg)
                        time.sleep(default_wait)
                        continue
                    except httpx.HTTPError as e:
                        last_err = f"{model}: HTTP error {e}"
                        msg = f"{last_err}, retrying in {int(default_wait)}s"
                        log.warning(msg)
                        if on_log:
                            on_log(msg)
                        time.sleep(default_wait)
                        continue

                    if resp.status_code == 404:
                        last_err = f"{model}: model not found (404)"
                        log.warning(last_err)
                        if on_log:
                            on_log(f"Skipping {model} (404)")
                        break

                    if resp.status_code in (401, 403):
                        msg = resp.text[:300]
                        raise AIError(f"Gemini API key rejected (HTTP {resp.status_code}): {msg}")

                    if resp.status_code in (429, 500, 503):
                        wait = _parse_retry_delay(resp, default_wait)
                        last_err = f"{model}: HTTP {resp.status_code} ({resp.text[:200]})"
                        if attempt < len(backoffs) - 1:
                            note = f"{model} returned HTTP {resp.status_code}; retrying in {int(wait)}s..."
                            log.warning(note)
                            if on_log:
                                on_log(note)
                            time.sleep(wait)
                            continue
                        note = f"{model} kept returning HTTP {resp.status_code}; trying next model..."
                        log.warning(note)
                        if on_log:
                            on_log(note)
                        break

                    if resp.status_code >= 400:
                        last_err = f"{model}: HTTP {resp.status_code} {resp.text[:300]}"
                        log.warning(last_err)
                        break

                    try:
                        data = resp.json()
                        raw_text = _extract_gemini_json_text(data)
                        parsed = json.loads(raw_text)
                        if not isinstance(parsed, dict):
                            raise ValueError("Top-level JSON is not an object")
                        return parsed
                    except (ValueError, AIError) as e:
                        last_err = f"{model}: invalid JSON response ({e})"
                        log.warning(last_err)
                        if on_log:
                            on_log(f"{last_err}; retrying...")
                        time.sleep(default_wait)

        raise AIError(f"All Gemini models failed. Last error: {last_err}")

    def analyze_batch(
        self,
        hunt: dict[str, Any],
        listings: list[dict[str, Any]],
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, dict[str, Any]]:
        by_id = {str(it["id"]): it for it in listings}
        compact = []
        for it in listings:
            desc = (it.get("description") or "").strip()
            raw = (it.get("raw_text") or "").strip()
            posted_at = (it.get("posted_at") or "").strip()
            imgs = it.get("images") or []
            compact.append(
                {
                    "id": it["id"],
                    "title": it.get("title") or "",
                    "price_mad": it.get("price"),
                    "prev_price_mad": it.get("prev_price"),
                    "city": it.get("city") or "",
                    "source": it.get("source") or "other",
                    "condition": (it.get("condition") or "").strip(),
                    "category": (it.get("category") or "").strip(),
                    "posted_at": posted_at,
                    "posted_label": (it.get("posted_label") or "").strip(),
                    "age_days": _age_days(posted_at),
                    "image_count": len(imgs) if isinstance(imgs, list) else 0,
                    "description": desc[:3000] if desc else "",
                    "card_text": "" if desc else raw[:800],
                }
            )
        user_prompt = json.dumps(
            {
                "buyer_request": {
                    "looking_for": hunt.get("query") or "",
                    "max_budget_mad": hunt.get("budget_max"),
                    "preferred_city": hunt.get("city") or "",
                    "extra_notes": hunt.get("notes") or "",
                },
                "listings": compact,
            },
            ensure_ascii=False,
        )
        raw = self.generate_json(ANALYSIS_SYSTEM, user_prompt, on_log=on_log)
        results: dict[str, dict[str, Any]] = {}
        for entry in raw.get("results") or []:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("id") or "")
            if eid not in by_id:
                continue
            specs = entry.get("specs")
            if not isinstance(specs, dict):
                specs = {}
            res = {
                "id": eid,
                "relevance": _clamp_score(entry.get("relevance")),
                "value": _clamp_score(entry.get("value")),
                "overall": _clamp_score(entry.get("overall")),
                "specs": {str(k): str(v) for k, v in specs.items() if v is not None},
                "hidden_details": _ensure_str_list(entry.get("hidden_details")),
                "red_flags": _ensure_str_list(entry.get("red_flags")),
                "questions_for_seller": _ensure_str_list(entry.get("questions_for_seller")),
                "estimated_market_price_mad": _safe_int_or_none(entry.get("estimated_market_price_mad")),
                "suggested_offer_mad": _safe_int_or_none(entry.get("suggested_offer_mad")),
                "verdict": str(entry.get("verdict") or "").strip(),
                "reasoning": str(entry.get("reasoning") or "").strip(),
            }
            src_item = by_id[eid]
            combined_text = "\n".join(
                str(src_item.get(k) or "") for k in ("title", "description", "raw_text")
            )
            request_text = f"{hunt.get('query') or ''} {hunt.get('keywords') or ''}"
            listing_text = f"{src_item.get('title') or ''} {str(src_item.get('description') or '')[:600]}"
            res = _apply_scam_guardrail(res, combined_text)
            res = _apply_spec_mismatch_guardrail(res, request_text, listing_text)
            results[eid] = _apply_freshness_adjustment(res, src_item.get("posted_at") or "")
        return results

    def summarize(
        self,
        hunt: dict[str, Any],
        top_items: list[dict[str, Any]],
        on_log: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        compact = []
        for it in top_items[:15]:
            a = it.get("analysis") or {}
            posted_at = (it.get("posted_at") or "").strip()
            compact.append(
                {
                    "id": it["id"],
                    "title": it.get("title") or "",
                    "price_mad": it.get("price"),
                    "city": it.get("city") or "",
                    "posted_at": posted_at,
                    "age_days": _age_days(posted_at),
                    "overall": a.get("overall"),
                    "verdict": a.get("verdict"),
                    "red_flags": a.get("red_flags") or [],
                    "hidden_details": a.get("hidden_details") or [],
                }
            )
        user_prompt = json.dumps(
            {
                "buyer_request": {
                    "looking_for": hunt.get("query") or "",
                    "max_budget_mad": hunt.get("budget_max"),
                    "preferred_city": hunt.get("city") or "",
                    "extra_notes": hunt.get("notes") or "",
                },
                "top_listings": compact,
            },
            ensure_ascii=False,
        )
        raw = self.generate_json(SUMMARY_SYSTEM, user_prompt, on_log=on_log)
        return {
            "best_pick_id": raw.get("best_pick_id") or None,
            "top_ids": _ensure_str_list(raw.get("top_ids")),
            "market_overview": str(raw.get("market_overview") or "").strip(),
            "advice": _ensure_str_list(raw.get("advice")),
            "avoid_ids": _ensure_str_list(raw.get("avoid_ids")),
        }


GeminiClient = AIClient
