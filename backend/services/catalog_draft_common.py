"""Общие примитивы черновиков каталога: права, типизация и история."""

from datetime import date
from decimal import Decimal
import re
from uuid import UUID

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.catalog import (
    CatalogAttributeDefinition, CatalogOffer, CatalogOfferRevision, CatalogProduct, CatalogProductRevision,
)
from models.users_model import User
from schemas.catalog import CatalogAttributeOptionReference


_TEXT_LIMITS = {"title": 255, "description": 32_000, "brand": 255, "manufacturer": 255}
_ATTRIBUTE_VALUE_COLUMNS = ("option_id", "value_text", "value_number", "value_boolean", "value_date")


class CatalogDraftError(ValueError):
    def __init__(self, code: str, message: str, current_version: int | None = None):
        super().__init__(message)
        self.code = code
        self.current_version = current_version


async def _require_active_seller(session: AsyncSession, owner_id: UUID, *, lock: bool = True) -> None:
    stmt = select(User.id).where(User.id == owner_id, User.account_kind == "seller", User.is_active.is_(True))
    owner = await session.scalar(stmt.with_for_update(read=True) if lock else stmt)
    if owner is None:
        raise CatalogDraftError("CATALOG_FORBIDDEN", "Каталог доступен только активному продавцу")


def _own_products(owner_id: UUID):
    return select(CatalogProduct).where(
        CatalogProduct.user_id == owner_id,
        CatalogProduct.deleted_at.is_(None),
    )


def _validate_page(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100 or not 0 <= offset <= 10_000:
        raise CatalogDraftError("INVALID_PAGE", "Некорректные границы страницы")


async def _append_revision(
    session: AsyncSession, product: CatalogProduct, request_id: UUID, action: str,
    *, attribute_change: dict | None = None, variant_axis_change: dict | None = None, combination_create: dict | None = None, category_change: dict | None = None,
) -> None:
    snapshot = {
        "kind": product.kind, "status": product.status,
        **{name: getattr(product, name) for name in _TEXT_LIMITS},
    }
    if attribute_change is not None:
        snapshot["attribute_change"] = attribute_change
    if variant_axis_change is not None:
        snapshot["variant_axis_change"] = variant_axis_change
    if combination_create is not None:
        snapshot["combination_create"] = combination_create
    if category_change is not None:
        snapshot["category_change"] = category_change
    if product.deleted_at is not None:
        snapshot["deleted_at"] = product.deleted_at.isoformat()
    session.add(CatalogProductRevision(
        user_id=product.user_id, product_id=product.id, version=product.version,
        actor_id=product.user_id, request_id=request_id, action=action, snapshot=snapshot,
    ))
    await session.flush()


def _require_request_id(request_id: UUID) -> None:
    if not isinstance(request_id, UUID):
        raise CatalogDraftError("INVALID_REQUEST_ID", "Нужен корректный идентификатор запроса")


def _parse_attribute_value(definition: CatalogAttributeDefinition, raw) -> tuple:
    kind = definition.type
    if isinstance(raw, CatalogAttributeOptionReference) and kind in ("enum", "color"):
        return (raw.option_id, None, None, None, None)
    if type(raw) is bool and kind == "boolean":
        return (None, None, None, raw, None)
    if isinstance(raw, str):
        if kind == "string":
            return (None, raw, None, None, None)
        if kind == "color" and definition.allow_custom and re.fullmatch(r"#[0-9A-Fa-f]{6}", raw):
            return (None, raw.upper(), None, None, None)
        if kind == "number" and re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,8})?", raw):
            return (None, None, Decimal(raw), None, None)
        if kind == "date" and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
            try:
                return (None, None, None, None, date.fromisoformat(raw))
            except ValueError:
                pass
    raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Значение не соответствует типу характеристики")


def _attribute_revision_value(row: tuple):
    option_id, text_value, number, boolean, day = row
    if option_id is not None:
        return {"option_id": str(option_id)}
    if number is not None:
        return format(number, "f")
    if day is not None:
        return day.isoformat()
    return boolean if boolean is not None else text_value


def _attribute_changes(attribute_id, before, after):
    return {
        "attribute_id": str(attribute_id),
        "before": [_attribute_revision_value(row) for row in before],
        "after": [_attribute_revision_value(row) for row in after],
    }


def _new_attribute_rows(value, target_key, target_id, definition, after):
    return [
        value(user_id=definition.user_id, attribute_id=definition.id, value_type=definition.type,
              multiple=definition.multiple, position=position,
              **{target_key: target_id}, **dict(zip(_ATTRIBUTE_VALUE_COLUMNS, row, strict=True)))
        for position, row in enumerate(after)
    ]


async def _save_offer_revision(
    session: AsyncSession, offer: CatalogOffer, request_id: UUID, action: str, *,
    attribute_change: dict | None = None, variant_axis_change: dict | None = None, combination_create: dict | None = None,
) -> CatalogOffer:
    await session.flush()
    # На UPDATE вычисляемое PostgreSQL поле может быть просрочено в ORM.
    if action != "create":
        await session.refresh(offer, ["sku_normalized"])
    snapshot = {"sku": offer.sku, "sku_normalized": offer.sku_normalized, "status": offer.status}
    if attribute_change is not None:
        snapshot["attribute_change"] = attribute_change
    if variant_axis_change is not None:
        snapshot["variant_axis_change"] = variant_axis_change
    if combination_create is not None:
        snapshot["combination_create"] = combination_create
    session.add(CatalogOfferRevision(
        user_id=offer.user_id, offer_id=offer.id, version=offer.version,
        actor_id=offer.user_id, request_id=request_id, action=action,
        snapshot=snapshot,
    ))
    await session.flush()
    return offer


def _catalog_constraint_name(exc: IntegrityError) -> str | None:
    # asyncpg хранит структурированное имя ограничения PostgreSQL в исходной ошибке.
    return getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)


def _catalog_offer_counts(*, include_snapshot: bool = False):
    columns = [
        *(func.count().filter(CatalogOffer.status == state, CatalogOffer.deleted_at.is_(None)).label(state)
          for state in ("draft", "active", "archived")),
        func.count().filter(CatalogOffer.deleted_at.is_not(None)).label("deleted"),
    ]
    if include_snapshot:
        columns.append(
            cast(
                func.jsonb_agg(
                    func.jsonb_build_object("id", CatalogOffer.id, "version", CatalogOffer.version)
                ).filter(CatalogOffer.deleted_at.is_(None)),
                JSONB,
            ).label("offers_snapshot")
        )
    return (
        select(*columns).where(
            CatalogOffer.user_id == CatalogProduct.user_id,
            CatalogOffer.product_id == CatalogProduct.id,
        ).correlate(CatalogProduct).lateral()
    )
