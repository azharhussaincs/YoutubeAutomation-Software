"""Catalog endpoints: languages, styles, formats, render profiles, providers."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter

from app.ai.gateway import AIGateway
from app.ai.router import NoModelAvailable
from app.api.deps import DB, CurrentUser
from app.languages.registry import list_languages
from app.styles.registry import ASPECT_RATIOS, list_profiles, list_styles

router = APIRouter(prefix="/api/meta", tags=["meta"])


@router.get("/catalog")
async def catalog(_: CurrentUser) -> dict[str, Any]:
    return {
        "languages": [asdict(l) for l in list_languages()],
        "styles": [{"slug": s.slug, "name": s.name, "description": s.description} for s in list_styles()],
        "aspect_ratios": [{"value": k, "label": v} for k, v in ASPECT_RATIOS.items()],
        "render_profiles": [p.to_dict() for p in list_profiles()],
        "durations": [30, 60, 180, 300, 600, 1200, 1800, 3600],
    }


@router.get("/providers")
async def providers(_: CurrentUser, session: DB) -> dict[str, Any]:
    """Which model serves each capability under the system policy (names only - never credentials)."""
    ai = await AIGateway.create(session)
    out: dict[str, Any] = {"_policy": {"mode": ai.policy.mode, "profile": ai.policy.profile}}
    for cap in ("llm", "image", "video", "tts", "music", "sfx", "embedding", "vision", "transcription"):
        try:
            c = await ai.primary(cap)
            caps = await ai.capabilities(cap)
            out[cap] = {"name": c.provider.slug, "model": c.model.model_name, "location": c.location,
                        "is_dev": c.location == "dev", "voices": caps.voices, "notes": caps.notes, "available": True}
        except NoModelAvailable as exc:
            out[cap] = {"name": None, "available": False, "error": str(exc)[:300]}
    return out
