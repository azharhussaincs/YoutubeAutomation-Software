"""AI provider / model registry, routing policy, health and generation audit endpoints.

Secrets never leave the server: providers expose only the *name* of their secret
variable and whether it is set.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.ai import hardware
from app.ai.bootstrap import classify_location, system_policy
from app.ai.envvars import env, resolve_secret, valid_secret_ref
from app.ai.gateway import AIGateway, build_provider
from app.ai.health import check_provider, discover
from app.ai.router import (
    FALLBACKS,
    LOCATION_PREFS,
    MODES,
    PROFILES,
    Candidate,
    build_chain,
    candidates,
    effective_location,
    effective_policy,
)
from app.api.deps import DB, CurrentUser, OwnedProject
from app.models import Asset, ScriptLine, ShotTake
from app.models.ai import AIModel, AIProvider, Capability, GenerationRecord, Location, RoutingPolicy
from app.providers import registry
from app.providers.base import EmbeddingProvider, LLMProvider, ProviderError, TextRequest

router = APIRouter(tags=["ai"])
CAPS = [c.value for c in Capability]
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


async def admin(user: CurrentUser) -> Any:
    if user.role.value != "admin":
        raise HTTPException(403, "Administrator access required")
    return user


Admin = Depends(admin)


# ---------------------------------------------------------------- serialization


def provider_out(p: AIProvider) -> dict[str, Any]:
    spec_ok = True
    try:
        spec = registry.get_spec(p.adapter, p.adapter_version)
        caps = sorted(spec.classes)
    except ProviderError:
        spec_ok, caps = False, []
    try:
        secret_set = resolve_secret(p.secret_ref) is not None if p.secret_ref else None
    except ValueError:
        secret_set = False
    return {
        "id": str(p.id), "slug": p.slug, "display_name": p.display_name, "adapter": p.adapter,
        "adapter_version": p.adapter_version, "adapter_available": spec_ok, "capabilities": caps,
        "location": p.location.value, "effective_location": effective_location(p), "base_url": p.base_url,
        "secret_ref": p.secret_ref, "secret_configured": secret_set, "config": p.config, "enabled": p.enabled,
        "source": p.source, "is_dev": p.location == Location.DEV,
        "health": {"status": p.health_status.value, "detail": p.health_detail, "latency_ms": p.health_latency_ms,
                   "checked_at": p.health_checked_at.isoformat() if p.health_checked_at else None},
        "models": [model_out(m) for m in sorted(p.models, key=lambda m: (m.capability.value, m.priority))],
    }


def model_out(m: AIModel) -> dict[str, Any]:
    return {
        "id": str(m.id), "provider_id": str(m.provider_id), "capability": m.capability.value,
        "model_name": m.model_name, "display_name": m.display_name, "description": m.description,
        "enabled": m.enabled, "quality_tier": m.quality_tier, "speed_tier": m.speed_tier, "priority": m.priority,
        "context_window": m.context_window, "max_output_tokens": m.max_output_tokens, "languages": m.languages,
        "modalities": m.modalities, "cost": m.cost, "requirements": m.requirements, "config": m.config,
        "source": m.source,
    }


def policy_out(p: RoutingPolicy | None) -> dict[str, Any]:
    if p is None:
        return {"mode": "inherit", "profile": "inherit", "fallback": "inherit", "allow_dev": None, "capabilities": {}}
    return {"mode": p.mode, "profile": p.profile, "fallback": p.fallback, "allow_dev": p.allow_dev,
            "capabilities": p.capabilities or {}}


def env_locks() -> dict[str, Any]:
    locks = {k: bool(env(v)) for k, v in (("mode", "AI_MODE"), ("profile", "AI_PROFILE"),
                                          ("fallback", "AI_FALLBACK"), ("allow_dev", "AI_ALLOW_DEV"))}
    locks["capabilities"] = [c for c in CAPS if env(f"{c.upper()}_PROVIDER") or env(f"PROVIDER_{c.upper()}")]
    return locks


async def route_preview(session: DB, project_id: uuid.UUID | None) -> dict[str, Any]:
    pol = await effective_policy(session, project_id)
    out: dict[str, Any] = {}
    for cap in CAPS:
        cands = await candidates(session, cap, pol)
        chain = build_chain(cands, pol, cap)
        out[cap] = {"chain": [c.to_dict() for c in chain], "candidates": [c.to_dict() for c in cands],
                    "available": bool(chain), "location_pref": pol.cap(cap).get("location", "any")}
    return {"policy": pol.to_dict(), "capabilities": out}


# ---------------------------------------------------------------- overview & policy


@router.get("/api/ai/overview")
async def overview(session: DB, _: CurrentUser) -> dict[str, Any]:
    providers = (await session.scalars(select(AIProvider).options(selectinload(AIProvider.models))
                                       .order_by(AIProvider.location, AIProvider.slug))).all()
    return {
        "system_policy": policy_out(await system_policy(session)),
        "env_locks": env_locks(),
        "routing": await route_preview(session, None),
        "providers": [provider_out(p) for p in providers],
        "adapters": registry.catalog(),
        "hardware": hardware.detect(),
        "options": {"modes": MODES, "profiles": PROFILES, "fallbacks": FALLBACKS, "locations": LOCATION_PREFS,
                    "capabilities": CAPS},
    }


class CapabilityPolicy(BaseModel):
    models: list[uuid.UUID] = Field(default_factory=list, max_length=10)
    location: Literal["any", "local", "cloud"] = "any"
    fallback: bool = True
    inherit: bool = False


class PolicyIn(BaseModel):
    mode: Literal["inherit", "cloud", "local", "hybrid", "offline"] | None = None
    profile: Literal["inherit", "high_quality", "balanced", "fast", "local", "offline", "custom"] | None = None
    fallback: Literal["inherit", "chain", "none"] | None = None
    allow_dev: bool | None = None
    capabilities: dict[str, CapabilityPolicy] | None = None

    @field_validator("capabilities")
    @classmethod
    def _caps(cls, v: dict[str, CapabilityPolicy] | None) -> dict[str, CapabilityPolicy] | None:
        if v and (bad := set(v) - set(CAPS)):
            raise ValueError(f"unknown capabilities: {sorted(bad)}")
        return v


async def _apply_policy(session: DB, pol: RoutingPolicy, body: PolicyIn, *, system: bool) -> None:
    data = body.model_dump(exclude_unset=True)
    if system and data.get("mode") == "inherit":
        raise HTTPException(422, "The system policy cannot inherit")
    for k in ("mode", "profile", "fallback"):
        if k in data and data[k] is not None:
            setattr(pol, k, data[k])
    if "allow_dev" in data:
        pol.allow_dev = data["allow_dev"]
    if body.capabilities is not None:
        ids = {m for c in body.capabilities.values() for m in c.models}
        found = {r for r in (await session.scalars(select(AIModel.id).where(AIModel.id.in_(ids)))).all()}
        if ids - found:
            raise HTTPException(422, "Unknown model id in capability policy")
        caps = dict(pol.capabilities or {})
        for cap, cp in body.capabilities.items():
            caps[cap] = {"models": [str(m) for m in cp.models], "location": cp.location, "fallback": cp.fallback,
                         "inherit": cp.inherit, "source": "ui"}
        pol.capabilities = caps


@router.put("/api/ai/policy", dependencies=[Admin])
async def update_system_policy(body: PolicyIn, session: DB) -> dict[str, Any]:
    pol = await system_policy(session)
    locks = env_locks()
    for k in ("mode", "profile", "fallback", "allow_dev"):
        if locks[k] and getattr(body, k) is not None and getattr(body, k) != getattr(pol, k):
            raise HTTPException(409, f"'{k}' is set by an environment variable; change it in .env")
    if body.capabilities and (locked := set(body.capabilities) & set(locks["capabilities"])):
        raise HTTPException(409, f"Set by environment variables: {sorted(locked)}")
    await _apply_policy(session, pol, body, system=True)
    await session.commit()
    return {"system_policy": policy_out(pol), "routing": await route_preview(session, None)}


@router.get("/api/ai/hardware")
async def get_hardware(_: CurrentUser) -> dict[str, Any]:
    return hardware.detect(max_age_s=0)


# ---------------------------------------------------------------- providers


class ProviderIn(BaseModel):
    slug: str
    display_name: str = Field(min_length=1, max_length=120)
    adapter: str
    base_url: str | None = Field(None, max_length=500)
    secret_ref: str | None = Field(None, max_length=64)
    location: Literal["auto", "local", "cloud"] = "auto"
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not SLUG.match(v) or v == "dev":
            raise ValueError("slug must be lowercase letters, digits and dashes")
        return v


class ProviderPatch(BaseModel):
    display_name: str | None = Field(None, min_length=1, max_length=120)
    base_url: str | None = Field(None, max_length=500)
    secret_ref: str | None = Field(None, max_length=64)
    location: Literal["auto", "local", "cloud"] | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None


def _validate_provider_fields(adapter: str, base_url: str | None, secret_ref: str | None) -> None:
    try:
        registry.get_spec(adapter)
    except ProviderError as exc:
        raise HTTPException(422, str(exc)) from None
    if adapter == "dev":
        raise HTTPException(422, "The development provider is built in")
    if base_url and not re.match(r"^https?://[^\s/$.?#][^\s]*$", base_url):
        raise HTTPException(422, "base_url must be an http(s) URL")
    if secret_ref and not valid_secret_ref(secret_ref):
        raise HTTPException(422, "secret_ref must be the NAME of an environment variable ending in _API_KEY or "
                                 "_TOKEN (the value stays in the server environment)")


def _location(adapter: str, base_url: str | None, requested: str) -> Location:
    auto = classify_location(adapter, base_url)
    if requested == "local" and auto == Location.CLOUD:
        raise HTTPException(422, "This endpoint is not on a private network; it cannot be registered as local")
    return auto if requested == "auto" else Location(requested)


async def _get_provider(session: DB, pid: uuid.UUID) -> AIProvider:
    p = await session.scalar(select(AIProvider).where(AIProvider.id == pid).options(selectinload(AIProvider.models)))
    if p is None:
        raise HTTPException(404, "Provider not found")
    return p


@router.post("/api/ai/providers", status_code=201, dependencies=[Admin])
async def create_provider(body: ProviderIn, session: DB) -> dict[str, Any]:
    _validate_provider_fields(body.adapter, body.base_url, body.secret_ref)
    if await session.scalar(select(AIProvider.id).where(AIProvider.slug == body.slug)):
        raise HTTPException(409, "A provider with this slug exists")
    spec = registry.get_spec(body.adapter)
    p = AIProvider(slug=body.slug, display_name=body.display_name, adapter=body.adapter, adapter_version=spec.version,
                   base_url=body.base_url or spec.default_base_url, secret_ref=body.secret_ref,
                   location=_location(body.adapter, body.base_url or spec.default_base_url, body.location),
                   config=body.config, enabled=body.enabled, source="ui")
    session.add(p)
    await session.commit()
    return provider_out(await _get_provider(session, p.id))


@router.patch("/api/ai/providers/{provider_id}", dependencies=[Admin])
async def update_provider(provider_id: uuid.UUID, body: ProviderPatch, session: DB) -> dict[str, Any]:
    p = await _get_provider(session, provider_id)
    data = body.model_dump(exclude_unset=True)
    if p.adapter == "dev" and set(data) - {"enabled"}:
        raise HTTPException(422, "Only enabling/disabling is allowed for the development provider")
    base_url = data.get("base_url", p.base_url)
    secret_ref = data.get("secret_ref", p.secret_ref)
    if p.adapter != "dev":
        _validate_provider_fields(p.adapter, base_url, secret_ref)
    for k in ("display_name", "base_url", "secret_ref", "config", "enabled"):
        if k in data:
            setattr(p, k, data[k])
    if p.adapter != "dev" and ("base_url" in data or "location" in data):
        p.location = _location(p.adapter, p.base_url, data.get("location") or "auto")
    await session.commit()
    return provider_out(await _get_provider(session, provider_id))


@router.delete("/api/ai/providers/{provider_id}", status_code=204, dependencies=[Admin])
async def delete_provider(provider_id: uuid.UUID, session: DB) -> None:
    p = await _get_provider(session, provider_id)
    if p.adapter == "dev":
        raise HTTPException(422, "The development provider cannot be deleted (disable it instead)")
    await session.delete(p)  # generation records keep their snapshot; model_id is set NULL
    await session.commit()


@router.post("/api/ai/providers/{provider_id}/test", dependencies=[Admin])
async def test_provider(provider_id: uuid.UUID, session: DB) -> dict[str, Any]:
    p = await _get_provider(session, provider_id)
    res = await check_provider(session, p, await effective_policy(session, None))
    await session.commit()
    return {"status": res.status, "detail": res.detail, "latency_ms": res.latency_ms, "version": res.version}


@router.post("/api/ai/providers/{provider_id}/discover", dependencies=[Admin])
async def discover_models(provider_id: uuid.UUID, session: DB) -> dict[str, Any]:
    p = await _get_provider(session, provider_id)
    try:
        found = await discover(session, p, await effective_policy(session, None))
    except ProviderError as exc:
        raise HTTPException(502 if exc.kind == "unavailable" else 422, str(exc)) from None
    except TimeoutError:
        raise HTTPException(504, "Discovery timed out") from None
    await session.commit()
    return {"found": [{"model_name": d.model_name, "capability": d.capability, "new": new} for d, new in found]}


# ---------------------------------------------------------------- models


class ModelIn(BaseModel):
    capability: Literal["llm", "image", "video", "tts", "music", "sfx", "embedding", "vision", "transcription"]
    model_name: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(None, max_length=200)
    description: str = Field("", max_length=2000)
    enabled: bool = True
    quality_tier: int = Field(3, ge=1, le=5)
    speed_tier: int = Field(3, ge=1, le=5)
    priority: int = Field(100, ge=0, le=10000)
    context_window: int | None = Field(None, ge=1)
    max_output_tokens: int | None = Field(None, ge=1)
    languages: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    cost: dict[str, Any] = Field(default_factory=dict)
    requirements: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)


class ModelPatch(BaseModel):
    display_name: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=2000)
    enabled: bool | None = None
    quality_tier: int | None = Field(None, ge=1, le=5)
    speed_tier: int | None = Field(None, ge=1, le=5)
    priority: int | None = Field(None, ge=0, le=10000)
    context_window: int | None = None
    max_output_tokens: int | None = None
    languages: list[str] | None = None
    modalities: list[str] | None = None
    cost: dict[str, Any] | None = None
    requirements: dict[str, Any] | None = None
    config: dict[str, Any] | None = None


@router.post("/api/ai/providers/{provider_id}/models", status_code=201, dependencies=[Admin])
async def register_model(provider_id: uuid.UUID, body: ModelIn, session: DB) -> dict[str, Any]:
    p = await _get_provider(session, provider_id)
    if body.capability not in registry.get_spec(p.adapter, p.adapter_version).classes:
        raise HTTPException(422, f"Adapter '{p.adapter}' does not support '{body.capability}'")
    if any(m.capability.value == body.capability and m.model_name == body.model_name for m in p.models):
        raise HTTPException(409, "Model already registered")
    m = AIModel(provider_id=p.id, source="ui", **(body.model_dump() | {
        "display_name": body.display_name or body.model_name, "capability": Capability(body.capability)}))
    session.add(m)
    await session.commit()
    return model_out(m)


@router.patch("/api/ai/models/{model_id}", dependencies=[Admin])
async def update_model(model_id: uuid.UUID, body: ModelPatch, session: DB) -> dict[str, Any]:
    m = await session.get(AIModel, model_id)
    if m is None:
        raise HTTPException(404, "Model not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(m, k, v)
    await session.commit()
    return model_out(m)


@router.delete("/api/ai/models/{model_id}", status_code=204, dependencies=[Admin])
async def delete_model(model_id: uuid.UUID, session: DB) -> None:
    m = await session.get(AIModel, model_id)
    if m is None:
        raise HTTPException(404, "Model not found")
    await session.delete(m)
    await session.commit()


@router.post("/api/ai/models/{model_id}/test", dependencies=[Admin])
async def test_model(model_id: uuid.UUID, session: DB) -> dict[str, Any]:
    """Run a tiny real request (LLM: a one-word reply; embedding: one vector). Media models use provider health."""
    m = await session.scalar(select(AIModel).where(AIModel.id == model_id).options(selectinload(AIModel.provider)))
    if m is None:
        raise HTTPException(404, "Model not found")
    pol = await effective_policy(session, None)
    c = Candidate(model=m, provider=m.provider, location=effective_location(m.provider))
    if pol.offline and c.location == "cloud":
        raise HTTPException(409, "Offline mode: external requests are disabled")
    try:
        inst = build_provider(c, m.capability.value)
        if isinstance(inst, LLMProvider):
            r = await asyncio.wait_for(inst.generate(TextRequest(prompt="Reply with the single word: ready",
                                                                 max_tokens=400)), 120)
            return {"ok": True, "output": r.text.strip()[:200], "model_version": inst.model_version()}
        if isinstance(inst, EmbeddingProvider):
            r = await asyncio.wait_for(inst.embed(["test"]), 60)
            return {"ok": True, "output": f"{r.dimensions}-dimensional vector", "model_version": inst.model_version()}
        h = await asyncio.wait_for(inst.health_check(), 30)
        return {"ok": h.status == "online", "output": h.detail}
    except ProviderError as exc:
        return {"ok": False, "error": str(exc)[:500], "kind": exc.kind}
    except TimeoutError:
        return {"ok": False, "error": "timed out", "kind": "unavailable"}


# ---------------------------------------------------------------- projects: policy override & audit


@router.get("/api/projects/{project_id}/ai")
async def project_ai(project: OwnedProject, session: DB) -> dict[str, Any]:
    pol = await session.scalar(select(RoutingPolicy).where(RoutingPolicy.project_id == project.id))
    return {"policy": policy_out(pol), "routing": await route_preview(session, project.id)}


@router.put("/api/projects/{project_id}/ai")
async def set_project_ai(body: PolicyIn, project: OwnedProject, session: DB) -> dict[str, Any]:
    pol = await session.scalar(select(RoutingPolicy).where(RoutingPolicy.project_id == project.id))
    if pol is None:
        pol = RoutingPolicy(project_id=project.id, mode="inherit", profile="inherit", fallback="inherit",
                            capabilities={})
        session.add(pol)
    await _apply_policy(session, pol, body, system=False)
    await session.commit()
    return {"policy": policy_out(pol), "routing": await route_preview(session, project.id)}


def record_out(r: GenerationRecord) -> dict[str, Any]:
    return {
        "id": str(r.id), "capability": r.capability, "task": r.task, "target_type": r.target_type,
        "target_id": str(r.target_id) if r.target_id else None, "provider": r.provider_slug, "adapter": r.adapter,
        "adapter_version": r.adapter_version, "model": r.model_name, "model_version": r.model_version,
        "location": r.location, "is_dev": r.is_dev, "legacy": r.legacy, "created_at": r.created_at.isoformat(),
        "seed": r.seed, "parameters": r.parameters, "prompt": r.prompt[:4000], "system_prompt": r.system_prompt[:2000],
        "prompt_hash": r.prompt_hash, "config_hash": r.config_hash, "output": r.output, "attempts": r.attempts,
        "routing": r.routing, "usage": r.usage,
    }


@router.get("/api/projects/{project_id}/shots/{shot_id}/generations")
async def shot_generations(shot_id: uuid.UUID, project: OwnedProject, session: DB) -> list[dict[str, Any]]:
    line_ids = (await session.scalars(select(ScriptLine.id).where(ScriptLine.shot_id == shot_id,
                                                                  ScriptLine.project_id == project.id))).all()
    asset_ids = [a for t in (await session.scalars(select(ShotTake).where(ShotTake.shot_id == shot_id))).all()
                 for a in (t.keyframe_asset_id, t.clip_asset_id) if a]
    gen_ids = (await session.scalars(select(Asset.generation_id).where(Asset.id.in_(asset_ids),
                                                                       Asset.generation_id.is_not(None)))).all()
    recs = (await session.scalars(select(GenerationRecord).where(
        GenerationRecord.project_id == project.id,
        or_(GenerationRecord.target_id.in_([shot_id, *line_ids]), GenerationRecord.id.in_(gen_ids)))
        .order_by(GenerationRecord.created_at.desc()).limit(200))).all()
    return [record_out(r) for r in recs]


@router.get("/api/projects/{project_id}/generations")
async def project_generations(project: OwnedProject, session: DB, capability: str | None = None,
                              limit: int = 100) -> list[dict[str, Any]]:
    q = select(GenerationRecord).where(GenerationRecord.project_id == project.id)
    if capability:
        q = q.where(GenerationRecord.capability == capability)
    recs = (await session.scalars(q.order_by(GenerationRecord.created_at.desc()).limit(min(limit, 1000)))).all()
    return [record_out(r) for r in recs]


@router.get("/api/projects/{project_id}/ai/route")
async def explain_route(project: OwnedProject, session: DB, capability: str, task: str = "") -> dict[str, Any]:
    ai = await AIGateway.create(session, project_id=project.id)
    chain = await ai.chain(capability, task)
    return {"chain": [c.to_dict() for c in chain], "policy": ai.policy.to_dict()}
