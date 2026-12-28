"""FastAPI server for DealFinder-AI."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.ai import AIClient
from app.config import load_config
from app.db import Database
from app.ranker import BUDGET_MULTIPLIER, JobManager
from app.sources.ingest import ingest_pasted_text, ingest_payload
from app.textparse import (
    effective_keywords,
    has_conflicting_spec,
    keyword_tokens,
    matches_keywords,
)

STATIC_DIR = Path(__file__).parent / "static"


class HuntCreate(BaseModel):
    query: str = Field(..., min_length=2)
    budget_max: int | None = None
    city: str = ""
    notes: str = ""
    keywords: str = ""
    avito_url: str = ""
    auto_minutes: int = 0


class AIProviderBody(BaseModel):
    provider: str


class PastePayload(BaseModel):
    text: str = ""


def create_app() -> FastAPI:
    cfg = load_config()
    db = Database(cfg.db_path)
    ai = AIClient(cfg)
    saved_provider = db.get_setting("ai_provider")
    if saved_provider in ("ollama", "gemini"):
        ai.set_provider(saved_provider)
    jobs = JobManager(db, ai)

    app = FastAPI(title="DealFinder-AI")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.config = cfg
    app.state.db = db
    app.state.ai = ai
    app.state.jobs = jobs
    app.state.last_ingest: dict[str, Any] | None = None

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    def _status_payload() -> dict[str, Any]:
        active_id = db.get_active_hunt_id()
        active_hunt = db.get_hunt(active_id) if active_id is not None else None
        h = ai.health()
        return {
            "provider": ai.provider,
            "ai_configured": ai.configured,
            "ai_ready": h["ready"],
            "ai_error": h["error"],
            "model": ai.model,
            "models": cfg.models if ai.provider == "gemini" else [cfg.ollama_model],
            "active_hunt_id": active_id,
            "active_hunt_query": active_hunt["query"] if active_hunt else None,
            "counts": db.counts(active_id),
            "last_ingest": app.state.last_ingest,
        }

    @app.get("/api/status")
    def status():
        return _status_payload()

    @app.post("/api/settings/ai")
    def set_ai_provider(body: AIProviderBody):
        p = (body.provider or "").strip().lower()
        if p not in ("ollama", "gemini"):
            raise HTTPException(status_code=400, detail="provider must be 'ollama' or 'gemini'")
        ai.set_provider(p)
        db.set_setting("ai_provider", p)
        return _status_payload()

    @app.get("/api/hunts")
    def list_hunts():
        return {"hunts": db.list_hunts(), "active_hunt_id": db.get_active_hunt_id()}

    @app.post("/api/hunts")
    def create_hunt(body: HuntCreate):
        budget = body.budget_max if (body.budget_max is not None and body.budget_max > 0) else None
        auto_m = max(0, int(body.auto_minutes or 0))
        hunt = db.create_hunt(
            query=body.query,
            budget_max=budget,
            city=body.city,
            notes=body.notes,
            keywords=body.keywords,
            avito_url=body.avito_url,
            auto_minutes=auto_m,
        )
        if auto_m > 0:
            jobs.ensure_auto_loop(hunt["id"], auto_m)
        return hunt

    @app.post("/api/hunts/{hunt_id}/activate")
    def activate_hunt(hunt_id: int):
        hunt = db.get_hunt(hunt_id)
        if not hunt:
            raise HTTPException(status_code=404, detail="Hunt not found")
        db.set_active_hunt_id(hunt_id)
        return {"active_hunt_id": hunt_id, "hunt": hunt}

    @app.patch("/api/hunts/{hunt_id}")
    @app.put("/api/hunts/{hunt_id}")
    def update_hunt(hunt_id: int, body: HuntCreate):
        budget = body.budget_max if (body.budget_max is not None and body.budget_max > 0) else None
        auto_m = max(0, int(body.auto_minutes or 0))
        hunt = db.update_hunt(
            hunt_id=hunt_id,
            query=body.query,
            budget_max=budget,
            city=body.city,
            notes=body.notes,
            keywords=body.keywords,
            avito_url=body.avito_url,
            auto_minutes=auto_m,
        )
        if not hunt:
            raise HTTPException(status_code=404, detail="Hunt not found")
        if auto_m > 0:
            jobs.ensure_auto_loop(hunt_id, auto_m)
        else:
            jobs.stop_auto_loop(hunt_id)
        return hunt

    @app.delete("/api/hunts/{hunt_id}")
    def delete_hunt(hunt_id: int):
        jobs.stop_auto_loop(hunt_id)
        ok = db.delete_hunt(hunt_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Hunt not found")
        return {"deleted": True, "active_hunt_id": db.get_active_hunt_id()}

    @app.post("/api/hunts/{hunt_id}/fetch")
    def fetch_hunt(hunt_id: int):
        if not db.get_hunt(hunt_id):
            raise HTTPException(status_code=404, detail="Hunt not found")
        jid = jobs.start_fetch(hunt_id)
        return {"job_id": jid}

    @app.post("/api/hunts/{hunt_id}/rank")
    def rank_hunt(hunt_id: int):
        if not db.get_hunt(hunt_id):
            raise HTTPException(status_code=404, detail="Hunt not found")
        jid = jobs.start_rank(hunt_id)
        return {"job_id": jid}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = jobs.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @app.get("/api/hunts/{hunt_id}/results")
    def get_results(hunt_id: int):
        hunt = db.get_hunt(hunt_id)
        if not hunt:
            raise HTTPException(status_code=404, detail="Hunt not found")
        results = db.get_results(hunt_id)
        budget = hunt.get("budget_max")
        tokens = keyword_tokens(effective_keywords(hunt))
        request_text = f"{hunt.get('query') or ''} {hunt.get('keywords') or ''}"
        counts = {"ranked": 0, "over_budget": 0, "off_topic": 0, "pending": 0}
        for item in results:
            listing_text = f"{item.get('title') or ''} {str(item.get('description') or '')[:600]}"
            if item.get("analysis") is not None:
                item["skip_reason"] = None
                counts["ranked"] += 1
            elif budget and item.get("price") is not None and item["price"] > budget * BUDGET_MULTIPLIER:
                item["skip_reason"] = "over_budget"
                counts["over_budget"] += 1
            elif has_conflicting_spec(request_text, listing_text):
                item["skip_reason"] = "off_topic"
                counts["off_topic"] += 1
            elif tokens and not matches_keywords(item, tokens):
                item["skip_reason"] = "off_topic"
                counts["off_topic"] += 1
            else:
                item["skip_reason"] = "pending"
                counts["pending"] += 1
        return {
            "hunt": hunt,
            "summary": hunt.get("summary"),
            "results": results,
            "counts": counts,
        }

    @app.post("/api/ingest")
    async def ingest(request: Request):
        active_id = db.get_active_hunt_id()
        if active_id is None:
            return JSONResponse(
                status_code=409,
                content={"error": "Create/select a hunt in the DealFinder page first"},
            )
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Payload must be a JSON object")
        res = ingest_payload(db, active_id, payload)
        app.state.last_ingest = {
            "ts": time.time(),
            "source": str(payload.get("source") or "other"),
            "page_url": str(payload.get("page_url") or ""),
            "received": res["received"],
            "new": res["new"],
            "hunt_id": active_id,
        }
        return {**res, "hunt_id": active_id}

    @app.post("/api/hunts/{hunt_id}/paste")
    def paste_listings(hunt_id: int, body: PastePayload):
        if not db.get_hunt(hunt_id):
            raise HTTPException(status_code=404, detail="Hunt not found")
        res = ingest_pasted_text(db, hunt_id, body.text)
        if res["received"] > 0:
            app.state.last_ingest = {
                "ts": time.time(),
                "source": "paste",
                "page_url": "",
                "received": res["received"],
                "new": res["new"],
                "hunt_id": hunt_id,
            }
        return {**res, "hunt_id": hunt_id}

    return app


app = create_app()
