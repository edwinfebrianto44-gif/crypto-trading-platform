"""
Base Repository — Generic async CRUD repository pattern.
"""

import uuid
from typing import Any, Generic, Sequence, TypeVar

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import BaseModel

ModelType = TypeVar("ModelType", bound=BaseModel)


class BaseRepository(Generic[ModelType]):
    """Generic repository providing base CRUD operations."""

    def __init__(self, model: type[ModelType], db: AsyncSession):
        self.model = model
        self.db = db

    async def get_by_id(self, id: uuid.UUID) -> ModelType | None:
        """Fetch a single record by UUID."""
        query = select(self.model).where(self.model.id == id)
        if hasattr(self.model, "deleted_at"):
            query = query.where(self.model.deleted_at.is_(None))
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def list_all(
        self,
        *,
        skip: int = 0,
        limit: int = 100,
        filters: list[Any] | None = None,
    ) -> Sequence[ModelType]:
        """Fetch a paginated list of records with optional filters."""
        query = select(self.model)
        if hasattr(self.model, "deleted_at"):
            query = query.where(self.model.deleted_at.is_(None))

        if filters:
            for condition in filters:
                query = query.where(condition)

        query = query.offset(skip).limit(limit)
        if hasattr(self.model, "created_at"):
            query = query.order_by(self.model.created_at.desc())

        result = await self.db.execute(query)
        return result.scalars().all()

    async def count(self, filters: list[Any] | None = None) -> int:
        """Count total records matching filters."""
        query = select(func.count()).select_from(self.model)
        if hasattr(self.model, "deleted_at"):
            query = query.where(self.model.deleted_at.is_(None))

        if filters:
            for condition in filters:
                query = query.where(condition)

        result = await self.db.execute(query)
        return result.scalar() or 0

    async def create(self, **kwargs: Any) -> ModelType:
        """Create and add a new record to the session."""
        instance = self.model(**kwargs)
        self.db.add(instance)
        await self.db.flush()
        return instance

    async def update(self, id: uuid.UUID, **kwargs: Any) -> ModelType | None:
        """Update an existing record by ID."""
        instance = await self.get_by_id(id)
        if not instance:
            return None

        for key, value in kwargs.items():
            if hasattr(instance, key):
                setattr(instance, key, value)

        await self.db.flush()
        return instance

    async def delete(self, id: uuid.UUID) -> bool:
        """Permanently delete a record by ID."""
        instance = await self.get_by_id(id)
        if not instance:
            return False

        await self.db.delete(instance)
        await self.db.flush()
        return True

    async def soft_delete(self, id: uuid.UUID) -> bool:
        """Soft delete a record by setting deleted_at timestamp."""
        from datetime import UTC, datetime

        if not hasattr(self.model, "deleted_at"):
            return await self.delete(id)

        instance = await self.get_by_id(id)
        if not instance:
            return False

        instance.deleted_at = datetime.now(UTC)
        await self.db.flush()
        return True
