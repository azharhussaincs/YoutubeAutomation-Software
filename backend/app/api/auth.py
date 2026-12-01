from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser, rate_limit
from app.config import get_settings
from app.models import User
from app.models.enums import UserRole
from app.schemas.api import LoginIn, RegisterIn, TokenOut, UserOut
from app.services.auth import create_access_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Equalize timing for unknown emails so login does not reveal which accounts exist.
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-password")


@router.post("/register", response_model=TokenOut, status_code=201, dependencies=[rate_limit(0.1)])
async def register(body: RegisterIn, session: DB) -> TokenOut:
    if not get_settings().allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled")
    email = body.email.lower()
    if await session.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    first = not await session.scalar(select(User.id).limit(1))
    user = User(email=email, password_hash=hash_password(body.password), display_name=body.display_name,
                role=UserRole.ADMIN if first else UserRole.USER)
    session.add(user)
    await session.commit()
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.post("/login", response_model=TokenOut, dependencies=[rate_limit(0.1)])
async def login(body: LoginIn, session: DB) -> TokenOut:
    user = await session.scalar(select(User).where(func.lower(User.email) == body.email.lower()))
    if user is None:
        verify_password(body.password, _DUMMY_HASH)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    if not verify_password(body.password, user.password_hash) or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> User:
    return user
