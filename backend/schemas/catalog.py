from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator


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


def _attribute_text(value: str) -> str:
    if "\0" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("Недопустимый символ в характеристике")
    return value


AttributeKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
                         AfterValidator(_attribute_text)]


class CatalogAttributeOptionFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: AttributeKey
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
                     AfterValidator(_attribute_text)]
    color_hex: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")


class CatalogAttributeDefinitionFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    slug: AttributeKey
    type: AttributeType
    unit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32),
                    AfterValidator(_attribute_text)] | None = None
    required: bool = False
    multiple: bool = False
    allow_custom: bool = False
    allow_offer_override: bool = False
    is_variant_axis: bool = False
    sort_order: int = Field(default=0, ge=-2_147_483_648, le=2_147_483_647)


class CatalogAttributeDefinitionCreate(CatalogAttributeDefinitionFields):
    options: list[CatalogAttributeOptionFields] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_options_and_axis(self):
        if self.is_variant_axis and self.multiple:
            raise ValueError("Ось вариации допускает только одно значение")
        if self.options and self.type not in ("enum", "color"):
            raise ValueError("Варианты справочника доступны только для списка или цвета")
        if len({option.code for option in self.options}) != len(self.options):
            raise ValueError("Коды вариантов справочника должны быть уникальны")
        return self


class CatalogAttributeOptionCreated(CatalogAttributeOptionFields):
    id: UUID


class CatalogAttributeDefinitionResult(CatalogAttributeDefinitionFields):
    id: UUID


class CatalogAttributeDefinitionCreated(CatalogAttributeDefinitionResult):
    options: list[CatalogAttributeOptionCreated]


class CatalogAttributeDefinitionPage(BaseModel):
    items: list[CatalogAttributeDefinitionResult]
    limit: int
    offset: int
    has_more: bool


class CatalogAttributeOptionPage(BaseModel):
    items: list[CatalogAttributeOptionCreated]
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


class CatalogEffectiveOfferAttribute(CatalogProductAttribute):
    source: Literal["product", "offer"]
    allow_offer_override: bool
    policy_conflict: bool


class CatalogEffectiveOfferAttributePage(BaseModel):
    items: list[CatalogEffectiveOfferAttribute]
    limit: int
    offset: int
    has_more: bool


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


class CatalogAttributeOptionReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    option_id: UUID = Field(strict=False)


CatalogAttributeInput = (
    Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512),
              AfterValidator(_attribute_text)]
    | bool | CatalogAttributeOptionReference
)


class CatalogVariantAxisValue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    offer_id: UUID = Field(strict=False)
    attribute_id: UUID = Field(strict=False)
    value: CatalogAttributeInput


class CatalogVariantAxesProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    attribute_ids: list[Annotated[UUID, Field(strict=False)]] = Field(max_length=16)
    offer_values: list[CatalogVariantAxisValue] = Field(default_factory=list, max_length=1600)

    def explicit_values(self) -> list[tuple[UUID, UUID, CatalogAttributeInput]]:
        return [(item.offer_id, item.attribute_id, item.value) for item in self.offer_values]


class CatalogVariantAxesConfirm(CatalogVariantAxesProposal):
    preview_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: UUID = Field(strict=False)


class CatalogVariantAxisOfferImpact(BaseModel):
    offer_id: UUID
    sku: str
    version: int
    status: ProductStatus
    current_values: dict[UUID, str | bool | CatalogAttributeOptionReference]
    proposed_values: dict[UUID, str | bool | CatalogAttributeOptionReference]
    current_signature: str | None
    proposed_signature: str | None


class CatalogVariantAxesConflict(BaseModel):
    code: str
    message: str
    offer_ids: list[UUID]
    attribute_id: UUID | None
    blocking: bool


class CatalogVariantAxesPreview(BaseModel):
    product_id: UUID
    current_axis_ids: list[UUID]
    proposed_axis_ids: list[UUID]
    added_axis_ids: list[UUID]
    removed_axis_ids: list[UUID]
    reordered: bool
    product_version: int
    offers: list[CatalogVariantAxisOfferImpact]
    archived_offers: list[CatalogVariantAxisOfferImpact]
    conflicts: list[CatalogVariantAxesConflict]
    warnings: list[CatalogVariantAxesConflict]
    preview_token: str
    can_apply: bool
    unchecked_dependencies: list[str]


class CatalogVariantAxesApplied(BaseModel):
    product_version: int
    axis_ids: list[UUID]
    changed_offer_ids: list[UUID]
    replayed: bool


class CatalogProductAttributeCommand(CatalogProductVersionCommand):
    values: list[CatalogAttributeInput] = Field(max_length=100)


class CatalogOfferAttributeCommand(CatalogProductAttributeCommand):
    expected_product_version: Annotated[int, Field(ge=1, le=2_147_483_647)]


class CatalogProductAttributeChange(BaseModel):
    attribute_id: UUID
    before: list[CatalogAttributeInput]
    after: list[CatalogAttributeInput]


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


class CatalogCombinationValue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    attribute_id: UUID = Field(strict=False)
    value: CatalogAttributeInput


class CatalogCombinationItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sku: str = Field(min_length=1, max_length=128)
    values: list[CatalogCombinationValue] = Field(min_length=1, max_length=16)


class CatalogCombinationProposal(CatalogProductVersionCommand):
    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[CatalogCombinationItem] = Field(min_length=1, max_length=30)


class CatalogCombinationConfirm(CatalogCombinationProposal):
    preview_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: UUID = Field(strict=False)


class CatalogCombinationIssue(BaseModel):
    code: str
    message: str
    index: int | None


class CatalogCombinationPreviewItem(BaseModel):
    index: int
    sku: str
    signature: str | None


class CatalogCombinationPreview(BaseModel):
    product_version: int
    axis_ids: list[UUID]
    items: list[CatalogCombinationPreviewItem]
    conflicts: list[CatalogCombinationIssue]
    preview_token: str
    can_apply: bool
    marketplace_operation_performed: Literal[False]


class CatalogCombinationCreated(BaseModel):
    id: UUID
    sku: str
    version: int
    signature: str


class CatalogCombinationHistoryResult(BaseModel):
    product_version: int
    created: list[CatalogCombinationCreated]
    marketplace_operation_performed: Literal[False]


class CatalogCombinationApplied(BaseModel):
    product_version: int
    created: list[CatalogCombinationCreated]
    marketplace_operation_performed: Literal[False]
    replayed: bool


class CatalogSimpleVariantProposal(CatalogVariantAxesProposal):
    expected_version: Annotated[int, Field(ge=1, le=2_147_483_647)]
    expected_offer: CatalogActivationOfferSnapshot | None = None
    offer_values: list[CatalogVariantAxisValue] = Field(default_factory=list, max_length=16)


class CatalogSimpleVariantPreview(BaseModel):
    product_id: UUID
    product_version: int
    product_status: ProductStatus
    current_kind: Literal["simple"]
    proposed_kind: Literal["variable"]
    offers_by_status: CatalogArchiveOfferCounts
    retained_offer: CatalogVariantAxisOfferImpact | None
    stored_variant_signature: str | None
    current_axis_ids: list[UUID] | None
    proposed_axis_ids: list[UUID]
    archived_offers: list[CatalogVariantAxisOfferImpact]
    conflicts: list[CatalogVariantAxesConflict]
    warnings: list[CatalogVariantAxesConflict]
    axis_preview_performed: bool
    locally_ready: bool
    execution_supported: Literal[False]
    can_apply: Literal[False]
    marketplace_operation_performed: Literal[False]
    unchecked_dependencies: list[str]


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


class CatalogProductVariantAxesChange(BaseModel):
    # Служебные данные подтверждения и идемпотентности не входят в контракт истории.
    model_config = ConfigDict(extra="ignore")

    before: list[UUID]
    after: list[UUID]
    changed_offer_ids: list[UUID]


class CatalogOfferVariantAxesChange(BaseModel):
    model_config = ConfigDict(extra="ignore")

    signature_before: str | None
    signature_after: str | None
    attribute_changes: list[CatalogProductAttributeChange]


class CatalogCombinationProductHistory(BaseModel):
    # Внутренняя квитанция содержит ключ и хэш запроса, публично нужен лишь результат.
    result: CatalogCombinationHistoryResult


class CatalogCategoryAssignmentSnapshot(BaseModel):
    category_ids: list[UUID]
    primary_id: UUID | None


class CatalogCategoryChange(BaseModel):
    before: CatalogCategoryAssignmentSnapshot
    after: CatalogCategoryAssignmentSnapshot


class CatalogProductRevisionSnapshot(BaseModel):
    # Не возвращаем произвольные ключи JSONB или секреты из будущих полей снимка.
    model_config = ConfigDict(extra="ignore")

    category_change: CatalogCategoryChange | None = Field(default=None, exclude_if=lambda value: value is None)
    kind: ProductKind | None = None
    status: Literal["draft", "active", "archived"] | None = None
    title: str | None = None
    description: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    deleted_at: datetime | None = None
    combination_create: CatalogCombinationProductHistory | None = Field(default=None, exclude_if=lambda value: value is None)
    attribute_change: CatalogProductAttributeChange | None = None
    variant_axis_change: CatalogProductVariantAxesChange | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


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


class CatalogCombinationOfferHistory(BaseModel):
    signature: str
    values: dict[UUID, str | bool | CatalogAttributeOptionReference]


class CatalogOfferRevisionSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sku: str | None = None
    sku_normalized: str | None = None
    status: Literal["draft", "active", "archived"] | None = None
    combination_create: CatalogCombinationOfferHistory | None = Field(default=None, exclude_if=lambda value: value is None)
    attribute_change: CatalogProductAttributeChange | None = Field(default=None, exclude_if=lambda value: value is None)
    variant_axis_change: CatalogOfferVariantAxesChange | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


class CatalogOfferRevisionResult(CatalogRevisionResult):
    snapshot: CatalogOfferRevisionSnapshot


class CatalogOfferRevisionPage(BaseModel):
    items: list[CatalogOfferRevisionResult]
    limit: int
    offset: int
    has_more: bool
