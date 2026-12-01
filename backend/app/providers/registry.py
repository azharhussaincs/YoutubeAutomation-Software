"""Adapter registry: adapter key + version -> implementation classes per capability.

Adding a provider = write adapter classes + add one `AdapterSpec` here. Nothing in
the pipeline changes. Providers (DB rows) reference an adapter key and version, so
old records keep pointing at the adapter version that produced them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.providers import anthropic_llm, comfyui, dev, http_video, motion, ollama, openai_compat
from app.providers.base import AdapterContext, Provider, ProviderError


@dataclass(frozen=True)
class AdapterSpec:
    key: str
    version: int
    display_name: str
    description: str
    classes: dict[str, type[Provider]]
    default_location: str  # local | cloud | dev
    default_base_url: str | None = None
    secret: str = "none"  # none | optional | required
    discovery: bool = False
    config_keys: tuple[str, ...] = field(default_factory=tuple)  # documented provider config keys


_SPECS = [
    AdapterSpec("dev", 1, "Development / Test",
                "FFmpeg placeholders for every media capability and a templated planner. Not AI.",
                {"llm": dev.DevLLM, "image": dev.DevImage, "video": dev.DevVideo, "tts": dev.DevTTS,
                 "music": dev.DevMusic, "sfx": dev.DevSFX}, "dev"),
    AdapterSpec("anthropic", 1, "Anthropic", "Claude models via the Anthropic API.",
                {"llm": anthropic_llm.AnthropicLLM}, "cloud", None, "required", True),
    AdapterSpec("ollama", 1, "Ollama", "Local models served by Ollama (native API).",
                {"llm": ollama.OllamaLLM, "embedding": ollama.OllamaEmbedding}, "local",
                ollama.DEFAULT_URL, "optional", True, ("headers",)),
    AdapterSpec("openai_compatible", 1, "OpenAI-compatible",
                "Any server speaking the OpenAI REST protocol: OpenAI, vLLM, llama.cpp, LocalAI, LM Studio, "
                "Kokoro/openedai-speech, whisper servers…",
                {"llm": openai_compat.OpenAICompatLLM, "image": openai_compat.OpenAICompatImage,
                 "tts": openai_compat.OpenAICompatTTS, "embedding": openai_compat.OpenAICompatEmbedding,
                 "transcription": openai_compat.OpenAICompatTranscription},
                "local", "http://localhost:8000/v1", "optional", True,
                ("structured_mode", "headers", "model_capability_hints")),
    AdapterSpec("http_video", 1, "HTTP video server (Studio Video Protocol v1)",
                "Custom/local video inference servers or wrappers around cloud video APIs.",
                {"video": http_video.HTTPVideo}, "local", None, "optional", True,
                ("poll_seconds", "max_wait_seconds", "headers")),
]

_SPECS += [
    AdapterSpec("comfyui", 1, "ComfyUI",
                "Local/self-hosted ComfyUI: Stable-Diffusion-style checkpoints (txt2img, img2img, LoRA, IP-Adapter "
                "references) and any image or video model through an API-format workflow.",
                {"image": comfyui.ComfyImage, "video": comfyui.ComfyVideo}, "local", comfyui.DEFAULT_URL, "optional",
                True, ("poll_seconds", "max_wait_seconds", "headers")),
    AdapterSpec("image_motion", 1, "Image animation (procedural)",
                "Camera moves over the AI keyframe via FFmpeg. Deterministic and local; NOT AI video.",
                {"video": motion.ImageMotion}, "local"),
]

ADAPTERS: dict[tuple[str, int], AdapterSpec] = {(s.key, s.version): s for s in _SPECS}
# When an adapter version is retired, map it to its successor here so old provider rows keep working.
COMPAT: dict[tuple[str, int], tuple[str, int]] = {}


def latest_version(key: str) -> int:
    versions = [v for (k, v) in ADAPTERS if k == key]
    if not versions:
        raise ProviderError(f"Unknown adapter '{key}'", retryable=False, kind="configuration")
    return max(versions)


def get_spec(key: str, version: int | None = None) -> AdapterSpec:
    ref = (key, version if version is not None else latest_version(key))
    ref = COMPAT.get(ref, ref)
    try:
        return ADAPTERS[ref]
    except KeyError:
        raise ProviderError(f"Adapter {key} v{version} is not available", retryable=False,
                            kind="configuration") from None


def adapter_class(key: str, version: int, capability: str) -> type[Provider]:
    spec = get_spec(key, version)
    cls = spec.classes.get(capability)
    if cls is None:
        raise ProviderError(f"Adapter '{key}' does not support capability '{capability}'", retryable=False,
                            kind="configuration")
    return cls


def build(key: str, version: int, capability: str, ctx: AdapterContext) -> Provider:
    return adapter_class(key, version, capability)(ctx)


def catalog() -> list[dict]:
    return [{"key": s.key, "version": s.version, "display_name": s.display_name, "description": s.description,
             "capabilities": sorted(s.classes), "default_location": s.default_location,
             "default_base_url": s.default_base_url, "secret": s.secret, "discovery": s.discovery,
             "config_keys": list(s.config_keys)} for s in _SPECS if s.key != "dev"]
