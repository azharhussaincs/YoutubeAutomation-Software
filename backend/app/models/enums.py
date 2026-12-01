from __future__ import annotations

import enum


class UserRole(enum.StrEnum):
    USER = "user"
    ADMIN = "admin"


class ProjectStatus(enum.StrEnum):
    DRAFT = "draft"
    PLANNING = "planning"
    PLANNED = "planned"
    GENERATING = "generating"
    READY = "ready"  # all shots + audio generated, renderable
    RENDERING = "rendering"
    COMPLETED = "completed"
    FAILED = "failed"


class PromptKind(enum.StrEnum):
    INITIAL = "initial"
    SECTION = "section"
    CONTINUATION = "continuation"
    REVISION = "revision"


class PlanDocumentKind(enum.StrEnum):
    BRIEF = "brief"
    OUTLINE = "outline"
    AUDIO_PLAN = "audio_plan"
    METADATA = "metadata"


class NodeStatus(enum.StrEnum):
    """Status of a timeline node (chapter / scene / shot)."""

    PLANNED = "planned"
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"
    STALE = "stale"  # inputs changed since last generation


class SpeakerKind(enum.StrEnum):
    NARRATOR = "narrator"
    CHARACTER = "character"


class AssetKind(enum.StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLE = "subtitle"
    DOCUMENT = "document"


class AssetSource(enum.StrEnum):
    UPLOAD = "upload"
    GENERATED = "generated"
    RENDERED = "rendered"
    LIBRARY = "library"


class AudioCueKind(enum.StrEnum):
    MUSIC = "music"
    SFX = "sfx"
    AMBIENCE = "ambience"


class SubtitleMode(enum.StrEnum):
    NONE = "none"
    BURNED = "burned"
    FILE = "file"
    BOTH = "both"


class RenderStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    QC = "qc"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    RETRYING = "retrying"
    BLOCKED = "blocked"  # an upstream dependency failed or was cancelled

    @property
    def is_terminal(self) -> bool:
        return self in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED)


class ResourceClass(enum.StrEnum):
    LLM = "llm"
    IMAGE = "image"
    VIDEO = "video"
    TTS = "tts"
    CPU = "cpu"
