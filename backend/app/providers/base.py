"""Stable internal contracts for every AI capability.

The pipeline only ever talks to these interfaces (through `app.ai.gateway`).
Adapters - cloud APIs, local runtimes (Ollama, vLLM, llama.cpp, LocalAI…),
custom HTTP servers, in-process models - implement them. Vendor specifics live
in `AdapterContext.provider_config` / `model_config` and `request.extra`, never
in the domain model.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel, SecretStr

T = TypeVar("T", bound=BaseModel)


class ProviderError(Exception):
    """Raised by adapters.

    kind: unavailable | auth | configuration | rate_limited | refused | invalid_output | error
    `retryable` tells the job system whether to back off and retry the same model;
    the gateway uses `kind` to decide whether falling back to another model is allowed.
    """

    def __init__(self, message: str, *, retryable: bool = True, kind: str = "error"):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind


class NotSupported(ProviderError):
    def __init__(self, message: str = "Not supported by this adapter"):
        super().__init__(message, retryable=False, kind="configuration")


@dataclass
class AdapterContext:
    """Everything an adapter instance needs. Built by the registry from DB rows + env secrets."""

    provider_slug: str
    model_name: str = ""
    base_url: str | None = None
    secret: SecretStr | None = None
    provider_config: dict[str, Any] = field(default_factory=dict)
    model_config: dict[str, Any] = field(default_factory=dict)
    location: str = "local"
    timeout_s: float = 600.0


@dataclass
class Capabilities:
    max_clip_seconds: float | None = None
    aspect_ratios: list[str] = field(default_factory=list)
    reference_images: bool = False
    languages: list[str] = field(default_factory=list)  # empty = any
    voices: list[dict[str, str]] = field(default_factory=list)
    word_timings: bool = False
    structured_output: bool = False
    streaming: bool = False
    is_dev: bool = False
    # False for deterministic, non-AI producers (e.g. image animation): provenance becomes "procedural".
    generative: bool = True
    # What the model actually does, e.g. text_to_image, image_to_image, reference_conditioning,
    # text_to_video, image_to_video. Empty = not declared.
    modes: list[str] = field(default_factory=list)
    notes: str = ""


@dataclass
class CostEstimate:
    """Cost in USD, or None when pricing is unknown (never invented)."""

    amount_usd: float | None
    unit: str = ""
    basis: str = ""


@dataclass
class HealthResult:
    status: str  # app.models.ai.HealthStatus value
    detail: str = ""
    latency_ms: float | None = None
    version: str | None = None


@dataclass
class DiscoveredModel:
    model_name: str
    capability: str
    display_name: str = ""
    context_window: int | None = None
    details: dict[str, Any] = field(default_factory=dict)
    languages: list[str] = field(default_factory=list)  # empty = unknown/any
    config: dict[str, Any] = field(default_factory=dict)  # initial model config (e.g. TTS voices)


class Provider(ABC):
    """Base for all adapters. Subclasses set `adapter`, `version` and `capability`."""

    adapter: ClassVar[str] = "base"
    version: ClassVar[int] = 1
    capability: ClassVar[str] = ""
    name: str = "base"  # provider slug (instance)
    model: str = ""  # model name (instance)

    def __init__(self, ctx: AdapterContext | None = None):
        self.ctx = ctx or AdapterContext(provider_slug=self.name, model_name=self.model)
        if ctx is not None:
            self.name = ctx.provider_slug
            self.model = ctx.model_name or self.model

    def capabilities(self) -> Capabilities:
        return Capabilities()

    async def health_check(self) -> HealthResult:
        return HealthResult("unknown", "health check not implemented for this adapter")

    async def discover_models(self) -> list[DiscoveredModel]:
        raise NotSupported("Model discovery is not supported by this adapter")

    def model_version(self) -> str | None:
        """Exact model build/version if the provider reports one (set after a call)."""
        return getattr(self, "_last_model_version", None)

    def _price(self, key: str, units: float) -> CostEstimate:
        price = self.ctx.model_config.get("_cost", {}).get(key)
        if price is None:
            return CostEstimate(None, key, "pricing not configured")
        return CostEstimate(round(float(price) * units, 6), key, "model registry pricing")


# ---------------------------------------------------------------- LLM


@dataclass
class TextRequest:
    prompt: str
    system: str = ""
    max_tokens: int = 4000
    temperature: float | None = None
    seed: int | None = None
    images: list[Path] = field(default_factory=list)  # for vision-capable chat models
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class TextResult:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass
class StructuredRequest(Generic[T]):
    task: str  # e.g. "brief", "outline", "chapter", "translate", "metadata"
    system: str
    prompt: str
    schema: type[T]
    context: dict[str, Any] = field(default_factory=dict)  # structured inputs (used by the dev planner)
    max_tokens: int = 16000
    temperature: float | None = None
    seed: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class StructuredResult(Generic[T]):
    output: T
    input_tokens: int | None = None
    output_tokens: int | None = None


class LLMProvider(Provider):
    capability = "llm"

    @abstractmethod
    async def generate_structured(self, request: StructuredRequest[T]) -> StructuredResult[T]: ...

    async def generate(self, request: TextRequest) -> TextResult:
        raise NotSupported("Free-text generation is not supported by this adapter")

    async def stream(self, request: TextRequest) -> AsyncIterator[str]:
        """Default: yields the complete text once. Adapters may override with true streaming."""
        result = await self.generate(request)
        yield result.text

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> CostEstimate:
        a = self._price("input_per_mtok", input_tokens / 1e6)
        b = self._price("output_per_mtok", output_tokens / 1e6)
        if a.amount_usd is None or b.amount_usd is None:
            return CostEstimate(None, "tokens", "pricing not configured")
        return CostEstimate(a.amount_usd + b.amount_usd, "tokens", "model registry pricing")


# ---------------------------------------------------------------- media


@dataclass
class GeneratedMedia:
    path: Path  # local temp file produced by the provider (caller stores it)
    mime_type: str
    provider: str
    model: str
    seed: int | None = None
    is_dev: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ImageRequest:
    prompt: str
    negative_prompt: str
    width: int
    height: int
    seed: int
    reference_images: list[Path] = field(default_factory=list)
    label: str = ""
    style: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class ImageProvider(Provider):
    capability = "image"

    @abstractmethod
    async def generate(self, request: ImageRequest, out_dir: Path) -> GeneratedMedia: ...

    def estimate_cost(self, count: int) -> CostEstimate:
        return self._price("per_image", count)


@dataclass
class VideoRequest:
    prompt: str
    negative_prompt: str
    duration_s: float
    width: int
    height: int
    fps: int
    seed: int
    camera: dict[str, Any] = field(default_factory=dict)
    init_image: Path | None = None  # keyframe / first frame
    reference_images: list[Path] = field(default_factory=list)  # character/consistency references
    label: str = ""
    style: str = ""
    aspect_ratio: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class VideoProvider(Provider):
    capability = "video"

    @abstractmethod
    async def generate(self, request: VideoRequest, out_dir: Path) -> GeneratedMedia: ...

    def estimate_cost(self, seconds: float) -> CostEstimate:
        return self._price("per_second", seconds)


@dataclass
class TTSRequest:
    text: str
    language: str
    voice_id: str | None
    delivery: str = ""
    speed: float = 1.0
    pitch: float | None = None
    emotion: str | None = None
    sample_rate: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SpeechResult:
    media: GeneratedMedia
    # Optional word timings relative to the start of the audio: [{"word", "start", "end"}]
    word_timings: list[dict[str, Any]] | None = None


class TTSProvider(Provider):
    capability = "tts"

    @abstractmethod
    async def synthesize(self, request: TTSRequest, out_dir: Path) -> SpeechResult: ...

    def estimate_cost(self, characters: int) -> CostEstimate:
        return self._price("per_mchar", characters / 1e6)


@dataclass
class MusicRequest:
    prompt: str
    mood: str
    duration_s: float
    seed: int
    extra: dict[str, Any] = field(default_factory=dict)


class MusicProvider(Provider):
    capability = "music"

    @abstractmethod
    async def generate(self, request: MusicRequest, out_dir: Path) -> GeneratedMedia: ...

    def estimate_cost(self, seconds: float) -> CostEstimate:
        return self._price("per_second", seconds)


@dataclass
class SFXRequest:
    description: str
    duration_s: float = 1.0
    seed: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class SFXProvider(Provider):
    capability = "sfx"

    @abstractmethod
    async def generate(self, request: SFXRequest, out_dir: Path) -> GeneratedMedia: ...

    def estimate_cost(self, count: int) -> CostEstimate:
        return self._price("per_effect", count)


# ---------------------------------------------------------------- understanding


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]
    dimensions: int


class EmbeddingProvider(Provider):
    capability = "embedding"

    @abstractmethod
    async def embed(self, texts: list[str]) -> EmbeddingResult: ...


@dataclass
class VisionRequest:
    prompt: str
    images: list[Path]
    max_tokens: int = 1000
    extra: dict[str, Any] = field(default_factory=dict)


class VisionProvider(Provider):
    capability = "vision"

    @abstractmethod
    async def describe(self, request: VisionRequest) -> TextResult: ...


@dataclass
class TranscriptionRequest:
    audio: Path
    language: str | None = None
    word_timestamps: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class TranscriptionResult:
    text: str
    language: str | None = None
    segments: list[dict[str, Any]] = field(default_factory=list)  # [{"start","end","text"}]
    words: list[dict[str, Any]] = field(default_factory=list)  # [{"word","start","end"}]


class TranscriptionProvider(Provider):
    capability = "transcription"

    @abstractmethod
    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult: ...


CAPABILITY_BASES: dict[str, type[Provider]] = {
    "llm": LLMProvider, "image": ImageProvider, "video": VideoProvider, "tts": TTSProvider,
    "music": MusicProvider, "sfx": SFXProvider, "embedding": EmbeddingProvider, "vision": VisionProvider,
    "transcription": TranscriptionProvider,
}
