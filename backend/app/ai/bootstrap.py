"""Synchronize the provider/model registry and system policy with the environment.

Precedence: a setting present in the environment wins (it is re-applied at every
start); settings absent from the environment are managed in the UI/database.

Environment recognised (all optional):
  AI_MODE=cloud|local|hybrid|offline     AI_PROFILE=high_quality|balanced|fast|custom
  AI_FALLBACK=chain|none                 AI_ALLOW_DEV=true|false
  <CAP>_PROVIDER=<provider slug or adapter key>   <CAP>_MODEL=<model name>
      CAP in LLM, IMAGE, VIDEO, TTS, MUSIC, SFX, EMBEDDING, VISION, TRANSCRIPTION
      (legacy PROVIDER_<CAP> is accepted as an alias of <CAP>_PROVIDER)
  ANTHROPIC_API_KEY                      -> registers provider "anthropic"
  OPENAI_API_KEY                         -> registers provider "openai" (OpenAI cloud)
  OLLAMA_BASE_URL                        -> registers provider "ollama"
  OPENAI_COMPAT_BASE_URL (+ OPENAI_COMPAT_API_KEY) -> registers provider "openai-compatible"
  VIDEO_SERVER_URL (+ VIDEO_SERVER_API_KEY)        -> registers provider "video-server"
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.envvars import env
from app.ai.netguard import is_private_endpoint
from app.models.ai import AIModel, AIProvider, Capability, Location, RoutingPolicy
from app.providers import registry

log = logging.getLogger("ai.bootstrap")
CATALOG = json.loads((Path(__file__).parent / "catalog.json").read_text())

ENV_PROVIDERS = [
    # (slug, display, adapter, base_url env, fixed base_url, secret_ref, trigger env)
    ("anthropic", "Anthropic", "anthropic", None, None, "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    ("openai", "OpenAI", "openai_compatible", None, "https://api.openai.com/v1", "OPENAI_API_KEY", "OPENAI_API_KEY"),
    ("ollama", "Ollama", "ollama", "OLLAMA_BASE_URL", None, None, "OLLAMA_BASE_URL"),
    ("openai-compatible", "OpenAI-compatible server", "openai_compatible", "OPENAI_COMPAT_BASE_URL", None,
     "OPENAI_COMPAT_API_KEY", "OPENAI_COMPAT_BASE_URL"),
    ("video-server", "Video server", "http_video", "VIDEO_SERVER_URL", None, "VIDEO_SERVER_API_KEY",
     "VIDEO_SERVER_URL"),
    ("comfyui", "ComfyUI", "comfyui", "COMFYUI_BASE_URL", None, None, "COMFYUI_BASE_URL"),
    ("local-audio", "Local audio server (TTS + transcription)", "openai_compatible", "AUDIO_SERVER_URL", None,
     None, "AUDIO_SERVER_URL"),
]


def classify_location(adapter: str, base_url: str | None) -> Location:
    if adapter == "dev":
        return Location.DEV
    spec = registry.get_spec(adapter)
    if base_url:
        return Location.LOCAL if is_private_endpoint(base_url) else Location.CLOUD
    return Location(spec.default_location) if spec.default_location != "dev" else Location.LOCAL


async def system_policy(session: AsyncSession) -> RoutingPolicy:
    pol = await session.scalar(select(RoutingPolicy).where(RoutingPolicy.project_id.is_(None)))
    if pol is None:
        pol = RoutingPolicy(project_id=None, mode="hybrid", profile="balanced", fallback="chain", allow_dev=True,
                            capabilities={})
        session.add(pol)
        await session.flush()
    return pol


async def ensure_dev(session: AsyncSession) -> AIProvider:
    dev = await session.scalar(select(AIProvider).where(AIProvider.slug == "dev"))
    if dev is None:
        dev = AIProvider(slug="dev", display_name="Development (FFmpeg placeholders)", adapter="dev",
                         adapter_version=1, location=Location.DEV, source="seed", config={})
        session.add(dev)
        await session.flush()
    have = {(m.capability.value, m.model_name) for m in
            (await session.scalars(select(AIModel).where(AIModel.provider_id == dev.id))).all()}
    for cap, cls in registry.get_spec("dev").classes.items():
        if (cap, cls.model) not in have:
            session.add(AIModel(provider_id=dev.id, capability=Capability(cap), model_name=cls.model,
                                display_name=f"Dev {cap} (placeholder, not AI)",
                                description="Development/test placeholder", quality_tier=1, speed_tier=5,
                                priority=1000, source="seed"))
    await session.flush()
    return dev


async def upsert_model(session: AsyncSession, provider: AIProvider, capability: str, model_name: str,
                       source: str, **fields: Any) -> AIModel:
    m = await session.scalar(select(AIModel).where(AIModel.provider_id == provider.id,
                                                   AIModel.capability == Capability(capability),
                                                   AIModel.model_name == model_name))
    if m is None:
        defaults = CATALOG.get("local_defaults", {}).get(capability, {}) if provider.location == Location.LOCAL else {}
        m = AIModel(provider_id=provider.id, capability=Capability(capability), model_name=model_name,
                    display_name=fields.pop("display_name", None) or model_name, source=source,
                    **(defaults | fields))
        session.add(m)
        await session.flush()
    else:
        # Fill facts the provider now reports, but never overwrite a value an admin set.
        if m.context_window is None and fields.get("context_window"):
            m.context_window = fields["context_window"]
        if not m.languages and fields.get("languages"):
            m.languages = fields["languages"]
        if fields.get("config"):
            m.config = fields["config"] | dict(m.config or {})
    return m


async def _env_providers(session: AsyncSession) -> None:
    for slug, display, adapter, url_env, fixed_url, secret_ref, trigger in ENV_PROVIDERS:
        if not env(trigger):
            continue
        base_url = env(url_env) if url_env else fixed_url
        p = await session.scalar(select(AIProvider).where(AIProvider.slug == slug))
        if p is None:
            p = AIProvider(slug=slug, display_name=display, adapter=adapter,
                           adapter_version=registry.latest_version(adapter),
                           location=classify_location(adapter, base_url), base_url=base_url,
                           secret_ref=secret_ref, source="env", config={})
            session.add(p)
            await session.flush()
            for cap, models in CATALOG.get(adapter, {}).items():
                for spec in models:
                    spec = dict(spec)
                    await upsert_model(session, p, cap, spec.pop("model_name"), "seed", **spec)
        else:
            p.base_url, p.secret_ref = base_url, secret_ref
            p.location = classify_location(adapter, base_url)


async def _resolve_provider(session: AsyncSession, ref: str) -> AIProvider | None:
    p = await session.scalar(select(AIProvider).where(AIProvider.slug == ref))
    if p is None:  # allow an adapter key, e.g. LLM_PROVIDER=ollama
        p = await session.scalar(select(AIProvider).where(AIProvider.adapter == ref).order_by(AIProvider.created_at))
    return p


async def ensure_builtin(session: AsyncSession) -> None:
    """In-process local producers that need no server (currently: procedural image animation)."""
    p = await session.scalar(select(AIProvider).where(AIProvider.slug == "image-motion"))
    if p is None:
        p = AIProvider(slug="image-motion", display_name="Image animation (procedural, not AI)", adapter="image_motion",
                       adapter_version=1, location=Location.LOCAL, source="seed", config={})
        session.add(p)
        await session.flush()
        await upsert_model(session, p, "video", "camera-move-1", "seed",
                           display_name="Camera move over keyframe (procedural)",
                           description="Ken Burns-style push/pan/tilt over the AI keyframe. Not AI video.",
                           quality_tier=1, speed_tier=5, priority=900)


async def sync_registry(session: AsyncSession) -> None:
    dev = await ensure_dev(session)
    await ensure_builtin(session)
    await _env_providers(session)
    pol = await system_policy(session)
    for field_name, var in (("mode", "AI_MODE"), ("profile", "AI_PROFILE"), ("fallback", "AI_FALLBACK")):
        if v := env(var):
            setattr(pol, field_name, v.lower())
    if v := env("AI_ALLOW_DEV"):
        pol.allow_dev = v.lower() in ("1", "true", "yes")
    caps = dict(pol.capabilities or {})
    for cap in Capability:
        ref = env(f"{cap.value.upper()}_PROVIDER") or env(f"PROVIDER_{cap.value.upper()}")
        if not ref:
            continue
        provider = dev if ref == "dev" else await _resolve_provider(session, ref)
        if provider is None:
            log.warning("unknown provider in env", extra={"capability": cap.value, "provider": ref})
            continue
        model_name = env(f"{cap.value.upper()}_MODEL")
        if provider.adapter == "dev":
            cls = registry.get_spec("dev").classes.get(cap.value)
            if cls is None:
                continue
            model_name = cls.model
        if not model_name:
            log.warning("missing model in env", extra={"capability": cap.value})
            continue
        model = await upsert_model(session, provider, cap.value, model_name, "env")
        entry = dict(caps.get(cap.value, {}))
        entry |= {"models": [str(model.id)], "source": "env"}
        caps[cap.value] = entry
    pol.capabilities = caps
    await session.flush()
