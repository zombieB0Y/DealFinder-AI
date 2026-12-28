"""Runtime configuration loaded from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    ai_provider: str
    ollama_url: str
    ollama_model: str
    ollama_num_ctx: int
    gemini_api_key: str
    gemini_model: str
    gemini_fallback_models: tuple[str, ...]
    gemini_min_interval: float
    host: str
    port: int
    db_path: str

    @property
    def models(self) -> list[str]:
        out: list[str] = []
        for m in (self.gemini_model, *self.gemini_fallback_models):
            m = m.strip()
            if m and m not in out:
                out.append(m)
        return out


def load_config() -> Config:
    provider = os.environ.get("AI_PROVIDER", "ollama").strip().lower()
    if provider not in ("ollama", "gemini"):
        provider = "ollama"
    ollama_url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").strip().rstrip("/") or "http://127.0.0.1:11434"
    ollama_model = os.environ.get("OLLAMA_MODEL", "qwen9b-cc:latest").strip() or "qwen9b-cc:latest"
    try:
        ollama_num_ctx = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))
    except ValueError:
        ollama_num_ctx = 8192

    fallbacks = tuple(
        m.strip()
        for m in os.environ.get(
            "GEMINI_FALLBACK_MODELS", "gemini-flash-latest,gemini-3.5-flash-lite"
        ).split(",")
        if m.strip()
    )
    try:
        min_interval = float(os.environ.get("GEMINI_MIN_INTERVAL", "4"))
    except ValueError:
        min_interval = 4.0
    try:
        port = int(os.environ.get("PORT", "8000"))
    except ValueError:
        port = 8000
    return Config(
        ai_provider=provider,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        ollama_num_ctx=max(1024, ollama_num_ctx),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash").strip() or "gemini-3.5-flash",
        gemini_fallback_models=fallbacks,
        gemini_min_interval=max(0.0, min_interval),
        host=os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=port,
        db_path=os.environ.get("DB_PATH", "dealfinder.db").strip() or "dealfinder.db",
    )
