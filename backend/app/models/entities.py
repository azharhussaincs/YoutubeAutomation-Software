"""Relational domain model.

See docs/ARCHITECTURE.md §5. Media is always referenced via `assets.id`;
storage keys are internal and never exposed through the API.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, IdMixin, TimestampMixin, str_enum
from app.models.enums import (
    AssetKind,
    AssetSource,
    AudioCueKind,
    NodeStatus,
    PlanDocumentKind,
    ProjectStatus,
    PromptKind,
    RenderStatus,
    SpeakerKind,
    SubtitleMode,
    UserRole,
)

CASCADE = "all, delete-orphan"


def _fk(target: str, *, nullable: bool = False, ondelete: str = "CASCADE", index: bool = True, **kw: Any):
    return mapped_column(
        UUID(as_uuid=True), ForeignKey(target, ondelete=ondelete, **kw), nullable=nullable, index=index
    )


# ---------------------------------------------------------------- users


class User(IdMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[UserRole] = mapped_column(str_enum(UserRole), default=UserRole.USER, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


# ---------------------------------------------------------------- projects


class Project(IdMixin, TimestampMixin, Base):
    __tablename__ = "projects"

    owner_id: Mapped[uuid.UUID] = _fk("users.id")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[ProjectStatus] = mapped_column(
        str_enum(ProjectStatus), default=ProjectStatus.DRAFT, nullable=False
    )
    target_duration_s: Mapped[int] = mapped_column(Integer, nullable=False)
    primary_language: Mapped[str] = mapped_column(String(16), nullable=False)
    visual_style: Mapped[str] = mapped_column(String(64), nullable=False)
    master_aspect: Mapped[str] = mapped_column(String(16), default="16:9", nullable=False)
    # Free-form production settings: narrator voice, subtitle prefs, music on/off, pacing…
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    prompts: Mapped[list[Prompt]] = relationship(
        back_populates="project", cascade=CASCADE, order_by="Prompt.position"
    )
    chapters: Mapped[list[Chapter]] = relationship(
        back_populates="project", cascade=CASCADE, order_by="Chapter.position"
    )
    characters: Mapped[list[Character]] = relationship(back_populates="project", cascade=CASCADE)
    environments: Mapped[list[Environment]] = relationship(back_populates="project", cascade=CASCADE)


class ProjectVersion(IdMixin, TimestampMixin, Base):
    """Immutable snapshot of a project's structure (no media copies)."""

    __tablename__ = "project_versions"
    __table_args__ = (UniqueConstraint("project_id", "number"),)

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class Prompt(IdMixin, TimestampMixin, Base):
    """An ordered user instruction; all prompts of a project describe one video."""

    __tablename__ = "prompts"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[PromptKind] = mapped_column(str_enum(PromptKind), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # Optional requested duration for this section (seconds)
    target_duration_s: Mapped[int | None] = mapped_column(Integer)

    project: Mapped[Project] = relationship(back_populates="prompts")


class PlanDocument(IdMixin, TimestampMixin, Base):
    """Editable planning artifacts: creative brief, outline, audio plan, YouTube metadata."""

    __tablename__ = "plan_documents"
    __table_args__ = (UniqueConstraint("project_id", "kind", "language"),)

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    kind: Mapped[PlanDocumentKind] = mapped_column(str_enum(PlanDocumentKind), nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    edited_by_user: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    generation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("generation_records.id", ondelete="SET NULL"), nullable=True
    )


# ---------------------------------------------------------------- cast & world


class Character(IdMixin, TimestampMixin, Base):
    __tablename__ = "characters"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    appearance: Mapped[str] = mapped_column(Text, default="", nullable=False)
    clothing: Mapped[str] = mapped_column(Text, default="", nullable=False)
    colors: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    personality: Mapped[str] = mapped_column(Text, default="", nullable=False)
    age_category: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    consistency_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    voice_id: Mapped[str | None] = mapped_column(String(120))
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Character-specific generation settings: negative_prompt, reference_strength (0-1), prompt_suffix.
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    # Set when imported from another project; the identity (name, look, voice, references) is copied.
    source_character_id: Mapped[uuid.UUID | None] = _fk("characters.id", nullable=True, ondelete="SET NULL")

    project: Mapped[Project] = relationship(back_populates="characters")
    references: Mapped[list[CharacterReference]] = relationship(
        back_populates="character", cascade=CASCADE, order_by="CharacterReference.created_at"
    )


class CharacterReference(IdMixin, TimestampMixin, Base):
    __tablename__ = "character_references"

    character_id: Mapped[uuid.UUID] = _fk("characters.id")
    asset_id: Mapped[uuid.UUID] = _fk("assets.id", ondelete="RESTRICT")
    kind: Mapped[str] = mapped_column(String(40), default="appearance", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)

    character: Mapped[Character] = relationship(back_populates="references")


class Environment(IdMixin, TimestampMixin, Base):
    __tablename__ = "environments"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    lighting: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    time_of_day: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    weather: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    palette: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    camera_language: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    reference_asset_id: Mapped[uuid.UUID | None] = _fk("assets.id", nullable=True, ondelete="SET NULL")
    source_environment_id: Mapped[uuid.UUID | None] = _fk("environments.id", nullable=True, ondelete="SET NULL")

    project: Mapped[Project] = relationship(back_populates="environments")


# ---------------------------------------------------------------- timeline


class Chapter(IdMixin, TimestampMixin, Base):
    __tablename__ = "chapters"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    prompt_id: Mapped[uuid.UUID | None] = _fk("prompts.id", nullable=True, ondelete="SET NULL")
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    target_duration_s: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[NodeStatus] = mapped_column(str_enum(NodeStatus), default=NodeStatus.PLANNED)

    project: Mapped[Project] = relationship(back_populates="chapters")
    scenes: Mapped[list[Scene]] = relationship(
        back_populates="chapter", cascade=CASCADE, order_by="Scene.position"
    )


class Scene(IdMixin, TimestampMixin, Base):
    __tablename__ = "scenes"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    chapter_id: Mapped[uuid.UUID] = _fk("chapters.id")
    environment_id: Mapped[uuid.UUID | None] = _fk("environments.id", nullable=True, ondelete="SET NULL")
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    mood: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    target_duration_s: Mapped[float] = mapped_column(Float, nullable=False)
    # continuity metadata later scenes can reference: lighting, weather, props, positions…
    continuity: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[NodeStatus] = mapped_column(str_enum(NodeStatus), default=NodeStatus.PLANNED)

    chapter: Mapped[Chapter] = relationship(back_populates="scenes")
    shots: Mapped[list[Shot]] = relationship(back_populates="scene", cascade=CASCADE, order_by="Shot.position")


class ShotCharacter(Base):
    __tablename__ = "shot_characters"

    shot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shots.id", ondelete="CASCADE"), primary_key=True
    )
    character_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )


class Shot(IdMixin, TimestampMixin, Base):
    __tablename__ = "shots"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    scene_id: Mapped[uuid.UUID] = _fk("scenes.id")
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)  # what happens visually (LLM-written)
    camera: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    transition_in: Mapped[str] = mapped_column(String(40), default="cut", nullable=False)
    target_duration_s: Mapped[float] = mapped_column(Float, nullable=False)
    sfx: Mapped[list[str]] = mapped_column(JSONB, default=list, nullable=False)
    status: Mapped[NodeStatus] = mapped_column(str_enum(NodeStatus), default=NodeStatus.PLANNED)
    current_take_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shot_takes.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )

    scene: Mapped[Scene] = relationship(back_populates="shots")
    takes: Mapped[list[ShotTake]] = relationship(
        back_populates="shot",
        cascade=CASCADE,
        foreign_keys="ShotTake.shot_id",
        order_by="ShotTake.version",
    )
    lines: Mapped[list[ScriptLine]] = relationship(
        back_populates="shot", cascade=CASCADE, order_by="ScriptLine.position"
    )
    character_links: Mapped[list[ShotCharacter]] = relationship(cascade=CASCADE)


class ShotTake(IdMixin, TimestampMixin, Base):
    """One generation attempt of a shot's visuals. Never overwritten."""

    __tablename__ = "shot_takes"
    __table_args__ = (UniqueConstraint("shot_id", "version"),)

    shot_id: Mapped[uuid.UUID] = _fk("shots.id")
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    aspect: Mapped[str] = mapped_column(String(16), nullable=False)
    compiled_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    keyframe_asset_id: Mapped[uuid.UUID | None] = _fk("assets.id", nullable=True, ondelete="SET NULL")
    clip_asset_id: Mapped[uuid.UUID | None] = _fk("assets.id", nullable=True, ondelete="SET NULL")
    duration_s: Mapped[float | None] = mapped_column(Float)
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    seed: Mapped[int | None] = mapped_column(BigInteger)

    shot: Mapped[Shot] = relationship(back_populates="takes", foreign_keys=[shot_id])


class ScriptLine(IdMixin, TimestampMixin, Base):
    """Narration or dialogue for a shot, in one language."""

    __tablename__ = "script_lines"
    __table_args__ = (Index("ix_script_lines_shot_lang", "shot_id", "language"),)

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    shot_id: Mapped[uuid.UUID] = _fk("shots.id")
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    speaker_kind: Mapped[SpeakerKind] = mapped_column(str_enum(SpeakerKind), nullable=False)
    character_id: Mapped[uuid.UUID | None] = _fk("characters.id", nullable=True, ondelete="SET NULL")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    delivery: Mapped[str] = mapped_column(String(200), default="", nullable=False)  # tone hints
    audio_asset_id: Mapped[uuid.UUID | None] = _fk("assets.id", nullable=True, ondelete="SET NULL")
    duration_s: Mapped[float | None] = mapped_column(Float)  # measured from audio, never estimated
    word_timings: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # Where word timings came from: {"source": "aligned" | "tts" | "dev" | "estimated", "provider", "model",
    # "generation_id", "coverage", "reason"}. "estimated" means subtitles spread text over the measured audio.
    timing: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    input_hash: Mapped[str | None] = mapped_column(String(64))
    voice_id: Mapped[str | None] = mapped_column(String(120))
    generation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("generation_records.id", ondelete="SET NULL"), nullable=True
    )

    shot: Mapped[Shot] = relationship(back_populates="lines")


# ---------------------------------------------------------------- assets & audio


class Asset(IdMixin, TimestampMixin, Base):
    __tablename__ = "assets"
    __table_args__ = (Index("ix_assets_project_kind", "project_id", "kind"),)

    project_id: Mapped[uuid.UUID] = _fk("projects.id", index=False)
    kind: Mapped[AssetKind] = mapped_column(str_enum(AssetKind), nullable=False)
    source: Mapped[AssetSource] = mapped_column(str_enum(AssetSource), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    original_filename: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    duration_s: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    fps: Mapped[float | None] = mapped_column(Float)
    sample_rate: Mapped[int | None] = mapped_column(Integer)
    codec: Mapped[str | None] = mapped_column(String(40))
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    is_dev_placeholder: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # License / provenance info: {"type": "user-owned"|"generated"|"licensed", "source":…, "terms":…}
    license: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    generation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("generation_records.id", ondelete="SET NULL"), nullable=True
    )


class AudioCue(IdMixin, TimestampMixin, Base):
    """Music / SFX / ambience placed on the timeline (scene-relative or global)."""

    __tablename__ = "audio_cues"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    scene_id: Mapped[uuid.UUID | None] = _fk("scenes.id", nullable=True)
    kind: Mapped[AudioCueKind] = mapped_column(str_enum(AudioCueKind), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    mood: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    asset_id: Mapped[uuid.UUID | None] = _fk("assets.id", nullable=True, ondelete="SET NULL")
    gain_db: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    duck_under_voice: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    input_hash: Mapped[str | None] = mapped_column(String(64))


class SubtitleTrack(IdMixin, TimestampMixin, Base):
    __tablename__ = "subtitle_tracks"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    render_id: Mapped[uuid.UUID | None] = _fk("renders.id", nullable=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    format: Mapped[str] = mapped_column(String(8), nullable=False)  # srt | vtt | ass
    asset_id: Mapped[uuid.UUID] = _fk("assets.id", ondelete="RESTRICT")
    cue_count: Mapped[int] = mapped_column(Integer, nullable=False)


# ---------------------------------------------------------------- renders


class Render(IdMixin, TimestampMixin, Base):
    """A final output: one language x one render profile."""

    __tablename__ = "renders"

    project_id: Mapped[uuid.UUID] = _fk("projects.id")
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    profile: Mapped[str] = mapped_column(String(64), nullable=False)
    profile_spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    subtitle_mode: Mapped[SubtitleMode] = mapped_column(str_enum(SubtitleMode), nullable=False)
    subtitle_style: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[RenderStatus] = mapped_column(str_enum(RenderStatus), default=RenderStatus.QUEUED)
    output_asset_id: Mapped[uuid.UUID | None] = _fk("assets.id", nullable=True, ondelete="SET NULL")
    duration_s: Mapped[float | None] = mapped_column(Float)
    qc_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    timeline: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # resolved timeline used
    error: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
