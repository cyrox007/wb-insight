"""HTTP-контракты локальной классификации каталога."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from schemas.catalog import CatalogProductVersionCommand, CatalogAttributeInput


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


class CategoryAttributeCommand(CatalogProductVersionCommand):
    model_config = ConfigDict(extra="forbid", strict=True)
    required: bool = False
    values: list[CatalogAttributeInput] = Field(default_factory=list, max_length=100)
    remove: bool = False


class CategoryAttributeApplyCommand(CategoryAttributeCommand):
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")


class CategoryAttributeRuleResult(BaseModel):
    category_version: int
    exists: bool
    required: bool
    values: list[CatalogAttributeInput]


class CategoryAttributeResolution(BaseModel):
    product_id: UUID
    product_version: int
    offer_id: UUID | None = None
    offer_version: int | None = None
    source: Literal["product", "offer", "category", "none", "axis"]
    values: list[CatalogAttributeInput]
    required: bool
    category_ids: list[UUID]
    default_conflict: bool
    missing_required: bool
    selected_axis: bool
    offer_policy_conflict: bool


class CategoryAttributeImpactItem(BaseModel):
    before: CategoryAttributeResolution
    after: CategoryAttributeResolution


class CategoryAttributeSampleTransition(BaseModel):
    introduced: int = Field(ge=0)
    resolved: int = Field(ge=0)


class CategoryAttributeSampleStatistics(BaseModel):
    default_conflict: CategoryAttributeSampleTransition
    missing_required: CategoryAttributeSampleTransition
    offer_policy_conflict: CategoryAttributeSampleTransition


class CategoryAttributeImpact(BaseModel):
    category_version: int
    affected_products: int
    truncated: bool
    affected_offers: int
    offers_truncated: bool
    offer_items: list[CategoryAttributeImpactItem]
    product_sample_statistics: CategoryAttributeSampleStatistics
    offer_sample_statistics: CategoryAttributeSampleStatistics
    items: list[CategoryAttributeImpactItem]
    changed: bool
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")


class CategoryAttributeApplied(CategoryAttributeRuleResult):
    impact: CategoryAttributeImpact
