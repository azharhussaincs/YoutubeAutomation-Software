"""Provider / model registry, routing policies and generation records.

Secrets are never stored here: providers reference an environment variable by
*name* (`secret_ref`); the value is resolved server-side at call time.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, IdMixin, TimestampMixin, str_enum


class Capability(enum.StrEnum):
    LLM = "llm"
    IMAGE = "image"
    VIDEO = "video"
    TTS = "tts"
    MUSIC = "music"
    SFX = "sfx"
    EMBEDDING = "embedding"
    VISION = "vision"
    TRANSCRIPTION = "transcription"


class Location(enum.StrEnum):
    LOCAL = "local"  # runs on this machine / private network
    CLOUD = "cloud"  # external API
    DEV = "dev"  # development/test placeholder, never presented as AI


class HealthStatus(enum.StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    CONFIGURATION_ERROR = "configuration_error"
    AUTH_ERROR = "auth_error"
    RATE_LIMITED = "rate_limited"
    UNKNOWN = "unknown"


class AIProvider(IdMixin, TimestampMixin, Base):
    __tablename__ = "ai_providers"

    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    adapter: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. ollama, openai_compatible
    adapter_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    location: Mapped[Location] = mapped_column(str_enum(Location), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(500))
    secret_ref: Mapped[str | None] = mapped_column(String(64))  # env var NAME, never the value
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="ui", nullable=False)  # seed | env | ui
    health_status: Mapped[HealthStatus] = mapped_column(
        str_enum(HealthStatus), default=HealthStatus.UNKNOWN, nullable=False
    )
    health_detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    health_latency_ms: Mapped[float | None] = mapped_column(Float)
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    models: Mapped[list[AIModel]] = relationship(back_populates="provider", cascade="all, delete-orphan")


class AIModel(IdMixin, TimestampMixin, Base):
    __tablename__ = "ai_models"
    __table_args__ = (UniqueConstraint("provider_id", "capability", "model_name"),)

    provider_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capability: Mapped[Capability] = mapped_column(str_enum(Capability), nullable=False, index=True)
    model_name: Mapped[str] = mapped_column(String(200), nullable=False)  # provider-side identifier
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Relative tiers 1-5 used by routing profiles (quality / speed); admin-editable.
    quality_tier: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    speed_tier: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)  # lower = preferred
    context_window: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    languages: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)  # [] = any
    modalities: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    # Optional pricing, e.g. {"input_per_mtok": 2.0, "output_per_mtok": 10.0} / {"per_image": ..} / {"per_second": ..}
    cost: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    # Optional hardware needs when running on this host: {"min_vram_gb": 24, "min_ram_gb": 16, "gpu": true}
    requirements: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    # Model-specific defaults merged into request.extra (temperature, steps, voice…)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="ui", nullable=False)  # seed | env | discovered | ui

    provider: Mapped[AIProvider] = relationship(back_populates="models")


class RoutingPolicy(IdMixin, TimestampMixin, Base):
    """System policy (project_id NULL) or a per-project override."""

    __tablename__ = "ai_routing_policies"
    __table_args__ = (
        Index("uq_ai_routing_policies_system", text("(project_id IS NULL)"), unique=True,
              postgresql_where=text("project_id IS NULL")),
        UniqueConstraint("project_id"),
    )

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(16), default="inherit", nullable=False)
    profile: Mapped[str] = mapped_column(String(16), default="inherit", nullable=False)
    fallback: Mapped[str] = mapped_column(String(16), default="inherit", nullable=False)  # chain | none | inherit
    allow_dev: Mapped[bool | None] = mapped_column(Boolean)  # None = inherit
    # {capability: {"models": [model_id,…], "location": "any|local|cloud", "fallback": bool, "source": "ui|env"}}
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)


class GenerationRecord(IdMixin, Base):
    """Immutable record of exactly what produced an artifact (reproducibility & audit)."""

    __tablename__ = "generation_records"
    __table_args__ = (Index("ix_generation_records_target", "target_type", "target_id"),)

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_type: Mapped[str | None] = mapped_column(String(40))
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    capability: Mapped[str] = mapped_column(String(32), nullable=False)
    task: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # Snapshot of the provider/model at generation time (does not depend on current config)
    provider_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    adapter: Mapped[str] = mapped_column(String(64), nullable=False)
    adapter_version: Mapped[int] = mapped_column(Integer, nullable=False)
    model_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_models.id", ondelete="SET NULL")
    )
    model_name: Mapped[str] = mapped_column(String(200), nullable=False)
    model_version: Mapped[str | None] = mapped_column(String(200))  # reported by the provider, if any
    location: Mapped[str] = mapped_column(String(16), nullable=False)
    endpoint_type: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    seed: Mapped[int | None] = mapped_column(Integer)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)  # resolution, duration…
    attempts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)  # fallbacks tried
    routing: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)  # mode/profile/reason
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)  # tokens, latency
    provenance: Mapped[str] = mapped_column(String(16), default="ai", server_default="ai", nullable=False)
    is_dev: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    legacy: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # backfilled from old assets
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
