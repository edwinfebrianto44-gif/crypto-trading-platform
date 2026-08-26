"""
Auth endpoints — register, login, logout, refresh, profile.

Business logic is delegated to AuthService.
Controllers only handle HTTP concerns.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_active_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from app.schemas.common import APIResponse
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register",
    response_model=APIResponse[UserResponse],
    status_code=status.HTTP_201_CREATED,
)
async def register(
    request: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> APIResponse[UserResponse]:
    """Register a new user account."""
    service = AuthService(db)
    user, error = await service.register(request)
    if error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=error,
        )

    return APIResponse(
        success=True,
        data=user,
        message="Registration successful. Please verify your email.",
    )


@router.post(
    "/login",
    response_model=APIResponse[TokenResponse],
)
async def login(
    request: LoginRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
) -> APIResponse[TokenResponse]:
    """Authenticate user and return JWT tokens."""
    service = AuthService(db)
    client_ip = http_request.client.host if http_request.client else None
    user_agent = http_request.headers.get("user-agent")

    tokens, error = await service.login(request, ip_address=client_ip, user_agent=user_agent)
    if error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=error,
        )

    return APIResponse(
        success=True,
        data=tokens,
        message="Login successful",
    )


@router.post("/logout")
async def logout(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[None]:
    """Logout — invalidate all user sessions."""
    service = AuthService(db)
    await service.logout(current_user.id)
    return APIResponse(success=True, message="Logged out successfully")


@router.post(
    "/refresh",
    response_model=APIResponse[TokenResponse],
)
async def refresh_token(
    request: RefreshTokenRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
) -> APIResponse[TokenResponse]:
    """Refresh access token using a valid refresh token (with rotation)."""
    service = AuthService(db)
    client_ip = http_request.client.host if http_request.client else None
    user_agent = http_request.headers.get("user-agent")

    tokens, error = await service.refresh_tokens(
        request.refresh_token, ip_address=client_ip, user_agent=user_agent
    )
    if error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=error,
        )

    return APIResponse(
        success=True,
        data=tokens,
        message="Token refreshed successfully",
    )


@router.get(
    "/me",
    response_model=APIResponse[UserResponse],
)
async def get_me(
    current_user: User = Depends(get_current_active_user),
) -> APIResponse[UserResponse]:
    """Get current user profile."""
    user_response = UserResponse(
        id=str(current_user.id),
        email=current_user.email,
        username=current_user.username,
        role=current_user.role,
        is_active=current_user.is_active,
        is_verified=current_user.is_verified,
        is_2fa_enabled=current_user.is_2fa_enabled,
        email_verified_at=current_user.email_verified_at,
        created_at=current_user.created_at,
    )

    return APIResponse(success=True, data=user_response)

