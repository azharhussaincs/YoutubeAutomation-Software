"""Model routing: which model(s) serve a capability for a task, under the effective policy.

Policy = system policy, overridden field-by-field by the project policy, except that
system-wide OFFLINE can never be loosened by a project.

Modes:    cloud | local | hybrid | offline
Profiles: high_quality | balanced | fast | local | offline | custom
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.hardware import check_requirements, detect
from app.ai.netguard import is_private_endpoint
from app.models.ai import AIModel, AIProvider, HealthStatus, Location, RoutingPolicy
from app.providers import registry
from app.providers.base import ProviderError

MODES = ("cloud", "local", "hybrid", "offline")
PROFILES = ("high_quality", "balanced", "fast", "local", "offline", "custom")
FALLBACKS = ("chain", "none")
LOCATION_PREFS = ("any", "local", "cloud")

# What each pipeline task values when the profile is "balanced".
TASK_HINTS: dict[str, str] = {
    "brief": "quality", "outline": "quality", "chapter": "quality",
    "translate": "balanced", "metadata": "fast",
}
# Provider errors that justify trying the next model in the chain. Content-level
# failures (refusal, invalid output) do NOT fall back: another model would change the result.
FALLBACK_KINDS = {"unavailable", "auth", "configuration", "rate_limited"}


@dataclass
class EffectivePolicy:
    mode: str
    profile: str
    fallback: str
    allow_dev: bool
    capabilities: dict[str, dict[str, Any]]
    system_offline: bool
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def offline(self) -> bool:
        return self.mode == "offline"

    def cap(self, capability: str) -> dict[str, Any]:
        return self.capabilities.get(capability, {})

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "profile": self.profile, "fallback": self.fallback, "allow_dev": self.allow_dev,
                "capabilities": self.capabilities, "system_offline": self.system_offline, "sources": self.sources}


async def effective_policy(session: AsyncSession, project_id: uuid.UUID | None) -> EffectivePolicy:
    sys_pol = await session.scalar(select(RoutingPolicy).where(RoutingPolicy.project_id.is_(None)))
    proj = None
    if project_id:
        proj = await session.scalar(select(RoutingPolicy).where(RoutingPolicy.project_id == project_id))
    base = {"mode": "hybrid", "profile": "balanced", "fallback": "chain", "allow_dev": True}
    sources = {k: "default" for k in base}
    for pol, src in ((sys_pol, "system"), (proj, "project")):
        if pol is None:
            continue
        for k in ("mode", "profile", "fallback"):
            v = getattr(pol, k)
            if v and v != "inherit":
                base[k], sources[k] = v, src
        if pol.allow_dev is not None:
            base["allow_dev"], sources["allow_dev"] = pol.allow_dev, src
    caps: dict[str, dict[str, Any]] = {}
    for pol in (sys_pol, proj):
        for c, v in ((pol.capabilities if pol else None) or {}).items():
            caps[c] = (caps.get(c, {}) | v) if v.get("inherit") is not True else caps.get(c, {})
    system_offline = bool(sys_pol and sys_pol.mode == "offline")
    profile = base["profile"]
    mode = base["mode"]
    if profile == "offline":
        mode = "offline"
    elif profile == "local" and mode != "offline":
        mode = "local"
    if system_offline:
        mode, sources["mode"] = "offline", "system"
    return EffectivePolicy(mode=mode, profile=profile, fallback=base["fallback"], allow_dev=bool(base["allow_dev"]),
                           capabilities=caps, system_offline=system_offline, sources=sources)


@dataclass
class Candidate:
    model: AIModel
    provider: AIProvider
    location: str  # effective: local | cloud | dev
    eligible: bool = True
    reasons: list[str] = field(default_factory=list)
    pinned_rank: int | None = None
    score: tuple = ()

    @property
    def key(self) -> str:
        return f"{self.provider.slug}/{self.model.model_name}"

    def to_dict(self) -> dict[str, Any]:
        return {"model_id": str(self.model.id), "provider": self.provider.slug, "model": self.model.model_name,
                "display_name": self.model.display_name, "location": self.location, "eligible": self.eligible,
                "reasons": self.reasons, "pinned": self.pinned_rank is not None}


def effective_location(p: AIProvider) -> str:
    if p.location == Location.DEV:
        return "dev"
    if p.location == Location.LOCAL and not is_private_endpoint(p.base_url):
        return "cloud"  # declared local but the endpoint is external: treat as cloud (safety)
    return p.location.value


def _recent(ts: datetime | None, seconds: float) -> bool:
    return ts is not None and datetime.now(UTC) - ts < timedelta(seconds=seconds)


def _score(c: Candidate, mode_pref: str, location_pref: str) -> tuple:
    m = c.model
    cost = m.cost or {}
    price = float(cost.get("output_per_mtok") or cost.get("per_image") or cost.get("per_second") or 0)
    dev_last = 1 if c.location == "dev" else 0
    loc_bias = 0 if location_pref == "any" else (0 if c.location == location_pref else 1)
    if mode_pref == "quality":
        return (dev_last, loc_bias, -m.quality_tier, m.priority, -m.speed_tier)
    if mode_pref == "fast":
        return (dev_last, loc_bias, -m.speed_tier, price, m.priority, -m.quality_tier)
    # balanced: quality + speed, mild cost penalty, prefer local on ties
    return (dev_last, loc_bias, -(m.quality_tier + m.speed_tier) + min(price, 20) / 10,
            0 if c.location == "local" else 1, m.priority)


async def candidates(
    session: AsyncSession, capability: str, policy: EffectivePolicy, *, task: str = "",
    language: str | None = None, min_context: int | None = None,
) -> list[Candidate]:
    rows = (await session.scalars(
        select(AIModel).where(AIModel.capability == capability).options(selectinload(AIModel.provider))
    )).all()
    cap_pol = policy.cap(capability)
    pinned = [str(x) for x in cap_pol.get("models", [])]
    loc_pref = cap_pol.get("location", "any") if policy.mode == "hybrid" else "any"
    hw = detect()
    out: list[Candidate] = []
    for m in rows:
        p = m.provider
        c = Candidate(model=m, provider=p, location=effective_location(p))
        r = c.reasons
        if not p.enabled:
            r.append("provider disabled")
        if not m.enabled:
            r.append("model disabled")
        try:
            registry.adapter_class(p.adapter, p.adapter_version, capability)
        except ProviderError as exc:
            r.append(str(exc))
        if c.location == "dev" and not policy.allow_dev:
            r.append("development providers are disabled")
        if policy.mode in ("offline", "local") and c.location == "cloud":
            r.append(f"{policy.mode} mode: cloud providers not allowed")
        if policy.mode == "cloud" and c.location == "local":
            r.append("cloud mode: local providers not used")
        if policy.mode == "hybrid" and loc_pref in ("local", "cloud") and c.location not in (loc_pref, "dev"):
            r.append(f"capability set to {loc_pref} only")
        if p.health_status in (HealthStatus.AUTH_ERROR, HealthStatus.CONFIGURATION_ERROR) and \
                _recent(p.health_checked_at, 600):
            r.append(f"provider health: {p.health_status.value}")
        elif p.health_status == HealthStatus.OFFLINE and _recent(p.health_checked_at, 60):
            r.append("provider offline (last check)")
        if language and m.languages and language not in m.languages:
            r.append(f"language {language} not supported")
        if min_context and m.context_window and m.context_window < min_context:
            r.append(f"context window {m.context_window} < {min_context}")
        if c.location == "local" and is_private_endpoint(p.base_url) and \
                p.config.get("same_host", _is_loopback(p.base_url)):
            if why := check_requirements(m.requirements or {}, hw):
                r.append(f"hardware: {why}")
        c.eligible = not r
        if str(m.id) in pinned:
            c.pinned_rank = pinned.index(str(m.id))
        hint = {"high_quality": "quality", "fast": "fast"}.get(policy.profile) or TASK_HINTS.get(task, "balanced")
        c.score = _score(c, hint, loc_pref)
        out.append(c)
    out.sort(key=lambda c: (0 if c.pinned_rank is not None else 1, c.pinned_rank or 0, c.score))
    return out


def _is_loopback(url: str | None) -> bool:
    if not url:
        return True
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def build_chain(cands: list[Candidate], policy: EffectivePolicy, capability: str) -> list[Candidate]:
    """Ordered models to try. Pinned models define the chain exactly; otherwise the ranked list,
    restricted to the primary's location class so fallback never silently crosses local<->cloud."""
    eligible = [c for c in cands if c.eligible]
    if not eligible:
        return []
    cap_pol = policy.cap(capability)
    fallback = cap_pol.get("fallback", policy.fallback != "none")
    pinned = [c for c in eligible if c.pinned_rank is not None]
    if cap_pol.get("models"):
        # The user pinned specific models: use exactly those (never silently substitute others).
        chain = pinned
    elif policy.profile == "custom":
        chain = []
    else:
        primary = eligible[0]
        chain = [c for c in eligible if c.location == primary.location]
    return chain if fallback else chain[:1]


class NoModelAvailable(ProviderError):
    def __init__(self, capability: str, policy: EffectivePolicy, cands: list[Candidate]):
        details = "; ".join(f"{c.key}: {', '.join(c.reasons)}" for c in cands[:8] if c.reasons) or "no models registered"
        mode = "OFFLINE MODE - " if policy.offline else ""
        super().__init__(f"{mode}No usable {capability} model under the current policy "
                         f"(mode={policy.mode}, profile={policy.profile}). {details}",
                         retryable=False, kind="configuration")
        self.capability = capability
