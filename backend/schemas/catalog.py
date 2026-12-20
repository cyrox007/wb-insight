from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


ProductKind = Literal["simple", "variable", "fixed_bundle", "variable_bundle"]
ProductStatus = Literal["draft", "active", "archived"]
AttributeType = Literal["string", "enum", "number", "boolean", "color", "date"]


class CatalogDraftFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(default="", max_length=255)
    description: str | None = Field(default=None, max_length=32_000)
    brand: str | None = Field(default=None, max_length=255)
    manufacturer: str | None = Field(default=None, max_length=255)


class CatalogDraftCreate(CatalogDraftFields):
    kind: ProductKind


class CatalogDraftPatch(CatalogDraftFields):
    expected_version: Annotated[int, Field(ge=1, le=2_147_483_647)]


class CatalogProductSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: ProductKind
    status: ProductStatus
    version: int
    title: str


class CatalogDraftSummary(CatalogProductSummary):
    status: Literal["draft"]


class CatalogProductResult(CatalogProductSummary):
    description: str | None
    brand: str | None
    manufacturer: str | None


class CatalogDraftResult(CatalogProductResult, CatalogDraftSummary):
    status: Literal["draft"]


class CatalogDraftPage(BaseModel):
    items: list[CatalogProductSummary]
    limit: int
    offset: int
    has_more: bool


class CatalogPageQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=30, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10_000)


class CatalogVariantAxis(BaseModel):
    attribute_id: UUID
    position: int
    slug: str
    type: AttributeType
    unit: str | None
    allow_custom: bool


class CatalogVariantAxisPage(BaseModel):
    items: list[CatalogVariantAxis]
    limit: int
    offset: int
    has_more: bool


class CatalogProductAttributeOptionResult(BaseModel):
    id: UUID
    label: str


class CatalogProductAttribute(BaseModel):
    attribute_id: UUID
    slug: str
    type: AttributeType
    unit: str | None
    multiple: bool
    position: int
    # Десятичные числа передаются строкой, чтобы не терять точность.
    value: str | bool | CatalogProductAttributeOptionResult


class CatalogProductAttributePage(BaseModel):
    items: list[CatalogProductAttribute]
    limit: int
    offset: int
    has_more: bool


class CatalogDraftQuery(CatalogPageQuery):
    kind: ProductKind | None = None
    q: str | None = Field(default=None, max_length=128)
    status: ProductStatus = "draft"


class CatalogOfferDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sku: str = Field(min_length=1, max_length=128)


class CatalogOfferDraftPatch(CatalogOfferDraftCreate):
    expected_version: Annotated[int, Field(ge=1, le=2_147_483_647)]


class CatalogOfferResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID
    sku: str
    status: ProductStatus
    version: int


class CatalogOfferDraftResult(CatalogOfferResult):
    status: Literal["draft"]


class CatalogOfferDraftPage(BaseModel):
    items: list[CatalogOfferResult]
    limit: int
    offset: int
    has_more: bool


class CatalogProductVersionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_version: Annotated[int, Field(ge=1, le=2_147_483_647)]


class CatalogActivationOfferSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID = Field(strict=False)
    version: Annotated[int, Field(ge=1, le=2_147_483_647)]


class CatalogActivationCommand(CatalogProductVersionCommand):
    offers_snapshot: list[CatalogActivationOfferSnapshot]


class CatalogActivationResult(BaseModel):
    id: UUID
    status: Literal["active"]
    version: int
    offer_id: UUID
    offer_version: int
    marketplace_operation_performed: Literal[False]


class CatalogArchiveResult(BaseModel):
    id: UUID
    status: Literal["archived"]
    version: int
    marketplace_operation_performed: Literal[False]


class CatalogSoftDeleteResult(BaseModel):
    id: UUID
    status: Literal["draft"]
    version: int
    deleted_at: datetime
    physical_delete_performed: Literal[False]
    marketplace_operation_performed: Literal[False]
    history_preserved: Literal[True]


class CatalogArchiveOfferCounts(BaseModel):
    draft: int
    active: int
    archived: int
    deleted: int


class CatalogActivationIssue(BaseModel):
    code: Literal[
        "TITLE_REQUIRED", "OFFER_COUNT_INVALID", "ACTIVE_OFFER_PRESENT",
        "VARIANT_COMBINATIONS_UNVERIFIED", "BUNDLE_RECIPE_UNVERIFIED",
        "INVALID_VARIANT_AXES", "MISSING_AXIS_VALUE", "INVALID_AXIS_VALUE", "DUPLICATE_VARIANT_COMBINATION",
    ]
    message: str


class CatalogActivationPreview(BaseModel):
    product_id: UUID
    product_version: int
    kind: ProductKind
    offers_by_status: CatalogArchiveOfferCounts
    offers_snapshot: list[CatalogActivationOfferSnapshot]
    issues: list[CatalogActivationIssue]
    ready_for_local_activation: bool
    marketplace_operation_performed: Literal[False]


class CatalogArchivePreview(BaseModel):
    product_id: UUID
    product_version: int
    offers_by_status: CatalogArchiveOfferCounts
    product_revisions: int
    offer_revisions: int
    unchecked_dependencies: list[Literal["marketplace_bindings", "bundles", "collections", "costs", "facts"]]
    marketplace_sales_checked: Literal[False]


class CatalogDeletePreview(CatalogArchivePreview):
    blockers: list[Literal["PRIOR_LOCAL_ACTIVATION", "LOCAL_OFFER_DEPENDENCIES", "DEPENDENCIES_UNVERIFIED"]]
    soft_delete_allowed: Literal[True]
    soft_delete_effect: Literal["LOCAL_ONLY"]
    hard_delete_allowed: Literal[False]


class CatalogProductRevisionSnapshot(BaseModel):
    # Не возвращаем произвольные ключи JSONB или секреты из будущих полей снимка.
    model_config = ConfigDict(extra="ignore")

    kind: ProductKind | None = None
    status: Literal["draft", "active", "archived"] | None = None
    title: str | None = None
    description: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    deleted_at: datetime | None = None


class CatalogRevisionResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    actor_id: UUID
    request_id: UUID
    action: str
    created_at: datetime


class CatalogProductRevisionResult(CatalogRevisionResult):
    snapshot: CatalogProductRevisionSnapshot


class CatalogProductRevisionPage(BaseModel):
    items: list[CatalogProductRevisionResult]
    limit: int
    offset: int
    has_more: bool


class CatalogOfferRevisionSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sku: str | None = None
    sku_normalized: str | None = None
    status: Literal["draft", "active", "archived"] | None = None


class CatalogOfferRevisionResult(CatalogRevisionResult):
    snapshot: CatalogOfferRevisionSnapshot


class CatalogOfferRevisionPage(BaseModel):
    items: list[CatalogOfferRevisionResult]
    limit: int
    offset: int
    has_more: bool
