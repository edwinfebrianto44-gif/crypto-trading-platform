"""
Audit Service — Records system and user events without logging sensitive data.
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.supporting import AuditLog
from app.repositories.repositories import AuditRepository

logger = get_logger("audit_service")

# Sensitive fields to redact from old/new values in audit logs
AUDIT_REDACT_KEYS = {
    "password",
    "password_hash",
    "api_secret",
    "api_key_encrypted",
    "api_secret_encrypted",
    "two_fa_secret",
    "refresh_token_hash",
}


def sanitize_audit_dict(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Sanitize dictionary to avoid storing secrets in audit trail."""
    if not data:
        return data
    sanitized = {}
    for k, v in data.items():
        if k.lower() in AUDIT_REDACT_KEYS:
            sanitized[k] = "[REDACTED]"
        elif isinstance(v, dict):
            sanitized[k] = sanitize_audit_dict(v)
        else:
            sanitized[k] = v
    return sanitized


class AuditService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = AuditRepository(db)

    async def log(
        self,
        event_type: str,
        user_id: uuid.UUID | None = None,
        entity_type: str | None = None,
        entity_id: uuid.UUID | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        old_values: dict[str, Any] | None = None,
        new_values: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Create an audit record with sanitization."""
        sanitized_old = sanitize_audit_dict(old_values)
        sanitized_new = sanitize_audit_dict(new_values)
        sanitized_meta = sanitize_audit_dict(metadata)

        log_entry = await self.repo.log_event(
            event_type=event_type,
            user_id=user_id,
            entity_type=entity_type,
            entity_id=entity_id,
            ip_address=ip_address,
            user_agent=user_agent,
            old_values=sanitized_old,
            new_values=sanitized_new,
            metadata=sanitized_meta,
        )

        logger.info(
            "Audit event logged",
            event_type=event_type,
            user_id=str(user_id) if user_id else None,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else None,
        )
        return log_entry
