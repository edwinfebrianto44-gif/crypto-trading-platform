"""
Common schemas — pagination, response wrappers, and shared types.
"""

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginationParams(BaseModel):
    """Query parameters for paginated endpoints."""
    page: int = Field(default=1, ge=1, description="Page number")
    per_page: int = Field(default=20, ge=1, le=100, description="Items per page")

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.per_page


class PaginationMeta(BaseModel):
    """Pagination metadata in API responses."""
    page: int
    per_page: int
    total: int
    total_pages: int


class APIResponse(BaseModel, Generic[T]):
    """Standard API response wrapper."""
    success: bool = True
    data: T | None = None
    message: str = "Operation successful"
    meta: PaginationMeta | None = None


class APIErrorDetail(BaseModel):
    """Detail for a single validation error."""
    field: str | None = None
    message: str


class APIErrorResponse(BaseModel):
    """Standard error response."""
    success: bool = False
    error: dict[str, Any] = Field(
        default_factory=lambda: {
            "code": "INTERNAL_ERROR",
            "message": "An unexpected error occurred",
            "details": [],
        }
    )


class HealthResponse(BaseModel):
    """Health check response."""
    status: str = "healthy"
    service: str
    version: str = "0.1.0"
    details: dict[str, Any] = Field(default_factory=dict)
