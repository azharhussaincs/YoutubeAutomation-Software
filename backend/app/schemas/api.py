"""Public API contracts. Storage keys and filesystem paths never appear here."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.languages.registry import is_supported
from app.styles.registry import _PROFILE_BY_SLUG, _STYLE_BY_SLUG, ASPECT_RATIOS


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- auth


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    display_name: str = Field(min_length=1, max_length=120)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class UserOut(ORM):
    id: uuid.UUID
    email: str
    display_name: str
    role: str


# ---------------------------------------------------------------- projects

SubtitleModeT = Literal["none", "burned", "file", "both"]


class RenderRequest(BaseModel):
    profile: str
    language: str | None = None
    subtitle_mode: SubtitleModeT = "both"
    subtitle_style: dict[str, Any] | None = None

    @field_validator("profile")
    @classmethod
    def _profile(cls, v: str) -> str:
        if v not in _PROFILE_BY_SLUG:
            raise ValueError(f"unknown render profile '{v}'")
        return v

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str | None) -> str | None:
        if v is not None and not is_supported(v):
            raise ValueError(f"unsupported language '{v}'")
        return v


class ProjectSettings(BaseModel):
    narrator_voice: str | None = None
    music: bool = True
    sfx: bool = True
    fps: int = Field(30, ge=12, le=60)
    max_shot_s: float = Field(6.0, ge=2, le=20)
    reframe: Literal["blur", "crop", "pad"] = "blur"
    subtitle_mode: SubtitleModeT = "both"
    subtitle_style: dict[str, Any] = Field(default_factory=dict)
    render_profiles: list[str] = Field(default_factory=lambda: ["youtube-1080p"])


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field("", max_length=5000)
    prompt: str = Field(min_length=3, max_length=20000)
    target_duration_s: int = Field(ge=10, le=4 * 3600)
    primary_language: str = "en"
    visual_style: str = "cinematic-3d"
    master_aspect: str = "16:9"
    settings: ProjectSettings = Field(default_factory=ProjectSettings)

    @field_validator("primary_language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if not is_supported(v):
            raise ValueError(f"unsupported language '{v}'")
        return v

    @field_validator("visual_style")
    @classmethod
    def _style(cls, v: str) -> str:
        if v not in _STYLE_BY_SLUG:
            raise ValueError(f"unknown visual style '{v}'")
        return v

    @field_validator("master_aspect")
    @classmethod
    def _aspect(cls, v: str) -> str:
        if v not in ASPECT_RATIOS:
            raise ValueError(f"unsupported aspect ratio '{v}'")
        return v


class ProjectUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    description: str | None = Field(None, max_length=5000)
    target_duration_s: int | None = Field(None, ge=10, le=4 * 3600)
    visual_style: str | None = None
    settings: ProjectSettings | None = None

    @field_validator("visual_style")
    @classmethod
    def _style(cls, v: str | None) -> str | None:
        if v is not None and v not in _STYLE_BY_SLUG:
            raise ValueError(f"unknown visual style '{v}'")
        return v


class ProjectOut(ORM):
    id: uuid.UUID
    title: str
    description: str
    status: str
    target_duration_s: int
    primary_language: str
    visual_style: str
    master_aspect: str
    settings: dict[str, Any]
    current_version: int
    created_at: datetime
    updated_at: datetime


class ProjectSummary(ProjectOut):
    thumbnail_url: str | None = None
    shots_total: int = 0
    shots_ready: int = 0
    renders_completed: int = 0


class GenerateIn(BaseModel):
    renders: list[RenderRequest] | None = None  # default: from project settings


class ExtendIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=20000)
    duration_s: int = Field(ge=10, le=2 * 3600)
    renders: list[RenderRequest] | None = None


class LocalizeIn(BaseModel):
    language: str
    renders: list[RenderRequest] | None = None

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if not is_supported(v):
            raise ValueError(f"unsupported language '{v}'")
        return v


# ---------------------------------------------------------------- prompts


class PromptIn(BaseModel):
    text: str = Field(min_length=3, max_length=20000)
    kind: Literal["initial", "section", "continuation", "revision"] = "section"
    target_duration_s: int | None = Field(None, ge=5, le=4 * 3600)


class PromptPatch(BaseModel):
    text: str | None = Field(None, min_length=3, max_length=20000)
    target_duration_s: int | None = Field(None, ge=5, le=4 * 3600)


class PromptOut(ORM):
    id: uuid.UUID
    position: int
    kind: str
    text: str
    target_duration_s: int | None


class ReorderIn(BaseModel):
    ids: list[uuid.UUID]


# ---------------------------------------------------------------- characters


class CharacterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    role: str = Field("", max_length=120)
    description: str = Field("", max_length=4000)
    appearance: str = Field("", max_length=4000)
    clothing: str = Field("", max_length=2000)
    colors: str = Field("", max_length=300)
    personality: str = Field("", max_length=2000)
    age_category: str = Field("", max_length=40)
    consistency_notes: str = Field("", max_length=4000)
    voice_id: str | None = Field(None, max_length=120)


class CharacterPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    role: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=4000)
    appearance: str | None = Field(None, max_length=4000)
    clothing: str | None = Field(None, max_length=2000)
    colors: str | None = Field(None, max_length=300)
    personality: str | None = Field(None, max_length=2000)
    age_category: str | None = Field(None, max_length=40)
    consistency_notes: str | None = Field(None, max_length=4000)
    voice_id: str | None = Field(None, max_length=120)


class AssetOut(ORM):
    id: uuid.UUID
    kind: str
    source: str
    mime_type: str
    original_filename: str | None
    size_bytes: int
    duration_s: float | None
    width: int | None
    height: int | None
    fps: float | None
    sample_rate: int | None
    codec: str | None
    provider: str | None
    model: str | None
    is_dev_placeholder: bool
    license: dict[str, Any]
    created_at: datetime
    url: str = ""


class CharacterReferenceOut(BaseModel):
    id: uuid.UUID
    kind: str
    notes: str
    asset: AssetOut


class CharacterOut(ORM):
    id: uuid.UUID
    name: str
    role: str
    description: str
    appearance: str
    clothing: str
    colors: str
    personality: str
    age_category: str
    consistency_notes: str
    voice_id: str | None
    references: list[CharacterReferenceOut] = Field(default_factory=list)


class EnvironmentOut(ORM):
    id: uuid.UUID
    name: str
    description: str
    lighting: str
    time_of_day: str
    weather: str
    palette: str


# ---------------------------------------------------------------- timeline


class LineOut(ORM):
    id: uuid.UUID
    position: int
    language: str
    speaker_kind: str
    character_id: uuid.UUID | None
    text: str
    delivery: str
    duration_s: float | None
    audio_url: str | None = None


class TakeOut(ORM):
    id: uuid.UUID
    version: int
    aspect: str
    compiled_prompt: str
    duration_s: float | None
    provider: str | None
    model: str | None
    created_at: datetime
    keyframe_url: str | None = None
    clip_url: str | None = None
    is_dev: bool = False


class ShotOut(ORM):
    id: uuid.UUID
    position: int
    action: str
    camera: dict[str, Any]
    transition_in: str
    target_duration_s: float
    sfx: list[str]
    status: str
    current_take_id: uuid.UUID | None
    character_ids: list[uuid.UUID] = Field(default_factory=list)
    lines: list[LineOut] = Field(default_factory=list)
    current_take: TakeOut | None = None
    takes_count: int = 0


class SceneOut(ORM):
    id: uuid.UUID
    position: int
    title: str
    summary: str
    mood: str
    environment_id: uuid.UUID | None
    target_duration_s: float
    status: str
    shots: list[ShotOut] = Field(default_factory=list)


class ChapterOut(ORM):
    id: uuid.UUID
    position: int
    title: str
    summary: str
    target_duration_s: float
    status: str
    prompt_id: uuid.UUID | None
    scenes: list[SceneOut] = Field(default_factory=list)


class StructureOut(BaseModel):
    chapters: list[ChapterOut]
    characters: list[CharacterOut]
    environments: list[EnvironmentOut]
    languages: list[str]


class ShotPatch(BaseModel):
    action: str | None = Field(None, min_length=3, max_length=8000)
    camera: dict[str, str] | None = None
    target_duration_s: float | None = Field(None, ge=1, le=60)
    transition_in: Literal["cut", "crossfade", "fade_from_black"] | None = None
    character_ids: list[uuid.UUID] | None = None


class LinePatch(BaseModel):
    text: str | None = Field(None, min_length=1, max_length=4000)
    delivery: str | None = Field(None, max_length=200)


class RegenerateIn(BaseModel):
    visual: bool = True
    voice: bool = False


class SelectTakeIn(BaseModel):
    take_id: uuid.UUID


class ReorderShotsIn(BaseModel):
    ids: list[uuid.UUID]


# ---------------------------------------------------------------- renders & jobs


class RenderOut(ORM):
    id: uuid.UUID
    language: str
    profile: str
    profile_spec: dict[str, Any]
    subtitle_mode: str
    status: str
    duration_s: float | None
    qc_report: dict[str, Any] | None
    error: str | None
    created_at: datetime
    completed_at: datetime | None
    video_url: str | None = None
    subtitles: list[dict[str, Any]] = Field(default_factory=list)
    is_dev: bool = False


class JobOut(ORM):
    id: uuid.UUID
    kind: str
    label: str
    stage: str
    status: str
    progress: float
    attempts: int
    max_attempts: int
    target_type: str | None
    target_id: uuid.UUID | None
    provider: str | None
    model: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    batch_id: uuid.UUID | None


class StageProgress(BaseModel):
    stage: str
    total: int
    completed: int
    running: int
    failed: int
    queued: int
    progress: float
    status: str


class ProgressOut(BaseModel):
    project_status: str
    overall: float
    stages: list[StageProgress]
    active: bool


class PlanDocOut(ORM):
    id: uuid.UUID
    kind: str
    language: str
    content: dict[str, Any]
    revision: int
    edited_by_user: bool
    provider: str | None
    model: str | None
    updated_at: datetime


class PlanDocPatch(BaseModel):
    content: dict[str, Any]


class VersionOut(ORM):
    id: uuid.UUID
    number: int
    label: str
    created_at: datetime


class VersionIn(BaseModel):
    label: str = Field("", max_length=200)


TokenOut.model_rebuild()
