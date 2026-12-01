"""Environment lookup for provider settings and secrets (os.environ, then .env files).

Secrets are referenced by variable *name*. Only names matching the allowed pattern
can be used as provider secrets, so a provider endpoint can never be pointed at
server secrets such as SECRET_KEY or DATABASE_URL.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values
from pydantic import SecretStr

SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,60}_(API_KEY|TOKEN)$")
DENY = {"SECRET_KEY", "DATABASE_URL"}


@lru_cache
def _dotenv() -> dict[str, str]:
    out: dict[str, str] = {}
    if os.environ.get("ENVIRONMENT") == "test":  # tests are hermetic: only explicit os.environ counts
        return out
    for f in (Path("../.env"), Path(".env")):  # later files win, like pydantic-settings
        if f.exists():
            out |= {k: v for k, v in dotenv_values(f).items() if v is not None}
    return out


def env(name: str) -> str | None:
    v = os.environ.get(name)
    if v is None:
        v = _dotenv().get(name)
    v = (v or "").strip()
    return v or None


def valid_secret_ref(name: str | None) -> bool:
    return bool(name) and name not in DENY and bool(SECRET_NAME.match(name or ""))


def resolve_secret(name: str | None) -> SecretStr | None:
    if not name:
        return None
    if not valid_secret_ref(name):
        raise ValueError(f"'{name}' is not an allowed secret reference (must end in _API_KEY or _TOKEN)")
    v = env(name)
    return SecretStr(v) if v else None


def reload() -> None:
    _dotenv.cache_clear()
