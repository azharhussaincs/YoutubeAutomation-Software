"""Application configuration, loaded from environment variables / .env.

Secrets live only here (server side). Nothing in this module is ever sent to clients.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore"
    )

    environment: str = Field("development", description="development | test | production")
    log_level: str = "INFO"

    # --- Database ---
    database_url: str = "postgresql+asyncpg://studio:studio@localhost:5433/studio"

    # --- Storage ---
    storage_backend: str = "local"
    storage_path: Path = Path("./data/storage")
    work_path: Path = Path("./data/work")

    # --- Security ---
    secret_key: SecretStr = SecretStr("dev-insecure-change-me")
    access_token_minutes: int = 60 * 24
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    max_upload_mb: int = 25
    rate_limit_per_minute: int = 120
    allow_registration: bool = True

    # --- AI providers ---
    # Providers, models and routing live in the database (Settings -> AI). Environment variables such as
    # AI_MODE, LLM_PROVIDER/LLM_MODEL, OLLAMA_BASE_URL, ANTHROPIC_API_KEY are read by app/ai/bootstrap.py.
    ai_health_interval_s: float = 300.0

    # --- Workers ---
    worker_poll_seconds: float = 0.5
    worker_heartbeat_seconds: float = 10.0
    worker_stale_seconds: float = 120.0
    worker_concurrency_llm: int = 2
    worker_concurrency_image: int = 2
    worker_concurrency_video: int = 2
    worker_concurrency_tts: int = 4
    worker_concurrency_cpu: int = 2

    # --- Media ---
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    ffmpeg_threads: int = 0  # 0 = ffmpeg decides

    def concurrency_for(self, resource_class: str) -> int:
        return int(getattr(self, f"worker_concurrency_{resource_class}", 1))


@lru_cache
def get_settings() -> Settings:
    return Settings()
