"""
Exchange Credential Service — Manages encrypted exchange API keys.

Security Rules:
- API secrets are Fernet-encrypted before saving.
- API secrets are NEVER returned in plain text or logged.
- Only decrypts secrets when communicating with the exchange.
"""

import uuid
from datetime import UTC, datetime
from typing import Sequence

import ccxt.async_support as ccxt_async
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import decrypt_value, encrypt_value, mask_api_key
from app.models.exchange_credential import ExchangeCredential
from app.repositories.repositories import ExchangeCredentialRepository
from app.schemas.exchange_credential import (
    ExchangeCredentialCreate,
    ExchangeCredentialResponse,
)

logger = get_logger("exchange_credential_service")


class ExchangeCredentialService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = ExchangeCredentialRepository(db)

    def encrypt_secret(self, plain_secret: str) -> str:
        """Encrypt an API secret with Fernet key."""
        return encrypt_value(plain_secret)

    def decrypt_secret(self, encrypted_secret: str) -> str:
        """Decrypt an API secret with Fernet key."""
        return decrypt_value(encrypted_secret)

    async def create_credential(
        self, user_id: uuid.UUID, data: ExchangeCredentialCreate
    ) -> ExchangeCredentialResponse:
        """Create and securely store a new exchange credential."""
        encrypted_key = self.encrypt_secret(data.api_key)
        encrypted_secret = self.encrypt_secret(data.api_secret)

        credential = await self.repo.create(
            user_id=user_id,
            exchange=data.exchange.upper(),
            label=data.label,
            api_key_encrypted=encrypted_key,
            api_secret_encrypted=encrypted_secret,
            is_active=True,
        )

        logger.info(
            "Created exchange credential",
            user_id=str(user_id),
            credential_id=str(credential.id),
            exchange=data.exchange,
        )

        return self._to_response(credential, raw_key=data.api_key)

    async def get_active_credential(
        self, credential_id: uuid.UUID, user_id: uuid.UUID
    ) -> ExchangeCredential | None:
        """Retrieve active credential for internal execution (includes encrypted secret)."""
        return await self.repo.get_active_by_id(credential_id, user_id)

    async def list_user_credentials(
        self, user_id: uuid.UUID
    ) -> list[ExchangeCredentialResponse]:
        """List all credentials for a user (masked keys, no secrets)."""
        credentials = await self.repo.list_by_user(user_id)
        responses: list[ExchangeCredentialResponse] = []
        for cred in credentials:
            try:
                decrypted_key = self.decrypt_secret(cred.api_key_encrypted)
                responses.append(self._to_response(cred, raw_key=decrypted_key))
            except Exception:
                responses.append(self._to_response(cred, raw_key="****"))
        return responses

    async def disable_credential(
        self, credential_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        """Disable an exchange credential."""
        credential = await self.repo.get_by_id(credential_id)
        if not credential or credential.user_id != user_id:
            return False

        await self.repo.update(credential_id, is_active=False)
        logger.info(
            "Disabled exchange credential",
            credential_id=str(credential_id),
            user_id=str(user_id),
        )
        return True

    async def delete_credential(
        self, credential_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        """Soft delete an exchange credential."""
        credential = await self.repo.get_by_id(credential_id)
        if not credential or credential.user_id != user_id:
            return False

        await self.repo.soft_delete(credential_id)
        logger.info(
            "Deleted exchange credential",
            credential_id=str(credential_id),
            user_id=str(user_id),
        )
        return True

    async def validate_exchange_connection(
        self, credential_id: uuid.UUID, user_id: uuid.UUID
    ) -> dict[str, bool | str]:
        """Test API key connection with Binance."""
        credential = await self.repo.get_by_id(credential_id)
        if not credential or credential.user_id != user_id:
            return {"valid": False, "message": "Credential not found"}

        try:
            api_key = self.decrypt_secret(credential.api_key_encrypted)
            api_secret = self.decrypt_secret(credential.api_secret_encrypted)

            exchange = ccxt_async.binance(
                {
                    "apiKey": api_key,
                    "secret": api_secret,
                    "enableRateLimit": True,
                }
            )

            try:
                await exchange.fetch_balance()
                await self.repo.update(
                    credential_id, last_validated_at=datetime.now(UTC)
                )
                return {"valid": True, "message": "Connection verified"}
            finally:
                await exchange.close()

        except Exception as e:
            logger.warning(
                "Exchange credential validation failed",
                credential_id=str(credential_id),
                error=str(e),
            )
            return {"valid": False, "message": f"Validation failed: {str(e)}"}

    def _to_response(
        self, credential: ExchangeCredential, raw_key: str
    ) -> ExchangeCredentialResponse:
        return ExchangeCredentialResponse(
            id=str(credential.id),
            exchange=credential.exchange,
            label=credential.label,
            api_key_masked=mask_api_key(raw_key),
            is_active=credential.is_active,
            last_validated_at=credential.last_validated_at,
            created_at=credential.created_at,
        )
