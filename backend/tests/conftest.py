from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="studio-test-"))
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://studio:studio@localhost:5433/studio_test")
os.environ["STORAGE_PATH"] = str(_TMP / "storage")
os.environ["WORK_PATH"] = str(_TMP / "work")
os.environ["ENVIRONMENT"] = "test"
os.environ["SECRET_KEY"] = "test-secret-key-for-unit-tests-only-0123456789"
# Routing starts unpinned: the seeded development provider is the only registered provider.
for k in list(os.environ):
    if k.endswith(("_PROVIDER", "_MODEL")) or k.startswith(("PROVIDER_", "AI_")) or k in (
            "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OLLAMA_BASE_URL", "OPENAI_COMPAT_BASE_URL", "VIDEO_SERVER_URL"):
        del os.environ[k]
os.environ["WORKER_HEARTBEAT_SECONDS"] = "1"
os.environ["RATE_LIMIT_PER_MINUTE"] = "100000"

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import dispose_engine, get_engine, session_factory  # noqa: E402
from app.models import Base  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]


def _migrate() -> None:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    cfg.set_main_option("sqlalchemy.url", get_settings().database_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    _migrate()
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


async def _seed_registry() -> None:
    from app.ai.bootstrap import sync_registry
    from app.ai.gateway import _INSTANCES

    _INSTANCES.clear()
    async with session_factory()() as s:
        await sync_registry(s)
        await s.commit()


@pytest_asyncio.fixture(autouse=True)
async def clean_db(migrated_db):
    await _seed_registry()
    yield
    engine = get_engine()
    tables = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _dispose():
    yield
    await dispose_engine()


@pytest_asyncio.fixture
async def session():
    async with session_factory()() as s:
        yield s


@pytest_asyncio.fixture
async def client():
    from app.main import create_app

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def auth_client(client):
    r = await client.post("/api/auth/register", json={"email": "creator@example.com", "password": "s3cure-Passw0rd",
                                                      "display_name": "Creator"})
    assert r.status_code == 201, r.text
    client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return client


@pytest_asyncio.fixture
async def user(session):
    from app.models import User
    from app.services.auth import hash_password

    u = User(email="owner@example.com", password_hash=hash_password("pw-123456789"), display_name="Owner")
    session.add(u)
    await session.commit()
    return u
