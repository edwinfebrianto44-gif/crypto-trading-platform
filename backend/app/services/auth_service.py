"""
Auth Service — Manages user authentication, registration, token issuance, and password security.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.user import User, UserSession
from app.repositories.repositories import UserRepository, UserSessionRepository
from app.schemas.auth import (
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)

settings = get_settings()
logger = get_logger("auth_service")


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.user_repo = UserRepository(db)
        self.session_repo = UserSessionRepository(db)

    async def register(self, data: RegisterRequest) -> tuple[UserResponse | None, str | None]:
        """Register a new user account."""
        if await self.user_repo.get_by_email(data.email):
            return None, "Email already registered"

        if await self.user_repo.get_by_username(data.username):
            return None, "Username already taken"

        user = await self.user_repo.create(
            email=data.email.lower(),
            username=data.username,
            password_hash=hash_password(data.password),
            role="USER",
            is_active=True,
            is_verified=False,
        )

        logger.info("User registered successfully", user_id=str(user.id), email=user.email)
        return self._to_user_response(user), None

    async def login(
        self, data: LoginRequest, ip_address: str | None = None, user_agent: str | None = None
    ) -> tuple[TokenResponse | None, str | None]:
        """Authenticate user and issue JWT tokens."""
        user = await self.user_repo.get_by_email(data.email)
        if not user or not verify_password(data.password, user.password_hash):
            logger.warning("Failed login attempt", email=data.email, ip_address=ip_address)
            return None, "Invalid email or password"

        if not user.is_active:
            return None, "Account is disabled"

        # Generate tokens
        access_token = create_access_token(
            subject=str(user.id),
            extra_claims={"role": user.role, "email": user.email},
        )
        refresh_token = create_refresh_token(subject=str(user.id))

        # Store session
        await self.session_repo.create(
            user_id=user.id,
            refresh_token_hash=hash_token(refresh_token),
            ip_address=ip_address,
            user_agent=user_agent,
            expires_at=datetime.now(UTC) + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS),
        )

        logger.info("User logged in successfully", user_id=str(user.id), email=user.email)
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type="bearer",
            expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        ), None

    async def refresh_tokens(
        self, refresh_token: str, ip_address: str | None = None, user_agent: str | None = None
    ) -> tuple[TokenResponse | None, str | None]:
        """Rotate refresh token and issue new token pair."""
        try:
            payload = decode_token(refresh_token)
            if payload.get("type") != "refresh":
                return None, "Invalid token type"
        except Exception:
            return None, "Invalid or expired refresh token"

        token_hash = hash_token(refresh_token)
        session = await self.session_repo.get_valid_session(token_hash)
        if not session:
            return None, "Session not found or expired"

        user = await self.user_repo.get_by_id(session.user_id)
        if not user or not user.is_active:
            return None, "User not found or disabled"

        # Invalidate old session
        await self.session_repo.delete(session.id)

        # Issue new token pair (rotation)
        new_access_token = create_access_token(
            subject=str(user.id),
            extra_claims={"role": user.role, "email": user.email},
        )
        new_refresh_token = create_refresh_token(subject=str(user.id))

        await self.session_repo.create(
            user_id=user.id,
            refresh_token_hash=hash_token(new_refresh_token),
            ip_address=ip_address,
            user_agent=user_agent,
            expires_at=datetime.now(UTC) + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS),
        )

        return TokenResponse(
            access_token=new_access_token,
            refresh_token=new_refresh_token,
            token_type="bearer",
            expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        ), None

    async def logout(self, user_id: uuid.UUID) -> None:
        """Invalidate all active sessions for user."""
        count = await self.session_repo.delete_all_for_user(user_id)
        logger.info("User logged out", user_id=str(user_id), sessions_cleared=count)

    def _to_user_response(self, user: User) -> UserResponse:
        return UserResponse(
            id=str(user.id),
            email=user.email,
            username=user.username,
            role=user.role,
            is_active=user.is_active,
            is_verified=user.is_verified,
            is_2fa_enabled=user.is_2fa_enabled,
            email_verified_at=user.email_verified_at,
            created_at=user.created_at,
        )
