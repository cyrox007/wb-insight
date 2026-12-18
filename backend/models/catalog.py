"""Локальный каталог продавца; не связан с токенами и фактами WB."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean, CheckConstraint, Computed, DateTime, ForeignKeyConstraint, Index, Integer, String,
    Text, UniqueConstraint, Uuid, false, func,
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
        CheckConstraint("sku_normalized <> ''", name="ck_catalog_offers_sku"),
        CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_catalog_offers_status"),
        CheckConstraint("version > 0", name="ck_catalog_offers_version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    product_id: Mapped[UUID] = mapped_column(Uuid)
    sku: Mapped[str] = mapped_column(String(128))
    sku_normalized: Mapped[str] = mapped_column(String(128), Computed(_SKU_NORMALIZED_SQL, persisted=True))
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
    """Неизменяемый снимок SKU и состояния предложения."""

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
    is_variant_axis: Mapped[bool] = mapped_column(Boolean, server_default=false())
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")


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
