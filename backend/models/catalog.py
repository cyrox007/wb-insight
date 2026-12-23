"""Локальный каталог продавца; не связан с токенами и фактами WB."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, Computed, Date, DateTime, ForeignKeyConstraint, Index, Integer, Numeric, String,
    Text, UniqueConstraint, Uuid, false, func, text, true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from core.database import Database


# Общее правило для всех записей, включая будущие импорты и архив.
_SKU_NORMALIZED_SQL = "lower(btrim(sku, ' ' || chr(9) || chr(10) || chr(11) || chr(12) || chr(13)))"


class CatalogProduct(Database.Base):
    __tablename__ = "catalog_products"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_catalog_products_owner_id"),
        ForeignKeyConstraint(
            ("user_id", "account_kind"), ("users.id", "users.account_kind"),
            name="fk_catalog_products_seller",
        ),
        CheckConstraint("account_kind = 'seller'", name="ck_catalog_products_seller"),
        CheckConstraint(
            "kind IN ('simple', 'variable', 'fixed_bundle', 'variable_bundle')",
            name="ck_catalog_products_kind",
        ),
        CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_catalog_products_status"),
        CheckConstraint("version > 0", name="ck_catalog_products_version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    account_kind: Mapped[str] = mapped_column(String(20), server_default="seller")
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(255), server_default="")
    description: Mapped[str | None] = mapped_column(Text)
    brand: Mapped[str | None] = mapped_column(String(255))
    manufacturer: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(10), server_default="draft")
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogOffer(Database.Base):
    __tablename__ = "catalog_offers"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_catalog_offers_owner_id"),
        UniqueConstraint("user_id", "sku_normalized", name="uq_catalog_offers_owner_sku"),
        ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_offers_owner_product",
        ),
        Index("ix_catalog_offers_owner_product", "user_id", "product_id"),
        Index(
            "uq_catalog_offers_active_variant_signature", "product_id", "variant_signature",
            unique=True,
            postgresql_where=text("status = 'active' AND deleted_at IS NULL AND variant_signature IS NOT NULL"),
        ),
        CheckConstraint(
            "variant_signature ~ '^[0-9a-f]{64}$'", name="ck_catalog_offers_variant_signature",
        ),
        CheckConstraint("sku_normalized <> ''", name="ck_catalog_offers_sku"),
        CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_catalog_offers_status"),
        CheckConstraint("version > 0", name="ck_catalog_offers_version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    product_id: Mapped[UUID] = mapped_column(Uuid)
    sku: Mapped[str] = mapped_column(String(128))
    sku_normalized: Mapped[str] = mapped_column(String(128), Computed(_SKU_NORMALIZED_SQL, persisted=True))
    variant_signature: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10), server_default="draft")
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogProductRevision(Database.Base):
    """Снимок полей товара; обновление и удаление запрещены миграцией."""

    __tablename__ = "catalog_product_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_product_revisions_owner_product",
        ),
        CheckConstraint("version > 0", name="ck_catalog_product_revisions_version"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(Uuid)
    request_id: Mapped[UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(32))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CatalogOfferRevision(Database.Base):
    """Неизменяемый снимок SKU и состояния предложения с изменением характеристики при наличии."""

    __tablename__ = "catalog_offer_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ("user_id", "offer_id"), ("catalog_offers.user_id", "catalog_offers.id"),
            name="fk_catalog_offer_revisions_owner_offer",
        ),
        CheckConstraint("version > 0", name="ck_catalog_offer_revisions_version"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    offer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(Uuid)
    request_id: Mapped[UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(32))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CatalogAttributeDefinition(Database.Base):
    """Справочник характеристик продавца, независимо от карточек и площадок."""

    __tablename__ = "catalog_attribute_definitions"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_catalog_attribute_definitions_owner_id"),
        UniqueConstraint("user_id", "slug", name="uq_catalog_attribute_definitions_owner_slug"),
        UniqueConstraint("user_id", "id", "type", "multiple", name="uq_catalog_attr_value_contract"),
        UniqueConstraint("user_id", "id", "is_variant_axis", name="uq_catalog_attr_axis_contract"),
        ForeignKeyConstraint(
            ("user_id", "account_kind"), ("users.id", "users.account_kind"),
            name="fk_catalog_attribute_definitions_seller",
        ),
        CheckConstraint("account_kind = 'seller'", name="ck_catalog_attribute_definitions_seller"),
        CheckConstraint("slug = btrim(slug) AND slug <> ''", name="ck_catalog_attribute_definitions_slug"),
        CheckConstraint(
            "type IN ('string', 'enum', 'number', 'boolean', 'color', 'date')",
            name="ck_catalog_attribute_definitions_type",
        ),
        CheckConstraint("NOT is_variant_axis OR NOT multiple", name="ck_catalog_attribute_definitions_axis_single"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    account_kind: Mapped[str] = mapped_column(String(20), server_default="seller")
    slug: Mapped[str] = mapped_column(String(128))
    type: Mapped[str] = mapped_column(String(10))
    unit: Mapped[str | None] = mapped_column(String(32))
    required: Mapped[bool] = mapped_column(Boolean, server_default=false())
    multiple: Mapped[bool] = mapped_column(Boolean, server_default=false())
    allow_custom: Mapped[bool] = mapped_column(Boolean, server_default=false())
    allow_offer_override: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_variant_axis: Mapped[bool] = mapped_column(Boolean, server_default=false())
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")


class CatalogProductVariantAxis(Database.Base):
    """Явный порядок выбранных осей одной карточки."""

    __tablename__ = "catalog_product_variant_axes"
    __table_args__ = (
        ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_pva_owner_product",
        ),
        ForeignKeyConstraint(
            ("user_id", "attribute_id", "axis_enabled"),
            ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id",
             "catalog_attribute_definitions.is_variant_axis"),
            name="fk_catalog_pva_axis_definition",
        ),
        UniqueConstraint("user_id", "product_id", "position", name="uq_catalog_pva_position"),
        CheckConstraint("position >= 0", name="ck_catalog_pva_position"),
        CheckConstraint("axis_enabled", name="ck_catalog_pva_enabled"),
        Index("ix_catalog_pva_definition", "user_id", "attribute_id"),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    attribute_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    position: Mapped[int] = mapped_column(Integer)
    axis_enabled: Mapped[bool] = mapped_column(Boolean, server_default=true())


class CatalogAttributeOption(Database.Base):
    """Вариант значения принадлежит одной характеристике того же продавца."""

    __tablename__ = "catalog_attribute_options"
    __table_args__ = (
        UniqueConstraint("user_id", "attribute_id", "id", name="uq_catalog_attribute_options_owner_attr_id"),
        UniqueConstraint("user_id", "attribute_id", "code", name="uq_catalog_attribute_options_owner_attr_code"),
        ForeignKeyConstraint(
            ("user_id", "attribute_id"),
            ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id"),
            name="fk_catalog_attribute_options_owner_attribute",
        ),
        CheckConstraint("code = btrim(code) AND code <> ''", name="ck_catalog_attribute_options_code"),
        CheckConstraint("btrim(label) <> ''", name="ck_catalog_attribute_options_label"),
        CheckConstraint(
            "color_hex IS NULL OR color_hex ~ '^#[0-9A-Fa-f]{6}$'",
            name="ck_catalog_attribute_options_color_hex",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    attribute_id: Mapped[UUID] = mapped_column(Uuid)
    code: Mapped[str] = mapped_column(String(128))
    label: Mapped[str] = mapped_column(String(255))
    color_hex: Mapped[str | None] = mapped_column(String(7))


def _attribute_value_constraints(target_id: str, target_table: str, short: str):
    """Формат значения один для карточки и предложения; владельцы проверяются отдельно."""
    return (
        ForeignKeyConstraint(
            ("user_id", target_id), (f"{target_table}.user_id", f"{target_table}.id"),
            name=f"fk_catalog_{short}_owner_{target_id.removesuffix('_id')}",
        ),
        ForeignKeyConstraint(
            ("user_id", "attribute_id", "value_type", "multiple"),
            ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id",
             "catalog_attribute_definitions.type", "catalog_attribute_definitions.multiple"),
            name=f"fk_catalog_{short}_definition",
        ),
        ForeignKeyConstraint(
            ("user_id", "attribute_id", "option_id"),
            ("catalog_attribute_options.user_id", "catalog_attribute_options.attribute_id",
             "catalog_attribute_options.id"),
            name=f"fk_catalog_{short}_option",
        ),
        UniqueConstraint(
            "user_id", target_id, "attribute_id", "option_id", "value_text", "value_number",
            "value_boolean", "value_date", name=f"uq_catalog_{short}_value", postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("position >= 0 AND (multiple OR position = 0)", name=f"ck_catalog_{short}_position"),
        CheckConstraint(
            "num_nonnulls(option_id, value_text, value_number, value_boolean, value_date) = 1 AND ("
            "(value_type = 'enum' AND option_id IS NOT NULL) OR "
            "(value_type = 'color' AND (option_id IS NOT NULL OR value_text ~ '^#[0-9A-F]{6}$')) OR "
            "(value_type = 'string' AND value_text IS NOT NULL AND btrim(value_text) <> '') OR "
            "(value_type = 'number' AND value_number IS NOT NULL AND abs(value_number) < 1e24 "
            "AND scale(value_number) <= 8) OR "
            "(value_type = 'boolean' AND value_boolean IS NOT NULL) OR "
            "(value_type = 'date' AND value_date IS NOT NULL AND isfinite(value_date) "
            "AND value_date BETWEEN DATE '0001-01-01' AND DATE '9999-12-31')) IS TRUE",
            name=f"ck_catalog_{short}_typed_value",
        ),
        Index(f"ix_catalog_{short}_definition", "user_id", "attribute_id"),
    )


class _TypedCatalogAttributeValue:
    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, sort_order=-2)
    attribute_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True, server_default="0")
    value_type: Mapped[str] = mapped_column(String(10))
    multiple: Mapped[bool] = mapped_column(Boolean, server_default=false())
    option_id: Mapped[UUID | None] = mapped_column(Uuid)
    value_text: Mapped[str | None] = mapped_column(String(512))
    value_number: Mapped[Decimal | None] = mapped_column(Numeric)
    value_boolean: Mapped[bool | None] = mapped_column(Boolean)
    value_date: Mapped[date | None] = mapped_column(Date)


class CatalogProductAttributeValue(_TypedCatalogAttributeValue, Database.Base):
    """Типизированное значение карточки, не значение отдельного ТП."""

    __tablename__ = "catalog_product_attribute_values"
    __table_args__ = _attribute_value_constraints("product_id", "catalog_products", "pav")

    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, sort_order=-1)


class CatalogOfferAttributeValue(_TypedCatalogAttributeValue, Database.Base):
    """Явное значение отдельного предложения, без автоматического наследования."""

    __tablename__ = "catalog_offer_attribute_values"
    __table_args__ = _attribute_value_constraints("offer_id", "catalog_offers", "oav")

    offer_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, sort_order=-1)


class CatalogVariantAxisReceipt(Database.Base):
    """Результат подтверждения, включая команды без изменения каталога."""

    __tablename__ = "catalog_variant_axis_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
            name="fk_catalog_axis_receipt_owner_product",
        ),
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    idempotency_key: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    command_digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSONB)


class CatalogCategory(Database.Base):
    """Дерево категорий продавца, не связанное с группами предложений."""

    __tablename__ = "catalog_categories"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_catalog_categories_owner_id"),
        UniqueConstraint("user_id", "slug", name="uq_catalog_categories_slug"),
        ForeignKeyConstraint(("user_id", "account_kind"), ("users.id", "users.account_kind"),
                             name="fk_catalog_categories_seller"),
        ForeignKeyConstraint(("user_id", "parent_id"), ("catalog_categories.user_id", "catalog_categories.id"),
                             name="fk_catalog_categories_parent"),
        CheckConstraint("account_kind = 'seller'", name="ck_catalog_categories_seller"),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_catalog_categories_self"),
        CheckConstraint("btrim(name) <> '' AND btrim(slug) <> ''", name="ck_catalog_categories_text"),
        CheckConstraint("version > 0 AND sort_order >= 0", name="ck_catalog_categories_version"),
        Index("ix_catalog_categories_tree", "user_id", "parent_id", "sort_order", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    account_kind: Mapped[str] = mapped_column(String(20), server_default="seller")
    parent_id: Mapped[UUID | None] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(128))
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    active: Mapped[bool] = mapped_column(Boolean, server_default=true())
    version: Mapped[int] = mapped_column(Integer, server_default="1")


class CatalogProductCategory(Database.Base):
    """Явное назначение категории товару без изменения самого ТП."""

    __tablename__ = "catalog_product_categories"
    __table_args__ = (
        ForeignKeyConstraint(("user_id", "product_id"), ("catalog_products.user_id", "catalog_products.id"),
                             name="fk_catalog_pc_product"),
        ForeignKeyConstraint(("user_id", "category_id"), ("catalog_categories.user_id", "catalog_categories.id"),
                             name="fk_catalog_pc_category"),
        Index("uq_catalog_pc_primary", "user_id", "product_id", unique=True, postgresql_where=text("is_primary")),
        Index("ix_catalog_pc_category", "user_id", "category_id", "product_id"),
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    category_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=false())


class CatalogCategoryAttributeRule(Database.Base):
    """Явное правило существующей характеристики категории."""
    __tablename__ = "catalog_category_attribute_rules"
    __table_args__ = (
        ForeignKeyConstraint(("user_id", "category_id"), ("catalog_categories.user_id", "catalog_categories.id"),
                             name="fk_catalog_car_category"),
        ForeignKeyConstraint(("user_id", "attribute_id"), ("catalog_attribute_definitions.user_id", "catalog_attribute_definitions.id"),
                             name="fk_catalog_car_attribute"),
        Index("ix_catalog_car_attribute", "user_id", "attribute_id"),
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    category_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    attribute_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    required: Mapped[bool] = mapped_column(Boolean, server_default=false())


class CatalogCategoryAttributeValue(_TypedCatalogAttributeValue, Database.Base):
    """Типизированные значения по умолчанию, не копируемые в карточку."""
    __tablename__ = "catalog_category_attribute_values"
    __table_args__ = (
        *_attribute_value_constraints("category_id", "catalog_categories", "cav"),
        ForeignKeyConstraint(("user_id", "category_id", "attribute_id"),
                             ("catalog_category_attribute_rules.user_id", "catalog_category_attribute_rules.category_id",
                              "catalog_category_attribute_rules.attribute_id"), name="fk_catalog_cav_rule"),
    )
    category_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, sort_order=-1)
