from __future__ import annotations

import time
import uuid
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import session_factory
from app.models import Project, User
from app.services.auth import decode_access_token

bearer = HTTPBearer(auto_error=False)


async def db() -> AsyncIterator[AsyncSession]:
    async with session_factory()() as session:
        yield session


DB = Annotated[AsyncSession, Depends(db)]


async def current_user(
    session: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> User:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        user_id = decode_access_token(creds.credentials)
    except (jwt.InvalidTokenError, ValueError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"}) from None
    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Account not found or disabled")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def owned_project(project_id: uuid.UUID, session: DB, user: CurrentUser) -> Project:
    project = await session.get(Project, project_id)
    # 404 for both missing and foreign projects: do not leak existence.
    if project is None or (project.owner_id != user.id and user.role.value != "admin"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


OwnedProject = Annotated[Project, Depends(owned_project)]


class RateLimiter:
    """In-process sliding-window limiter keyed by user/IP.

    Suitable for a single API process; swap for a Redis-backed limiter when
    running several API replicas.
    """

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window: float = 60.0) -> None:
        now = time.monotonic()
        q = self.hits[key]
        while q and q[0] <= now - window:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Rate limit exceeded",
                                headers={"Retry-After": str(int(window - (now - q[0])) + 1)})
        q.append(now)


limiter = RateLimiter()


def rate_limit(scale: float = 1.0):
    async def dep(request: Request) -> None:
        auth = request.headers.get("authorization", "")
        key = auth[-24:] if auth else (request.client.host if request.client else "anon")
        limiter.check(f"{request.url.path.split('/')[2] if request.url.path.count('/') > 1 else ''}:{key}",
                      max(1, int(get_settings().rate_limit_per_minute * scale)))

    return Depends(dep)
