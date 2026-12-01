"""Provider health checks and model discovery."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.bootstrap import upsert_model
from app.ai.gateway import build_provider
from app.ai.router import Candidate, EffectivePolicy, effective_location
from app.models.ai import AIModel, AIProvider, HealthStatus
from app.providers import registry
from app.providers.base import DiscoveredModel, HealthResult, ProviderError

HEALTH_TIMEOUT_S = 15.0


async def _instance(session: AsyncSession, provider: AIProvider):  # type: ignore[no-untyped-def]
    model = await session.scalar(select(AIModel).where(AIModel.provider_id == provider.id)
                                 .order_by(AIModel.enabled.desc(), AIModel.priority))
    caps = sorted(registry.get_spec(provider.adapter, provider.adapter_version).classes)
    if model is None:
        # No model registered yet: build a model-less instance for health/discovery.
        model = AIModel(id=None, provider_id=provider.id, capability=caps[0], model_name="", display_name="",
                        config={}, cost={})
    cap = model.capability.value if hasattr(model.capability, "value") else str(model.capability)
    return build_provider(Candidate(model=model, provider=provider, location=effective_location(provider)), cap)


async def check_provider(session: AsyncSession, provider: AIProvider, policy: EffectivePolicy | None = None) -> HealthResult:
    if policy is not None and policy.offline and effective_location(provider) == "cloud":
        res = HealthResult("unknown", "not checked: offline mode blocks external requests")
    else:
        try:
            inst = await _instance(session, provider)
            res = await asyncio.wait_for(inst.health_check(), HEALTH_TIMEOUT_S)
        except TimeoutError:
            res = HealthResult("offline", f"health check timed out after {HEALTH_TIMEOUT_S:.0f}s")
        except ProviderError as exc:
            res = HealthResult({"auth": "auth_error", "configuration": "configuration_error"}.get(exc.kind, "unknown"),
                               str(exc)[:300])
    provider.health_status = HealthStatus(res.status)
    provider.health_detail = res.detail[:2000]
    provider.health_latency_ms = res.latency_ms
    provider.health_checked_at = datetime.now(UTC)
    await session.flush()
    return res


async def discover(session: AsyncSession, provider: AIProvider, policy: EffectivePolicy | None = None
                   ) -> list[tuple[DiscoveredModel, bool]]:
    """Register models the provider reports. Returns (model, newly_added)."""
    if policy is not None and policy.offline and effective_location(provider) == "cloud":
        raise ProviderError("Offline mode: discovery of cloud providers is disabled", retryable=False,
                            kind="configuration")
    inst = await _instance(session, provider)
    found = await asyncio.wait_for(inst.discover_models(), 30)
    supported = set(registry.get_spec(provider.adapter, provider.adapter_version).classes)
    out = []
    for d in found:
        if d.capability not in supported:
            continue
        existing = await session.scalar(select(AIModel.id).where(
            AIModel.provider_id == provider.id, AIModel.capability == d.capability, AIModel.model_name == d.model_name))
        await upsert_model(session, provider, d.capability, d.model_name, "discovered",
                               display_name=d.display_name or d.model_name, context_window=d.context_window,
                               description=", ".join(f"{k}: {v}" for k, v in d.details.items() if v),
                               **({"languages": d.languages} if d.languages else {}),
                               **({"config": d.config} if d.config else {}))
        out.append((d, existing is None))
    return out


async def refresh_all(session: AsyncSession, policy: EffectivePolicy | None) -> int:
    providers = (await session.scalars(select(AIProvider).where(AIProvider.enabled.is_(True)))).all()
    for p in providers:
        await check_provider(session, p, policy)
    return len(providers)
