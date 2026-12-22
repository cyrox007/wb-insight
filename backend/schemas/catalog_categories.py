"""HTTP-контракты локальной классификации каталога."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from schemas.catalog import CatalogProductVersionCommand


class CategoryFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,127}$")
    parent_id: UUID | None = Field(default=None, strict=False)
    sort_order: int = Field(default=0, ge=0, le=2147483647)


class CategoryMove(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(ge=1)
    parent_id: UUID | None = Field(strict=False)
    sort_order: int = Field(ge=0, le=2147483647)


class CategoryResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    parent_id: UUID | None
    name: str
    slug: str
    sort_order: int
    active: bool
    version: int


class CategoryDependency(BaseModel):
    id: UUID
    version: int
    state: Literal["draft", "active", "archived", "deleted"]


class CategoryArchivePreview(BaseModel):
    version: int
    active_children: int
    assigned_products: int
    assignments_by_state: dict[str, int]
    dependencies: list[CategoryDependency]
    dependencies_truncated: bool
    blockers: list[str]
    can_archive: bool


class ProductCategoryCommand(CatalogProductVersionCommand):
    model_config = ConfigDict(extra="forbid", strict=True)
    category_ids: list[Annotated[UUID, Field(strict=False)]] = Field(max_length=100)
    primary_id: UUID | None = Field(default=None, strict=False)


class ProductCategoryResult(BaseModel):
    product_version: int
    category_ids: list[UUID]
    primary_id: UUID | None
