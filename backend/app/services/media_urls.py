"""Signed, expiring media URLs so <video>/<img> tags can load assets without exposing paths.

The signature binds one asset id; it grants read access to that asset only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt

from app.config import get_settings

TTL = timedelta(hours=6)


def sign(asset_id: uuid.UUID | str | None) -> str | None:
    if asset_id is None:
        return None
    s = get_settings()
    now = datetime.now(UTC)
    # Round expiry to the hour so URLs are stable (cacheable) within that window.
    exp = (now + TTL).replace(minute=0, second=0, microsecond=0)
    token = jwt.encode({"aid": str(asset_id), "exp": exp, "typ": "media"},
                       s.secret_key.get_secret_value(), algorithm="HS256")
    return f"/api/assets/{asset_id}/content?sig={token}"


def verify(asset_id: uuid.UUID, sig: str) -> bool:
    try:
        data = jwt.decode(sig, get_settings().secret_key.get_secret_value(), algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return False
    return data.get("typ") == "media" and data.get("aid") == str(asset_id)
