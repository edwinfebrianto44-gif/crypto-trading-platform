"""
Exchange Credentials endpoints — API key management with encryption and masking.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_current_active_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.common import APIResponse
from app.schemas.exchange_credential import (
    ExchangeCredentialCreate,
    ExchangeCredentialResponse,
)
from app.services.exchange_credential_service import ExchangeCredentialService

router = APIRouter(prefix="/exchange-credentials", tags=["Exchange Credentials"])


@router.get("", response_model=APIResponse[list[ExchangeCredentialResponse]])
async def list_credentials(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[list[ExchangeCredentialResponse]]:
    """List exchange credentials for the current user (masked keys)."""
    service = ExchangeCredentialService(db)
    credentials = await service.list_user_credentials(current_user.id)
    return APIResponse(success=True, data=credentials)


@router.post(
    "",
    response_model=APIResponse[ExchangeCredentialResponse],
    status_code=status.HTTP_201_CREATED,
)
async def create_credential(
    request: ExchangeCredentialCreate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[ExchangeCredentialResponse]:
    """Store new exchange credentials with encryption."""
    service = ExchangeCredentialService(db)
    result = await service.create_credential(current_user.id, request)
    return APIResponse(
        success=True,
        data=result,
        message="Exchange credentials saved successfully",
    )


@router.delete("/{credential_id}")
async def delete_credential(
    credential_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[None]:
    """Soft delete exchange credentials."""
    try:
        cid = uuid.UUID(credential_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid credential ID",
        )

    service = ExchangeCredentialService(db)
    success = await service.delete_credential(cid, current_user.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Credential not found",
        )

    return APIResponse(
        success=True, message="Exchange credentials deleted successfully"
    )


@router.post("/{credential_id}/validate")
async def validate_credential(
    credential_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> APIResponse[dict]:
    """Test connection with the exchange using stored credentials."""
    try:
        cid = uuid.UUID(credential_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid credential ID",
        )

    service = ExchangeCredentialService(db)
    result = await service.validate_exchange_connection(cid, current_user.id)
    return APIResponse(
        success=result["valid"],
        data=result,
        message=str(result["message"]),
    )
