"""Внутренние команды сохранения. Владелец берётся из доверенной сессии, не из тела запроса."""

from collections.abc import Iterable
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from uuid import UUID

from sqlalchemy import cast, delete, func, literal, or_, select, true, union_all
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from models.catalog import (
    CatalogAttributeDefinition, CatalogAttributeOption, CatalogOffer, CatalogOfferAttributeValue,
    CatalogOfferRevision, CatalogProduct, CatalogProductAttributeValue, CatalogProductRevision, CatalogProductVariantAxis,
    CatalogVariantAxisReceipt,
)
from models.subscription_model import SubscriptionStatus
from models.users_model import User
from schemas.catalog import (
    CatalogAttributeDefinitionCreate, CatalogAttributeOptionReference, CatalogOfferAttributeCommand, CatalogProductAttributeCommand,
)
from services.subscription_service import get_active_subscription
from services.tariff_service import get_limit, get_tariff_by_id, is_system_tariff
from settings import config


_KINDS = ("simple", "variable", "fixed_bundle", "variable_bundle")
_TEXT_LIMITS = {"title": 255, "description": 32_000, "brand": 255, "manufacturer": 255}


def catalog_write_limit_types() -> tuple[str, ...]:
    return ("catalog_write",) if config.CATALOG_DRAFT_WRITE_ENABLED else ()


def catalog_list_limit_types() -> tuple[str, ...]:
    return catalog_write_limit_types() + (("catalog_read",) if config.CATALOG_READ_ENABLED else ())


async def has_catalog_tariff_access(
    session: AsyncSession, user_id: UUID, limit_types: tuple[str, ...],
) -> bool:
    """Проверка тарифа для доступа к каталогу; не заменяет авторизацию запроса."""
    if not limit_types:
        return False
    subscription = await get_active_subscription(session, user_id)
    if (
        subscription is None
        or subscription.status != SubscriptionStatus.ACTIVE
        or subscription.current_period_start > datetime.now(timezone.utc)
    ):
        return False
    tariff = await get_tariff_by_id(session, subscription.tariff_id)
    if tariff is None or not tariff.is_active or is_system_tariff(tariff):
        return False
    for limit_type in limit_types:
        allowed = await get_limit(session, tariff.id, limit_type)
        if allowed is not None and allowed.limit_value > 0:
            return True
    return False


class CatalogDraftError(ValueError):
    def __init__(self, code: str, message: str, current_version: int | None = None):
        super().__init__(message)
        self.code = code
        self.current_version = current_version


def _variant_axis_value(row: CatalogOfferAttributeValue) -> tuple[str, str | bool]:
    option, text_value = row.option_id, row.value_text
    number, boolean, day = row.value_number, row.value_boolean, row.value_date
    values = (option, text_value, number, boolean, day)
    if row.multiple is not False or row.position != 0 or sum(value is not None for value in values) != 1:
        raise CatalogDraftError("INVALID_AXIS_VALUE", "Ось требует одного типизированного значения")

    kind = row.value_type
    if kind in ("enum", "color") and isinstance(option, UUID):
        return "option", option.hex
    if kind == "color" and isinstance(text_value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", text_value):
        return "color", text_value.lower()
    if kind == "string" and isinstance(text_value, str) and text_value.strip(" "):
        if "\0" not in text_value and not any(0xD800 <= ord(c) <= 0xDFFF for c in text_value):
            return "string", text_value
    if (kind == "number" and isinstance(number, Decimal) and number.is_finite()
            and number.copy_abs() < Decimal("1e24") and number.as_tuple().exponent >= -8):
        if not number:
            return "number", "0"
        literal = format(number, "f")
        return "number", literal.rstrip("0").rstrip(".") if "." in literal else literal
    if kind == "boolean" and type(boolean) is bool:
        return "boolean", boolean
    if kind == "date" and type(day) is date:
        return "date", day.isoformat()
    raise CatalogDraftError("INVALID_AXIS_VALUE", "Значение не соответствует типу оси")


def catalog_offer_variant_signature(
    offer: CatalogOffer,
    axes: Iterable[CatalogProductVariantAxis],
    values: Iterable[CatalogOfferAttributeValue],
) -> str:
    """Подпись явной комбинации из проверенных ORM-строк; ничего не сохраняет."""
    required: set[UUID] = set()
    for axis in axes:
        if (axis.user_id != offer.user_id or axis.product_id != offer.product_id
                or axis.axis_enabled is not True or not isinstance(axis.attribute_id, UUID)
                or axis.attribute_id in required):
            raise CatalogDraftError("INVALID_VARIANT_AXES", "Некорректный набор осей карточки")
        required.add(axis.attribute_id)
    if not required:
        raise CatalogDraftError("INVALID_VARIANT_AXES", "Выберите оси карточки")

    selected: dict[UUID, tuple[str, str | bool]] = {}
    for row in values:
        if row.user_id != offer.user_id or row.offer_id != offer.id:
            raise CatalogDraftError("INVALID_AXIS_VALUE", "Значение должно принадлежать этому предложению")
        if row.attribute_id not in required:
            continue
        if row.attribute_id in selected:
            raise CatalogDraftError("INVALID_AXIS_VALUE", "В комбинации нельзя повторять одну ось")
        selected[row.attribute_id] = _variant_axis_value(row)
    if required != selected.keys():
        raise CatalogDraftError("MISSING_AXIS_VALUE", "Заполните каждую выбранную ось")

    canonical = [[axis_id.hex, *selected[axis_id]] for axis_id in sorted(required)]
    payload = json.dumps(["wb.variant.v1", canonical], ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def _normalize(fields: dict, *, allow_kind: bool) -> dict:
    allowed = {*_TEXT_LIMITS, "kind"} if allow_kind else _TEXT_LIMITS
    if not isinstance(fields, dict) or set(fields).difference(allowed):
        raise CatalogDraftError("INVALID_FIELDS", "Переданы недопустимые поля черновика")

    result = {}
    if allow_kind:
        if fields.get("kind") not in _KINDS:
            raise CatalogDraftError("INVALID_KIND", "Выберите один из четырёх видов товара")
        result["kind"] = fields["kind"]
    for field, limit in _TEXT_LIMITS.items():
        if field not in fields:
            continue
        value = fields[field]
        if value is None and field != "title":
            result[field] = None
            continue
        if not isinstance(value, str) or "\0" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise CatalogDraftError("INVALID_TEXT", f"Некорректный текст поля «{field}»")
        value = value.strip()
        if len(value) > limit:
            raise CatalogDraftError("INVALID_TEXT", f"Поле «{field}» превышает допустимую длину")
        result[field] = value if field == "title" else value or None
    return result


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


def _own_offer(owner_id: UUID, product_id: UUID, offer_id: UUID):
    return (
        _own_products(owner_id).where(CatalogProduct.id == product_id)
        .join(CatalogOffer, (CatalogOffer.user_id == CatalogProduct.user_id)
              & (CatalogOffer.product_id == CatalogProduct.id))
        .where(CatalogOffer.id == offer_id, CatalogOffer.deleted_at.is_(None))
    )


def _own_drafts(owner_id: UUID):
    return _own_products(owner_id).where(CatalogProduct.status == "draft")


async def read_catalog_product(session: AsyncSession, *, owner_id: UUID, product_id: UUID) -> CatalogProduct:
    """Читает собственный неудалённый товар независимо от его статуса."""
    await _require_active_seller(session, owner_id, lock=False)
    product = await session.scalar(_own_products(owner_id).where(CatalogProduct.id == product_id))
    if product is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    return product


def _validate_page(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100 or not 0 <= offset <= 10_000:
        raise CatalogDraftError("INVALID_PAGE", "Некорректные границы страницы")


async def list_catalog_drafts(
    session: AsyncSession, *, owner_id: UUID, limit: int, offset: int,
    kind: str | None = None, q: str | None = None, status: str = "draft",
) -> tuple[list[CatalogProduct], bool]:
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    if status not in ("draft", "active", "archived"):
        raise CatalogDraftError("INVALID_STATUS", "Некорректный статус товара")
    stmt = _own_products(owner_id).where(CatalogProduct.status == status)
    if kind is not None:
        stmt = stmt.where(CatalogProduct.kind == kind)
    if q is not None:
        q = q.strip()
        if len(q) > 128 or "\0" in q or any(0xD800 <= ord(c) <= 0xDFFF for c in q):
            raise CatalogDraftError("INVALID_QUERY", "Некорректное название для поиска")
        if q:
            sku_query = select(1).where(
                CatalogOffer.user_id == CatalogProduct.user_id,
                CatalogOffer.product_id == CatalogProduct.id,
                CatalogOffer.deleted_at.is_(None),
                CatalogOffer.sku.icontains(q, autoescape=True),
            )
            # Архивирование родителя не меняет статусы предложений.
            if status == "draft":
                sku_query = sku_query.where(CatalogOffer.status == "draft")
            sku_match = sku_query.correlate(CatalogProduct).exists()
            stmt = stmt.where(or_(CatalogProduct.title.icontains(q, autoescape=True), sku_match))
    rows = (await session.scalars(
        stmt.order_by(CatalogProduct.created_at.desc(), CatalogProduct.id.desc())
        .offset(offset).limit(limit + 1)
    )).all()
    return list(rows[:limit]), len(rows) > limit


async def list_catalog_offer_drafts(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, limit: int, offset: int,
) -> tuple[list[CatalogOffer], bool]:
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    # В одном снимке отличаем пустую страницу собственного черновика от отсутствующего товара.
    page = (
        select(CatalogOffer)
        .where(
            CatalogOffer.user_id == CatalogProduct.user_id,
            CatalogOffer.product_id == CatalogProduct.id,
            CatalogOffer.deleted_at.is_(None),
        )
        .where(or_(CatalogProduct.status != "draft", CatalogOffer.status == "draft"))
        .correlate(CatalogProduct)
        .order_by(CatalogOffer.created_at.desc(), CatalogOffer.id.desc())
        .offset(offset).limit(limit + 1)
        .lateral()
    )
    offer = aliased(CatalogOffer, page)
    stmt = (
        _own_products(owner_id).where(CatalogProduct.id == product_id)
        .with_only_columns(CatalogProduct.id, offer)
        .outerjoin(offer, true())
        .order_by(offer.created_at.desc(), offer.id.desc())
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    items = [item for _, item in rows if item is not None]
    return items[:limit], len(items) > limit


async def list_catalog_variant_axes(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, limit: int, offset: int,
) -> tuple[list[dict], bool]:
    """Только явные оси своей группы ТП, в заданном для карточки порядке."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    axis, definition = CatalogProductVariantAxis, CatalogAttributeDefinition
    page = (
        select(axis.attribute_id, axis.position, definition.slug, definition.type,
               definition.unit, definition.allow_custom)
        .select_from(axis)
        .join(definition, (definition.user_id == axis.user_id) & (definition.id == axis.attribute_id))
        .where(axis.user_id == CatalogProduct.user_id, axis.product_id == CatalogProduct.id)
        .correlate(CatalogProduct)
        .order_by(axis.position)
        .offset(offset).limit(limit + 1)
        .lateral()
    )
    fields = tuple(page.c)
    stmt = (
        _own_products(owner_id).where(CatalogProduct.id == product_id, CatalogProduct.kind == "variable")
        .with_only_columns(*fields, maintain_column_froms=True)
        .outerjoin(page, true())
        .order_by(page.c.position)
    )
    rows = (await session.execute(stmt)).mappings().all()
    if not rows:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    items = [dict(row) for row in rows if row["attribute_id"] is not None]
    return items[:limit], len(items) > limit


async def create_catalog_attribute_definition(
    session: AsyncSession, *, owner_id: UUID, payload: CatalogAttributeDefinitionCreate,
) -> dict:
    """Создаёт характеристику и её варианты одной локальной транзакцией."""
    fields = payload.model_dump(exclude={"options"})
    try:
        async with session.begin_nested():
            await _require_active_seller(session, owner_id)
            definition = CatalogAttributeDefinition(user_id=owner_id, **fields)
            session.add(definition)
            await session.flush()
            options = [
                CatalogAttributeOption(user_id=owner_id, attribute_id=definition.id, **option.model_dump())
                for option in payload.options
            ]
            session.add_all(options)
            await session.flush()
    except IntegrityError as exc:
        if _catalog_constraint_name(exc) == "uq_catalog_attribute_definitions_owner_slug":
            raise CatalogDraftError("ATTRIBUTE_SLUG_CONFLICT", "Такая характеристика уже есть в справочнике") from None
        raise

    return {
        "id": definition.id, **fields,
        "options": [
            {"id": option.id, "code": option.code, "label": option.label, "color_hex": option.color_hex}
            for option in options
        ],
    }


async def list_catalog_attribute_definitions(
    session: AsyncSession, *, owner_id: UUID, limit: int, offset: int,
) -> tuple[list[dict], bool]:
    """Справочник продавца; варианты читаются отдельно, только по выбранному определению."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    definition = CatalogAttributeDefinition
    stmt = (
        select(definition.id, definition.slug, definition.type, definition.unit, definition.required,
               definition.multiple, definition.allow_custom, definition.allow_offer_override,
               definition.is_variant_axis, definition.sort_order)
        .where(definition.user_id == owner_id)
        .order_by(definition.sort_order, definition.id)
        .offset(offset).limit(limit + 1)
    )
    rows = (await session.execute(stmt)).mappings().all()
    return [dict(row) for row in rows[:limit]], len(rows) > limit


async def list_catalog_attribute_options(
    session: AsyncSession, *, owner_id: UUID, attribute_id: UUID, limit: int, offset: int,
) -> tuple[list[dict], bool]:
    """Пустая страница своего определения отличается от отсутствующего определения."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    definition, option = CatalogAttributeDefinition, CatalogAttributeOption
    page = (
        select(option.id, option.code, option.label, option.color_hex)
        .where(option.user_id == definition.user_id, option.attribute_id == definition.id)
        .correlate(definition)
        .order_by(option.code, option.id)
        .offset(offset).limit(limit + 1)
        .lateral()
    )
    stmt = (
        select(*page.c).select_from(definition).outerjoin(page, true())
        .where(definition.user_id == owner_id, definition.id == attribute_id)
        .order_by(page.c.code, page.c.id)
    )
    rows = (await session.execute(stmt)).mappings().all()
    if not rows:
        raise CatalogDraftError("ATTRIBUTE_NOT_FOUND", "Характеристика не найдена")
    items = [dict(row) for row in rows if row["id"] is not None]
    return items[:limit], len(items) > limit


async def list_catalog_product_attributes(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, limit: int, offset: int,
) -> tuple[list[dict], bool]:
    """Только явные значения карточки, без наследования или подстановки значений ТП."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    return await _list_saved_catalog_attributes(
        session, _own_products(owner_id).where(CatalogProduct.id == product_id),
        CatalogProductAttributeValue, CatalogProduct, CatalogProductAttributeValue.product_id,
        limit=limit, offset=offset,
        not_found=("PRODUCT_NOT_FOUND", "Товар не найден"),
    )


async def list_catalog_offer_attributes(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, offer_id: UUID, limit: int, offset: int,
) -> tuple[list[dict], bool]:
    """Только явные значения собственного ТП внутри указанной карточки."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    return await _list_saved_catalog_attributes(
        session, _own_offer(owner_id, product_id, offer_id),
        CatalogOfferAttributeValue, CatalogOffer, CatalogOfferAttributeValue.offer_id,
        limit=limit, offset=offset,
        not_found=("OFFER_NOT_FOUND", "Предложение не найдено"),
    )


async def _list_saved_catalog_attributes(
    session: AsyncSession, scope, value, target, target_fk, *,
    limit: int, offset: int, not_found: tuple[str, str],
) -> tuple[list[dict], bool]:
    definition, option = CatalogAttributeDefinition, CatalogAttributeOption
    page = (
        select(value.attribute_id, definition.slug, definition.type, definition.unit, value.multiple, value.position,
               definition.sort_order, value.option_id, option.label, value.value_text, value.value_number,
               value.value_boolean, value.value_date)
        .select_from(value)
        .join(definition, (definition.user_id == value.user_id) & (definition.id == value.attribute_id))
        .outerjoin(option, (option.user_id == value.user_id) & (option.attribute_id == value.attribute_id)
                   & (option.id == value.option_id))
        .where(value.user_id == target.user_id, target_fk == target.id)
        .correlate(target)
        .order_by(definition.sort_order, value.attribute_id, value.position)
        .offset(offset).limit(limit + 1)
        .lateral()
    )
    stmt = (
        scope.with_only_columns(*page.c, maintain_column_froms=True)
        .outerjoin(page, true())
        .order_by(page.c.sort_order, page.c.attribute_id, page.c.position)
    )
    rows = (await session.execute(stmt)).mappings().all()
    if not rows:
        raise CatalogDraftError(*not_found)
    return [_serialize_attribute_row(row) for row in rows[:limit] if row["attribute_id"] is not None], len(rows) > limit


def _serialize_attribute_row(row) -> dict:
    if row["option_id"] is not None:
        stored = {"id": row["option_id"], "label": row["label"]}
    elif row["value_number"] is not None:
        stored = format(row["value_number"], "f")
    elif row["value_date"] is not None:
        stored = row["value_date"].isoformat()
    elif row["value_boolean"] is not None:
        stored = row["value_boolean"]
    else:
        stored = row["value_text"]
    return {
        **{key: row[key] for key in ("attribute_id", "slug", "type", "unit", "multiple", "position")},
        "value": stored,
    }


def _selected_attribute_axis(owner_id: UUID, product_id: UUID, attribute_id):
    axis = CatalogProductVariantAxis
    return select(axis.attribute_id).where(
        axis.user_id == owner_id, axis.product_id == product_id, axis.attribute_id == attribute_id,
    ).exists()


async def list_effective_catalog_offer_attributes(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, offer_id: UUID, limit: int, offset: int,
) -> tuple[list[dict], bool]:
    """Итоговые значения; старые явные значения без разрешения видны с признаком конфликта."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    product_value, offer_value = CatalogProductAttributeValue, CatalogOfferAttributeValue
    definition, option = CatalogAttributeDefinition, CatalogAttributeOption
    columns = ("attribute_id", "multiple", "position", *_ATTRIBUTE_VALUE_COLUMNS)
    own = select(*(getattr(offer_value, key) for key in columns), literal("offer").label("source")).where(
        offer_value.user_id == owner_id, offer_value.offer_id == offer_id,
    )
    inherited = select(*(getattr(product_value, key) for key in columns), literal("product").label("source")).where(
        product_value.user_id == owner_id, product_value.product_id == product_id,
        ~_selected_attribute_axis(owner_id, product_id, product_value.attribute_id),
        ~own.where(offer_value.attribute_id == product_value.attribute_id).exists(),
    )
    values = union_all(own, inherited).subquery()
    value = values.c
    selected_axis = _selected_attribute_axis(owner_id, product_id, value.attribute_id)
    allowed = (definition.allow_offer_override & ~selected_axis)
    page = (
        select(*value, definition.slug, definition.type, definition.unit, definition.sort_order, option.label,
               allowed.label("allow_offer_override"),
               ((value.source == "offer") & ~selected_axis & ~definition.allow_offer_override).label("policy_conflict"))
        .select_from(values)
        .join(definition, (definition.user_id == owner_id) & (definition.id == value.attribute_id))
        .outerjoin(option, (option.user_id == owner_id) & (option.attribute_id == value.attribute_id)
                   & (option.id == value.option_id))
        .order_by(definition.sort_order, value.attribute_id, value.position)
        .offset(offset).limit(limit + 1)
        .subquery()
    )
    stmt = (
        _own_offer(owner_id, product_id, offer_id).with_only_columns(*page.c, maintain_column_froms=True)
        .outerjoin(page, true())
        .order_by(page.c.sort_order, page.c.attribute_id, page.c.position)
    )
    rows = (await session.execute(stmt)).mappings().all()
    if not rows:
        raise CatalogDraftError("OFFER_NOT_FOUND", "Предложение не найдено")
    extras = ("source", "allow_offer_override", "policy_conflict")
    return [
        _serialize_attribute_row(row) | {key: row[key] for key in extras}
        for row in rows[:limit] if row["attribute_id"] is not None
    ], len(rows) > limit


async def list_catalog_product_revisions(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, limit: int, offset: int,
) -> tuple[list[CatalogProductRevision], bool]:
    """Читает историю собственного неудалённого товара любого статуса без изменений."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    page = (
        select(CatalogProductRevision)
        .where(
            CatalogProductRevision.user_id == CatalogProduct.user_id,
            CatalogProductRevision.product_id == CatalogProduct.id,
        )
        .correlate(CatalogProduct)
        .order_by(CatalogProductRevision.version.desc())
        .offset(offset).limit(limit + 1)
        .lateral()
    )
    revision = aliased(CatalogProductRevision, page)
    stmt = (
        _own_products(owner_id).where(CatalogProduct.id == product_id)
        .with_only_columns(CatalogProduct.id, revision)
        .outerjoin(revision, true())
        .order_by(revision.version.desc())
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    items = [item for _, item in rows if item is not None]
    return items[:limit], len(items) > limit


async def list_catalog_offer_revisions(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, offer_id: UUID, limit: int, offset: int,
) -> tuple[list[CatalogOfferRevision], bool]:
    """Читает историю собственного неудалённого предложения любого статуса без изменений."""
    _validate_page(limit, offset)
    await _require_active_seller(session, owner_id, lock=False)
    page = (
        select(CatalogOfferRevision)
        .where(
            CatalogOfferRevision.user_id == CatalogOffer.user_id,
            CatalogOfferRevision.offer_id == CatalogOffer.id,
        )
        .correlate(CatalogOffer)
        .order_by(CatalogOfferRevision.version.desc())
        .offset(offset).limit(limit + 1)
        .lateral()
    )
    revision = aliased(CatalogOfferRevision, page)
    stmt = (
        _own_offer(owner_id, product_id, offer_id)
        .with_only_columns(CatalogOffer.id, revision, maintain_column_froms=True)
        .outerjoin(revision, true())
        .order_by(revision.version.desc())
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        raise CatalogDraftError("OFFER_NOT_FOUND", "Предложение не найдено")
    items = [item for _, item in rows if item is not None]
    return items[:limit], len(items) > limit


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


async def _catalog_draft_dependencies(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, for_deletion: bool = False,
) -> dict:
    await _require_active_seller(session, owner_id, lock=False)
    own_offers = (
        CatalogOffer.user_id == CatalogProduct.user_id,
        CatalogOffer.product_id == CatalogProduct.id,
    )
    # Один снимок PostgreSQL для версии товара, предложений и обеих историй.
    offer_counts = _catalog_offer_counts()
    product_revisions = (
        select(func.count()).select_from(CatalogProductRevision).where(
            CatalogProductRevision.user_id == CatalogProduct.user_id,
            CatalogProductRevision.product_id == CatalogProduct.id,
        ).correlate(CatalogProduct).scalar_subquery()
    )
    offer_revisions = (
        select(func.count()).select_from(CatalogOffer).join(
            CatalogOfferRevision,
            (CatalogOfferRevision.user_id == CatalogOffer.user_id)
            & (CatalogOfferRevision.offer_id == CatalogOffer.id),
        ).where(*own_offers).correlate(CatalogProduct).scalar_subquery()
    )
    history_columns = ()
    if for_deletion:
        prior_activation = select(1).where(
            CatalogProductRevision.user_id == CatalogProduct.user_id,
            CatalogProductRevision.product_id == CatalogProduct.id,
            CatalogProductRevision.snapshot["status"].astext == "active",
        ).correlate(CatalogProduct).exists()
        history_columns = (prior_activation.label("prior_local_activation"),)
    stmt = (
        _own_drafts(owner_id).where(CatalogProduct.id == product_id)
        .with_only_columns(
            CatalogProduct.id, CatalogProduct.version,
            offer_counts.c.draft, offer_counts.c.active, offer_counts.c.archived, offer_counts.c.deleted,
            product_revisions.label("product_revisions"), offer_revisions.label("offer_revisions"),
            *history_columns,
        )
        .join(offer_counts, true())
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    preview = {
        "product_id": row.id,
        "product_version": row.version,
        "offers_by_status": {state: getattr(row, state) for state in ("draft", "active", "archived", "deleted")},
        "product_revisions": row.product_revisions,
        "offer_revisions": row.offer_revisions,
        # Не выводим отсутствие зависимостей из отсутствия связей в текущей схеме.
        "unchecked_dependencies": ["marketplace_bindings", "bundles", "collections", "costs", "facts"],
        "marketplace_sales_checked": False,
    }


    if for_deletion:
        blockers = []
        if row.prior_local_activation:
            blockers.append("PRIOR_LOCAL_ACTIVATION")
        if any(preview["offers_by_status"].values()) or row.offer_revisions > 0:
            blockers.append("LOCAL_OFFER_DEPENDENCIES")
        # Пока не проверяются все связи и факты, физическое удаление запрещено даже для пустого черновика.
        blockers.append("DEPENDENCIES_UNVERIFIED")
        preview["blockers"] = blockers
        preview["soft_delete_allowed"] = True
        preview["soft_delete_effect"] = "LOCAL_ONLY"
        preview["hard_delete_allowed"] = False
    return preview


async def preview_catalog_draft_archive(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID,
) -> dict:
    return await _catalog_draft_dependencies(session, owner_id=owner_id, product_id=product_id)


async def preview_catalog_draft_delete(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID,
) -> dict:
    return await _catalog_draft_dependencies(session, owner_id=owner_id, product_id=product_id, for_deletion=True)


def _activation_issues(kind: str, title: str, counts: dict[str, int]) -> list[dict[str, str]]:
    issues = []
    if not title.strip():
        issues.append({"code": "TITLE_REQUIRED", "message": "Укажите название товара"})
    if kind in ("simple", "fixed_bundle") and counts["draft"] != 1:
        issues.append({"code": "OFFER_COUNT_INVALID", "message": "Нужно ровно одно предложение-черновик"})
    if kind in ("variable", "variable_bundle") and counts["draft"] < 1:
        issues.append({"code": "OFFER_COUNT_INVALID", "message": "Нужно хотя бы одно предложение-черновик"})
    if counts["active"]:
        issues.append({"code": "ACTIVE_OFFER_PRESENT", "message": "У черновика есть активные предложения"})
    if kind in ("variable", "variable_bundle"):
        issues.append({"code": "VARIANT_COMBINATIONS_UNVERIFIED", "message": "Локальная активация вариантов пока недоступна"})
    if kind in ("fixed_bundle", "variable_bundle"):
        issues.append({"code": "BUNDLE_RECIPE_UNVERIFIED", "message": "Состав комплекта ещё не проверяется"})
    return issues


async def _preview_variant_issues(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID,
) -> list[dict[str, str]]:
    """Диагностика только явно выбранных осей и открытых предложений-черновиков."""
    axis, value = CatalogProductVariantAxis, CatalogOfferAttributeValue
    statement = (
        select(CatalogOffer, axis, value).select_from(CatalogOffer)
        .outerjoin(axis, (axis.user_id == CatalogOffer.user_id) & (axis.product_id == CatalogOffer.product_id))
        .outerjoin(value, (value.user_id == CatalogOffer.user_id) & (value.offer_id == CatalogOffer.id)
                   & (value.attribute_id == axis.attribute_id))
        .where(CatalogOffer.user_id == owner_id, CatalogOffer.product_id == product_id,
               CatalogOffer.status == "draft", CatalogOffer.deleted_at.is_(None))
        .order_by(CatalogOffer.sku_normalized, CatalogOffer.id, axis.position, value.position)
    )
    offers: dict[UUID, CatalogOffer] = {}
    axes: dict[UUID, CatalogProductVariantAxis] = {}
    values: dict[UUID, list[CatalogOfferAttributeValue]] = {}
    for offer, selected_axis, selected_value in await session.execute(statement):
        offers[offer.id] = offer
        if selected_axis is not None:
            axes[selected_axis.attribute_id] = selected_axis
        if selected_value is not None:
            values.setdefault(offer.id, []).append(selected_value)
    if not offers:
        return []
    if not axes:
        return [{"code": "INVALID_VARIANT_AXES", "message": "Выберите оси карточки"}]

    issues = []
    first_by_signature: dict[str, CatalogOffer] = {}
    for offer in offers.values():
        try:
            signature = catalog_offer_variant_signature(offer, axes.values(), values.get(offer.id, ()))
        except CatalogDraftError as exc:
            issues.append({"code": exc.code, "message": f"SKU {offer.sku}: {exc}"})
            continue
        first = first_by_signature.setdefault(signature, offer)
        if first is not offer:
            issues.append({
                "code": "DUPLICATE_VARIANT_COMBINATION",
                "message": f"SKU {offer.sku}: комбинация совпадает с SKU {first.sku}",
            })
    return issues


async def preview_catalog_draft_activation(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID,
) -> dict:
    """Проверяет локальную готовность черновика, не меняя его состояние."""
    await _require_active_seller(session, owner_id, lock=False)
    offer_counts = _catalog_offer_counts(include_snapshot=True)
    stmt = (
        _own_drafts(owner_id).where(CatalogProduct.id == product_id)
        .with_only_columns(
            CatalogProduct.id, CatalogProduct.version, CatalogProduct.kind, CatalogProduct.title,
            offer_counts.c.draft, offer_counts.c.active, offer_counts.c.archived, offer_counts.c.deleted,
            offer_counts.c.offers_snapshot,
        ).join(offer_counts, true())
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    counts = {state: getattr(row, state) for state in ("draft", "active", "archived", "deleted")}
    issues = _activation_issues(row.kind, row.title, counts)
    if row.kind in ("variable", "variable_bundle") and counts["draft"]:
        issues.extend(await _preview_variant_issues(session, owner_id=owner_id, product_id=product_id))
    offers_snapshot = sorted(
        (
            {"id": UUID(str(item["id"])), "version": item["version"]}
            for item in (row.offers_snapshot or [])
        ),
        key=lambda item: str(item["id"]),
    )
    return {
        "product_id": row.id, "product_version": row.version, "kind": row.kind,
        "offers_by_status": counts, "offers_snapshot": offers_snapshot, "issues": issues,
        "ready_for_local_activation": not issues, "marketplace_operation_performed": False,
    }


async def _append_revision(
    session: AsyncSession, product: CatalogProduct, request_id: UUID, action: str,
    *, attribute_change: dict | None = None, variant_axis_change: dict | None = None,
) -> None:
    snapshot = {
        "kind": product.kind, "status": product.status,
        **{name: getattr(product, name) for name in _TEXT_LIMITS},
    }
    if attribute_change is not None:
        snapshot["attribute_change"] = attribute_change
    if variant_axis_change is not None:
        snapshot["variant_axis_change"] = variant_axis_change
    if product.deleted_at is not None:
        snapshot["deleted_at"] = product.deleted_at.isoformat()
    session.add(CatalogProductRevision(
        user_id=product.user_id, product_id=product.id, version=product.version,
        actor_id=product.user_id, request_id=request_id, action=action, snapshot=snapshot,
    ))
    await session.flush()


async def _save_revision(
    session: AsyncSession, product: CatalogProduct, request_id: UUID, action: str,
) -> CatalogProduct:
    await session.flush()
    await _append_revision(session, product, request_id, action)
    return product


def _require_request_id(request_id: UUID) -> None:
    if not isinstance(request_id, UUID):
        raise CatalogDraftError("INVALID_REQUEST_ID", "Нужен корректный идентификатор запроса")


async def create_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, request_id: UUID, fields: dict,
) -> CatalogProduct:
    """Создаёт черновик с первой версией. Транзакцию завершает вызывающий код."""
    _require_request_id(request_id)
    values = _normalize(fields, allow_kind=True)
    async with session.begin_nested():
        await _require_active_seller(session, owner_id)
        product = CatalogProduct(user_id=owner_id, **values)
        session.add(product)
        return await _save_revision(session, product, request_id, "create")


def _require_expected_version(expected_version: int) -> None:
    if type(expected_version) is not int or expected_version < 1:
        raise CatalogDraftError("INVALID_VERSION", "Укажите положительный номер версии")


async def _lock_owned_product(
    session: AsyncSession, owner_id: UUID, product_id: UUID, expected_version: int,
    *, include_deleted: bool = True,
) -> CatalogProduct:
    await _require_active_seller(session, owner_id)
    product = await session.scalar(
        select(CatalogProduct).where(
            CatalogProduct.user_id == owner_id, CatalogProduct.id == product_id,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if product is None or (not include_deleted and product.deleted_at is not None):
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    if product.version != expected_version:
        raise CatalogDraftError("VERSION_CONFLICT", "Товар уже изменён", product.version)
    return product


async def _lock_product_for_change(
    session: AsyncSession, owner_id: UUID, product_id: UUID, expected_version: int,
) -> CatalogProduct:
    product = await _lock_owned_product(session, owner_id, product_id, expected_version)
    if product.deleted_at is not None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    return product


async def update_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID,
    expected_version: int, fields: dict,
) -> CatalogProduct:
    """Меняет только поля собственного черновика и добавляет снимок при изменении."""
    _require_request_id(request_id)
    _require_expected_version(expected_version)
    values = _normalize(fields, allow_kind=False)
    async with session.begin_nested():
        product = await _lock_product_for_change(session, owner_id, product_id, expected_version)
        if product.status != "draft":
            raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Можно изменить только черновик")
        changes = {name: value for name, value in values.items() if getattr(product, name) != value}
        if not changes:
            return product
        for name, value in changes.items():
            setattr(product, name, value)
        product.version += 1
        return await _save_revision(session, product, request_id, "edit")


_ATTRIBUTE_VALUE_COLUMNS = ("option_id", "value_text", "value_number", "value_boolean", "value_date")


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


async def _owned_attribute_definition(
    session: AsyncSession, owner_id: UUID, attribute_id: UUID,
) -> CatalogAttributeDefinition:
    definition = await session.scalar(select(CatalogAttributeDefinition).where(
        CatalogAttributeDefinition.user_id == owner_id, CatalogAttributeDefinition.id == attribute_id,
    ))
    if definition is None:
        raise CatalogDraftError("ATTRIBUTE_NOT_FOUND", "Характеристика не найдена")
    return definition


async def _validate_attribute_values(session: AsyncSession, definition: CatalogAttributeDefinition, raw_values) -> list[tuple]:
    if not definition.multiple and len(raw_values) > 1:
        raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Неверное количество значений характеристики")
    after = [_parse_attribute_value(definition, raw) for raw in raw_values]
    if len(set(after)) != len(after):
        raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Значения не должны повторяться")
    option_ids = {row[0] for row in after if row[0] is not None}
    if not option_ids:
        return after
    options = set(await session.scalars(select(CatalogAttributeOption.id).where(
        CatalogAttributeOption.user_id == definition.user_id,
        CatalogAttributeOption.attribute_id == definition.id,
        CatalogAttributeOption.id.in_(option_ids),
    )))
    if options != option_ids:
        raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Вариант не принадлежит характеристике")
    return after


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


async def _replace_attribute_values(session, value, target_key, target_id, definition, after):
    owner_id, attribute_id = definition.user_id, definition.id
    scope = (value.user_id == owner_id, getattr(value, target_key) == target_id, value.attribute_id == attribute_id)
    rows = (await session.execute(select(*(getattr(value, key) for key in _ATTRIBUTE_VALUE_COLUMNS))
                                  .where(*scope).order_by(value.position))).all()
    before = [tuple(row) for row in rows]
    if before == after:
        return None
    await session.execute(delete(value).where(*scope))
    session.add_all(_new_attribute_rows(value, target_key, target_id, definition, after))
    return _attribute_changes(attribute_id, before, after)


async def set_catalog_draft_product_attribute(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, attribute_id: UUID,
    request_id: UUID, payload: CatalogProductAttributeCommand,
) -> CatalogProduct:
    """Заменяет явные значения одной характеристики, не меняя ТП или набор осей."""
    _require_request_id(request_id)
    _require_expected_version(payload.expected_version)
    async with session.begin_nested():
        product = await _lock_owned_product(
            session, owner_id, product_id, payload.expected_version, include_deleted=False,
        )
        if product.status != "draft":
            raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Можно изменить только черновик")
        definition = await _owned_attribute_definition(session, owner_id, attribute_id)
        if await session.scalar(select(_selected_attribute_axis(owner_id, product_id, attribute_id))):
            raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Значение оси задаётся отдельно для предложения")
        if definition.required and not payload.values:
            raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Неверное количество значений характеристики")
        after = await _validate_attribute_values(session, definition, payload.values)

        change = await _replace_attribute_values(session, CatalogProductAttributeValue, "product_id", product_id,
                                                 definition, after)
        if change is not None:
            product.version += 1
            await session.flush()
            await _append_revision(session, product, request_id, "edit", attribute_change=change)
        return product


async def archive_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID,
    expected_version: int,
) -> CatalogProduct:
    """Архивирует только локальный черновик, не меняя предложения и продажи."""
    _require_request_id(request_id)
    _require_expected_version(expected_version)
    async with session.begin_nested():
        product = await _lock_product_for_change(session, owner_id, product_id, expected_version)
        if product.status != "draft":
            raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Можно архивировать только черновик")
        product.status = "archived"
        product.version += 1
        return await _save_revision(session, product, request_id, "archive")


async def soft_delete_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID,
    expected_version: int,
) -> CatalogProduct:
    """Скрывает собственный черновик локально, сохраняя товар, предложения и историю."""
    _require_request_id(request_id)
    _require_expected_version(expected_version)
    async with session.begin_nested():
        product = await _lock_owned_product(session, owner_id, product_id, expected_version)
        if product.deleted_at is not None:
            raise CatalogDraftError("PRODUCT_ALREADY_DELETED", "Товар уже скрыт в локальном каталоге")
        if product.status != "draft":
            raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Скрыть можно только черновик")
        product.deleted_at = datetime.now(timezone.utc)
        product.version += 1
        return await _save_revision(session, product, request_id, "soft_delete")


async def activate_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID,
    expected_version: int, offers_snapshot: list[tuple[UUID, int]],
) -> tuple[CatalogProduct, CatalogOffer]:
    """Активирует локальный простой товар только с подтверждённым снимком предложений."""
    _require_request_id(request_id)
    _require_expected_version(expected_version)
    if (
        not isinstance(offers_snapshot, list)
        or any(
            not isinstance(item, tuple) or len(item) != 2
            or not isinstance(item[0], UUID) or type(item[1]) is not int or item[1] < 1
            for item in offers_snapshot
        )
        or len({item[0] for item in offers_snapshot}) != len(offers_snapshot)
    ):
        raise CatalogDraftError("INVALID_OFFER_SNAPSHOT", "Снимок предложений некорректен")
    expected_snapshot = sorted(offers_snapshot, key=lambda item: str(item[0]))
    async with session.begin_nested():
        product = await _lock_product_for_change(session, owner_id, product_id, expected_version)
        if product.status != "draft":
            raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Можно активировать только черновик")
        # Все команды изменения ТП сначала блокируют родительский товар.
        offers = (await session.scalars(
            select(CatalogOffer).where(
                CatalogOffer.user_id == owner_id, CatalogOffer.product_id == product.id,
                CatalogOffer.deleted_at.is_(None),
            ).order_by(CatalogOffer.id).with_for_update().execution_options(populate_existing=True)
        )).all()
        actual_snapshot = sorted(
            ((offer.id, offer.version) for offer in offers),
            key=lambda item: str(item[0]),
        )
        if actual_snapshot != expected_snapshot:
            raise CatalogDraftError("OFFERS_CHANGED", "Предложения изменились после предпросмотра")
        counts = {state: 0 for state in ("draft", "active", "archived", "deleted")}
        for offer in offers:
            counts[offer.status] += 1
        issues = _activation_issues(product.kind, product.title, counts)
        if issues:
            raise CatalogDraftError("PRODUCT_NOT_READY", "; ".join(issue["message"] for issue in issues))
        # Пока проверка комбинаций и состава не реализована, разрешён только простой товар.
        if product.kind != "simple":
            raise CatalogDraftError("PRODUCT_NOT_READY", "Активация этого вида товара пока недоступна")
        offer = next(item for item in offers if item.status == "draft")
        _normalize_offer_sku(offer.sku)
        product.status = "active"
        product.version += 1
        offer.status = "active"
        offer.version += 1
        await _save_revision(session, product, request_id, "activate")
        await _save_offer_revision(session, offer, request_id, "activate")
        return product, offer


async def restore_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID,
    expected_version: int,
) -> CatalogProduct:
    """Возвращает доказанный архивный или скрытый черновик без активации."""
    _require_request_id(request_id)
    _require_expected_version(expected_version)
    async with session.begin_nested():
        product = await _lock_owned_product(session, owner_id, product_id, expected_version)
        if product.deleted_at is not None:
            if product.status != "draft":
                raise CatalogDraftError("PRODUCT_NOT_RESTORABLE", "Восстановить можно только скрытый черновик")
            revisions = (await session.scalars(
                select(CatalogProductRevision).where(
                    CatalogProductRevision.user_id == owner_id,
                    CatalogProductRevision.product_id == product_id,
                    CatalogProductRevision.version.in_((product.version, product.version - 1)),
                )
            )).all()
            history = {revision.version: revision for revision in revisions}
            current = history.get(product.version)
            previous = history.get(product.version - 1)
            if (
                current is None
                or current.action != "soft_delete"
                or current.snapshot.get("deleted_at") != product.deleted_at.isoformat()
                or current.snapshot.get("status") != "draft"
                or previous is None
                or previous.snapshot.get("status") != "draft"
            ):
                raise CatalogDraftError("PRODUCT_NOT_RESTORABLE", "История не подтверждает локальное скрытие черновика")
            product.deleted_at = None
            product.version += 1
            return await _save_revision(session, product, request_id, "restore_soft_delete")

        if product.status != "archived":
            raise CatalogDraftError("PRODUCT_NOT_RESTORABLE", "Можно восстановить только архивный черновик")
        revision = CatalogProductRevision
        history = {
            row.version: (row.action, row.status)
            for row in (await session.execute(
                select(revision.version, revision.action, revision.snapshot["status"].as_string().label("status"))
                .where(
                    revision.user_id == owner_id, revision.product_id == product_id,
                    revision.version.in_((product.version, product.version - 1)),
                )
            )).all()
        }
        if (
            history.get(product.version) != ("archive", "archived")
            or history.get(product.version - 1, (None, None))[1] != "draft"
        ):
            raise CatalogDraftError("PRODUCT_NOT_RESTORABLE", "История не подтверждает архивирование черновика")
        product.status = "draft"
        product.version += 1
        return await _save_revision(session, product, request_id, "restore")


def _normalize_offer_sku(sku: str) -> str:
    if not isinstance(sku, str):
        raise CatalogDraftError("INVALID_SKU", "SKU должен быть строкой")
    sku = sku.strip(" \t\r\n\v\f")
    if not sku.strip() or len(sku) > 128 or any(
        ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in sku
    ):
        raise CatalogDraftError("INVALID_SKU", "Укажите корректный SKU длиной до 128 символов")
    return sku


async def _lock_offer_parent(session: AsyncSession, owner_id: UUID, product_id: UUID) -> CatalogProduct:
    await _require_active_seller(session, owner_id)
    product = await session.scalar(
        _own_drafts(owner_id).where(CatalogProduct.id == product_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if product is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    return product


async def _save_offer_revision(
    session: AsyncSession, offer: CatalogOffer, request_id: UUID, action: str, *,
    attribute_change: dict | None = None, variant_axis_change: dict | None = None,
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
    session.add(CatalogOfferRevision(
        user_id=offer.user_id, offer_id=offer.id, version=offer.version,
        actor_id=offer.user_id, request_id=request_id, action=action,
        snapshot=snapshot,
    ))
    await session.flush()
    return offer


def _catalog_constraint_name(exc: IntegrityError) -> str | None:
    # asyncpg stores PostgreSQL's structured constraint name on the original error.
    return getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)


def _raise_if_duplicate_sku(exc: IntegrityError) -> None:
    if _catalog_constraint_name(exc) == "uq_catalog_offers_owner_sku":
        raise CatalogDraftError("SKU_CONFLICT", "Такой SKU уже есть в вашем каталоге") from None


async def create_catalog_offer_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID, sku: str,
) -> CatalogOffer:
    """Создаёт локальное предложение. Вызывающий код проверяет право каталога и завершает транзакцию."""
    _require_request_id(request_id)
    sku = _normalize_offer_sku(sku)
    try:
        async with session.begin_nested():
            product = await _lock_offer_parent(session, owner_id, product_id)
            offer = CatalogOffer(user_id=owner_id, product_id=product.id, sku=sku)
            session.add(offer)
            return await _save_offer_revision(session, offer, request_id, "create")
    except IntegrityError as exc:
        _raise_if_duplicate_sku(exc)
        raise


async def update_catalog_offer_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, offer_id: UUID,
    request_id: UUID, expected_version: int, sku: str,
) -> CatalogOffer:
    """Меняет только SKU собственного черновика без публикации или смены родителя."""
    _require_request_id(request_id)
    if type(expected_version) is not int or expected_version < 1:
        raise CatalogDraftError("INVALID_VERSION", "Укажите положительный номер версии")
    sku = _normalize_offer_sku(sku)
    try:
        async with session.begin_nested():
            await _lock_offer_parent(session, owner_id, product_id)
            offer = await _lock_owned_offer_draft(session, owner_id, product_id, offer_id, expected_version)
            if offer.sku == sku:
                return offer
            offer.sku = sku
            offer.version += 1
            return await _save_offer_revision(session, offer, request_id, "edit")
    except IntegrityError as exc:
        _raise_if_duplicate_sku(exc)
        raise



async def _lock_owned_offer_draft(
    session: AsyncSession, owner_id: UUID, product_id: UUID, offer_id: UUID, expected_version: int,
) -> CatalogOffer:
    offer = await session.scalar(select(CatalogOffer).where(
        CatalogOffer.id == offer_id, CatalogOffer.user_id == owner_id, CatalogOffer.product_id == product_id,
        CatalogOffer.status == "draft", CatalogOffer.deleted_at.is_(None),
    ).with_for_update().execution_options(populate_existing=True))
    if offer is None:
        raise CatalogDraftError("OFFER_NOT_FOUND", "Предложение не найдено")
    if offer.version != expected_version:
        raise CatalogDraftError("VERSION_CONFLICT", "Предложение уже изменено", offer.version)
    return offer


async def set_catalog_draft_offer_attribute(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, offer_id: UUID, attribute_id: UUID,
    request_id: UUID, payload: CatalogOfferAttributeCommand,
) -> CatalogOffer:
    """Сохраняет обычную характеристику ТП без изменения товара, осей или соседних ТП."""
    _require_request_id(request_id)
    _require_expected_version(payload.expected_version)
    _require_expected_version(payload.expected_product_version)
    async with session.begin_nested():
        product = await _lock_offer_parent(session, owner_id, product_id)
        offer = await _lock_owned_offer_draft(session, owner_id, product_id, offer_id, payload.expected_version)
        if product.version != payload.expected_product_version:
            raise CatalogDraftError("VERSION_CONFLICT", "Родительский товар уже изменён", product.version)
        definition = await _owned_attribute_definition(session, owner_id, attribute_id)
        if await session.scalar(select(_selected_attribute_axis(owner_id, product_id, attribute_id))):
            raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Значение оси задаётся отдельно для предложения")
        # Очистка допускается и для ранее сохранённого значения без разрешения.
        if payload.values and not definition.allow_offer_override:
            raise CatalogDraftError("OFFER_OVERRIDE_FORBIDDEN", "Характеристику нельзя переопределять у предложения")
        if not payload.values and definition.required:
            parent = CatalogProductAttributeValue
            if not await session.scalar(select(select(parent.attribute_id).where(
                parent.user_id == owner_id, parent.product_id == product_id, parent.attribute_id == attribute_id,
            ).exists())):
                raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Обязательная характеристика останется незаполненной")
        after = await _validate_attribute_values(session, definition, payload.values)
        change = await _replace_attribute_values(session, CatalogOfferAttributeValue, "offer_id", offer_id,
                                                 definition, after)
        if change is None:
            return offer
        offer.version += 1
        return await _save_offer_revision(session, offer, request_id, "edit", attribute_change=change)


# Верхние границы относятся к одной явно подтверждаемой операции.
_MAX_AXIS_COUNT = 16
_MAX_AXIS_OFFERS = 100
_MAX_AXIS_ASSIGNMENTS = _MAX_AXIS_COUNT * _MAX_AXIS_OFFERS
_AXIS_CHANGE_ACTION = "variant_axes"
_AXIS_UNCHECKED_DEPENDENCIES = ["marketplace_bindings", "bundles", "collections", "costs", "facts"]


def _axis_digest(value) -> str:
    payload = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True, default=str)
    return sha256(payload.encode("utf-8")).hexdigest()


def _axis_proposal(attribute_ids, offer_values):
    if (len(attribute_ids) > _MAX_AXIS_COUNT or len(set(attribute_ids)) != len(attribute_ids)
            or len(offer_values) > _MAX_AXIS_ASSIGNMENTS):
        raise CatalogDraftError("INVALID_VARIANT_AXES", "Набор осей или значений превышает предел либо содержит повторы")
    assignments = {(offer_id, attr_id): value for offer_id, attr_id, value in offer_values}
    if len(assignments) != len(offer_values):
        raise CatalogDraftError("INVALID_VARIANT_AXES", "Нельзя повторять значение одной оси у предложения")
    return assignments


def _axis_scope(statement, lock):
    return statement.with_for_update().execution_options(populate_existing=True) if lock else statement


def _require_axis_product_editable(product):
    if product.deleted_at is not None or product.kind != "variable" or product.status not in ("draft", "active"):
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")


async def _axis_product(session, owner_id, product_id, lock, *, lookup_receipt=False):
    await _require_active_seller(session, owner_id, lock=lock)
    product = await session.scalar(_axis_scope(
        select(CatalogProduct).where(CatalogProduct.user_id == owner_id, CatalogProduct.id == product_id), lock,
    ))
    if product is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    if not lookup_receipt:
        _require_axis_product_editable(product)
    return product


async def _axis_context(session, product, proposed_ids, assignments, lock, *, archived=False):
    axis, offer, definition, value, option = (
        CatalogProductVariantAxis, CatalogOffer, CatalogAttributeDefinition,
        CatalogOfferAttributeValue, CatalogAttributeOption,
    )
    owned_product = dict(user_id=product.user_id, product_id=product.id)
    previous = list(await session.scalars(_axis_scope(
        select(axis).filter_by(**owned_product).order_by(axis.position).limit(_MAX_AXIS_COUNT + 1), lock,
    )))
    current_ids = [item.attribute_id for item in previous]
    attributes = set(current_ids).union(proposed_ids)
    offers = list(await session.scalars(_axis_scope(
        select(offer).filter_by(**owned_product)
        .where(offer.deleted_at.is_(None), offer.status.in_(("archived",) if archived else ("draft", "active")))
        .order_by(offer.id).limit(_MAX_AXIS_OFFERS + 1), lock,
    )))
    if len(previous) > _MAX_AXIS_COUNT or (not archived and len(offers) > _MAX_AXIS_OFFERS):
        raise CatalogDraftError("INVALID_VARIANT_AXES", "Группа превышает предел одной операции")
    definitions = {d.id: d for d in await session.scalars(_axis_scope(
        select(definition).filter_by(user_id=product.user_id).where(definition.id.in_(attributes))
        .order_by(definition.id), lock,
    ))}
    # Недопустимые многозначные определения не участвуют даже в загрузке строк.
    single_attributes = {attr_id for attr_id, item in definitions.items() if not item.multiple and item.is_variant_axis}
    rows = {}
    offer_ids = {o.id for o in offers}
    for item in await session.scalars(_axis_scope(
        select(value).filter_by(user_id=product.user_id)
        .where(value.offer_id.in_(offer_ids), value.attribute_id.in_(single_attributes))
        .order_by(value.offer_id, value.attribute_id, value.position), lock,
    )):
        rows.setdefault((item.offer_id, item.attribute_id), []).append(item)
    option_ids = {v.option_id for v in assignments.values() if isinstance(v, CatalogAttributeOptionReference)}
    option_ids.update(item.option_id for group in rows.values() for item in group if item.option_id is not None)
    options = {o.id: o for o in await session.scalars(_axis_scope(
        select(option).filter_by(user_id=product.user_id).where(option.id.in_(option_ids))
        .order_by(option.id), lock,
    ))}
    return previous, offers, definitions, rows, options


def _axis_issue(code, message, *, attribute_id=None, offer_ids=(), blocking=True):
    return dict(code=code, message=message, attribute_id=attribute_id, offer_ids=list(offer_ids), blocking=blocking)


def _axis_value_tuple(row):
    return tuple(getattr(row, field) for field in _ATTRIBUTE_VALUE_COLUMNS)


def _axis_option_valid(option_id, attribute_id, options):
    return option_id is None or (option_id in options and options[option_id].attribute_id == attribute_id)


def _axis_checked_row(offer, definition, stored, explicit, options):
    if explicit is None:
        if not stored:
            raise CatalogDraftError("MISSING_AXIS_VALUE", "Заполните явное значение оси в предложении")
        if len(stored) != 1 or stored[0].value_type != definition.type:
            raise CatalogDraftError("INVALID_AXIS_VALUE", "Предложение содержит недопустимое значение оси")
        row = stored[0]
    else:
        typed = _parse_attribute_value(definition, explicit)
        row = CatalogOfferAttributeValue(
            user_id=offer.user_id, offer_id=offer.id, attribute_id=definition.id, value_type=definition.type,
            multiple=False, position=0, **dict(zip(_ATTRIBUTE_VALUE_COLUMNS, typed, strict=True)),
        )
    if not _axis_option_valid(row.option_id, definition.id, options):
        raise CatalogDraftError("INVALID_AXIS_VALUE", "Вариант не принадлежит характеристике")
    if row.value_type == "color" and row.option_id is None and not definition.allow_custom:
        raise CatalogDraftError("INVALID_AXIS_VALUE", "Пользовательский цвет не разрешён")
    _variant_axis_value(row)
    return row


def _axis_current_combination(offer, previous, rows):
    selected = [value for axis in previous for value in rows.get((offer.id, axis.attribute_id), ())]
    try:
        signature = catalog_offer_variant_signature(offer, previous, selected)
    except CatalogDraftError:
        signature = None
    values = {}
    for axis in previous:
        stored = rows.get((offer.id, axis.attribute_id), ())
        if len(stored) != 1:
            continue
        try:
            _variant_axis_value(stored[0])
        except CatalogDraftError:
            continue
        values[str(axis.attribute_id)] = _attribute_revision_value(_axis_value_tuple(stored[0]))
    return signature, values


def _axis_offer_preview(offer, previous, axes, definitions, rows, options, assignments):
    issues, changes, proposed = [], {}, []
    current_signature, current_values = _axis_current_combination(offer, previous, rows)
    for axis in axes:
        attr_id = axis.attribute_id
        definition = definitions.get(attr_id)
        if definition is None or definition.multiple or not definition.is_variant_axis:
            continue
        key = (offer.id, attr_id)
        stored = rows.get(key, ())
        try:
            target = _axis_checked_row(offer, definition, stored, assignments.get(key), options)
        except CatalogDraftError as exc:
            issues.append(_axis_issue(exc.code, str(exc), attribute_id=attr_id, offer_ids=[offer.id]))
            continue
        proposed.append(target)
        if key in assignments and [_axis_value_tuple(row) for row in stored] != [_axis_value_tuple(target)]:
            changes[attr_id] = _axis_value_tuple(target)
    signature = None
    if axes and len(proposed) == len(axes):
        signature = catalog_offer_variant_signature(offer, axes, proposed)
    return dict(
        offer_id=offer.id, sku=offer.sku, version=offer.version, status=offer.status,
        current_signature=current_signature, proposed_signature=signature, current_values=current_values,
        proposed_values={str(row.attribute_id): _attribute_revision_value(_axis_value_tuple(row)) for row in proposed},
    ), issues, changes


def _axis_snapshot(product, previous, offers, definitions, rows, options):
    return [
        [product.id, product.version, product.status, product.kind],
        [[a.attribute_id, a.position] for a in previous],
        [[o.id, o.version, o.status, o.sku, o.variant_signature] for o in offers],
        [[d.id, d.type, d.multiple, d.is_variant_axis, d.allow_custom, d.allow_offer_override,
          d.required, d.slug, d.unit, d.sort_order] for d in sorted(definitions.values(), key=lambda d: d.id)],
        [[key, [[r.position, r.value_type, r.multiple, *_axis_value_tuple(r)] for r in group]]
         for key, group in sorted(rows.items())],
        [[o.id, o.attribute_id, o.code, o.label, o.color_hex] for o in sorted(options.values(), key=lambda o: o.id)],
    ]


def _axis_assignment_snapshot(assignments):
    return [
        [offer_id, attr_id, value.model_dump(mode="json") if isinstance(value, CatalogAttributeOptionReference) else value]
        for (offer_id, attr_id), value in sorted(assignments.items())
    ]


def _axis_build_preview(product, attribute_ids, assignments, context):
    previous, offers, definitions, rows, options = context
    current_ids = [axis.attribute_id for axis in previous]
    target_set, current_set = set(attribute_ids), set(current_ids)
    added = [attr_id for attr_id in attribute_ids if attr_id not in current_set]
    removed = [attr_id for attr_id in current_ids if attr_id not in target_set]
    issues = []
    if offers and not attribute_ids:
        issues.append(_axis_issue("INVALID_VARIANT_AXES", "В существующей группе нужна хотя бы одна ось"))
    for attr_id in attribute_ids:
        definition = definitions.get(attr_id)
        if definition is None or definition.multiple or not definition.is_variant_axis:
            issues.append(_axis_issue("INVALID_VARIANT_AXIS", "Характеристика недоступна как одиночная ось",
                                      attribute_id=attr_id))
    known_offers = {offer.id for offer in offers}
    for offer_id, attr_id in sorted(assignments):
        if offer_id not in known_offers or attr_id not in target_set:
            issues.append(_axis_issue("INVALID_AXIS_ASSIGNMENT", "Назначение не входит в набор осей и предложений",
                                      attribute_id=attr_id, offer_ids=[offer_id]))
    for attr_id in removed:
        definition = definitions[attr_id]
        blocked = [offer.id for offer in offers if rows.get((offer.id, attr_id)) and not definition.allow_offer_override]
        if blocked:
            issues.append(_axis_issue(
                "OFFER_OVERRIDE_POLICY_CONFLICT", "Сохранённые значения нельзя использовать как обычные переопределения",
                attribute_id=attr_id, offer_ids=blocked,
            ))

    axes = [CatalogProductVariantAxis(user_id=product.user_id, product_id=product.id, attribute_id=attr_id,
                                     position=position, axis_enabled=True)
            for position, attr_id in enumerate(attribute_ids)]
    items, signatures, changes = [], {}, {}
    for offer in offers:
        item, item_issues, item_changes = _axis_offer_preview(
            offer, previous, axes, definitions, rows, options, assignments,
        )
        items.append(item)
        issues.extend(item_issues)
        if item_changes:
            changes[offer.id] = item_changes
        if item["proposed_signature"] is not None:
            signatures.setdefault(item["proposed_signature"], []).append(offer.id)
    for duplicates in signatures.values():
        if len(duplicates) > 1:
            issues.append(_axis_issue("DUPLICATE_VARIANT_COMBINATION", "У предложений совпадают комбинации осей",
                                      offer_ids=duplicates))

    digest = _axis_digest(["catalog.axes.preview.v1", _axis_snapshot(product, *context),
                           attribute_ids, _axis_assignment_snapshot(assignments)])
    return dict(
        product_id=product.id, product_version=product.version, current_axis_ids=current_ids,
        proposed_axis_ids=attribute_ids, added_axis_ids=added, removed_axis_ids=removed,
        reordered=([a for a in current_ids if a in target_set] != [a for a in attribute_ids if a in current_set]),
        offers=items, conflicts=issues, can_apply=not any(i["blocking"] for i in issues), preview_token=digest,
        unchecked_dependencies=list(_AXIS_UNCHECKED_DEPENDENCIES),
    ), axes, changes


def _axis_archived_preview(axes, archive_context, live_preview):
    previous, offers, definitions, rows, options = archive_context
    if not offers:
        return [], []
    items, warnings = [], []
    if len(offers) > _MAX_AXIS_OFFERS:
        warnings.append(_axis_issue("ARCHIVED_OFFERS_TRUNCATED", "Показаны первые 100 архивных предложений",
                                    blocking=False))
    removed = set(live_preview["removed_axis_ids"])
    signatures = {}
    for item in live_preview["offers"]:
        if item["proposed_signature"] is not None:
            signatures.setdefault(item["proposed_signature"], []).append((item["offer_id"], False))
    for offer in offers[:_MAX_AXIS_OFFERS]:
        item, issues, _ = _axis_offer_preview(offer, previous, axes, definitions, rows, options, {})
        items.append(item)
        warnings.extend(issue | {"blocking": False} for issue in issues)
        for attribute_id in sorted(removed):
            if rows.get((offer.id, attribute_id)) and not definitions[attribute_id].allow_offer_override:
                warnings.append(_axis_issue(
                    "OFFER_OVERRIDE_POLICY_CONFLICT", "При восстановлении сохранённое значение требует разрешения",
                    attribute_id=attribute_id, offer_ids=[offer.id], blocking=False,
                ))
        if item["proposed_signature"] is not None:
            signatures.setdefault(item["proposed_signature"], []).append((offer.id, True))
    for matches in signatures.values():
        if len(matches) > 1 and any(archived for _, archived in matches):
            warnings.append(_axis_issue(
                "DUPLICATE_VARIANT_COMBINATION", "При восстановлении возможен конфликт комбинаций",
                offer_ids=[offer_id for offer_id, _ in matches], blocking=False,
            ))
    return items, warnings


async def preview_catalog_variant_axes(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, attribute_ids: list[UUID],
    offer_values: list[tuple],
) -> dict:
    """Рассчитывает последствия без изменений модели и истории."""
    assignments = _axis_proposal(attribute_ids, offer_values)
    with session.no_autoflush:
        product = await _axis_product(session, owner_id, product_id, False)
        context = await _axis_context(session, product, attribute_ids, assignments, False)
        archived = await _axis_context(session, product, attribute_ids, {}, False, archived=True)
    preview, axes, _ = _axis_build_preview(product, attribute_ids, assignments, context)
    preview["archived_offers"], preview["warnings"] = _axis_archived_preview(axes, archived, preview)
    return preview


async def _axis_previous_receipt(session, product, idempotency_key, command_digest):
    saved = await session.get(CatalogVariantAxisReceipt, (product.user_id, product.id, idempotency_key))
    if saved is not None:
        return _axis_replay(saved.command_digest, command_digest, saved.result)
    # Действующие квитанции из неизменяемой истории остаются пригодны после обновления.
    revision = CatalogProductRevision
    receipt = await session.scalar(select(revision.snapshot["variant_axis_change"]).where(
        revision.user_id == product.user_id, revision.product_id == product.id, revision.action == _AXIS_CHANGE_ACTION,
        revision.snapshot["variant_axis_change"]["idempotency_key"].astext == str(idempotency_key),
    ))
    if receipt is None:
        return None
    return _axis_replay(receipt["command_digest"], command_digest, receipt["result"])


def _axis_replay(saved_digest, command_digest, result):
    if saved_digest != command_digest:
        raise CatalogDraftError("IDEMPOTENCY_CONFLICT", "Ключ уже использован для другого изменения осей")
    return dict(product_version=result["product_version"], axis_ids=[UUID(value) for value in result["axis_ids"]],
                changed_offer_ids=[UUID(value) for value in result["changed_offer_ids"]], replayed=True)


async def _axis_save_values(session, definitions, rows, changes):
    audit, pending = {}, []
    for offer_id, values in changes.items():
        for attr_id, typed in values.items():
            previous = rows.get((offer_id, attr_id), ())
            audit.setdefault(offer_id, []).append(_attribute_changes(
                attr_id, [_axis_value_tuple(row) for row in previous], [typed],
            ))
            for row in previous:
                await session.delete(row)
            pending.extend(_new_attribute_rows(CatalogOfferAttributeValue, "offer_id", offer_id,
                                               definitions[attr_id], [typed]))
    # Позиция входит в PK: удаляем прежние строки до вставки той же позиции.
    if pending:
        await session.flush()
        session.add_all(pending)
        await session.flush()
    return audit


async def _axis_save_changes(
    session, product, request_id, idempotency_key, command_digest, preview, axes, context, changes,
):
    _, offers, definitions, rows, _ = context
    previous_ids = preview["current_axis_ids"]
    next_ids = preview["proposed_axis_ids"]
    signatures = {item["offer_id"]: item["proposed_signature"] for item in preview["offers"]}
    affected = [offer for offer in offers if offer.id in changes or offer.variant_signature != signatures[offer.id]]
    if next_ids == previous_ids and not affected:
        return dict(product_version=product.version, axis_ids=next_ids, changed_offer_ids=[], replayed=False)

    # Частичный уникальный индекс немедленный: сначала освобождаем старые подписи
    # только у меняемых активных предложений, затем сохраняем окончательные.
    originals = {offer.id: offer.variant_signature for offer in affected}
    for offer in affected:
        if offer.status == "active" and offer.variant_signature != signatures[offer.id]:
            offer.variant_signature = None
    await session.flush()

    if next_ids != previous_ids:
        axis = CatalogProductVariantAxis
        await session.execute(delete(axis).where(axis.user_id == product.user_id, axis.product_id == product.id))
        session.add_all(axes)
        await session.flush()

    audit = await _axis_save_values(session, definitions, rows, changes)
    for offer in affected:
        offer.variant_signature = signatures[offer.id]
        offer.version += 1
        await _save_offer_revision(session, offer, request_id, _AXIS_CHANGE_ACTION, variant_axis_change={
            "signature_before": originals[offer.id], "signature_after": offer.variant_signature,
            "attribute_changes": audit.get(offer.id, []),
        })

    product.version += 1
    result = dict(product_version=product.version, axis_ids=next_ids,
                  changed_offer_ids=[offer.id for offer in affected], replayed=False)
    await _append_revision(session, product, request_id, _AXIS_CHANGE_ACTION, variant_axis_change={
        "before": [str(value) for value in previous_ids], "after": [str(value) for value in next_ids],
        "idempotency_key": str(idempotency_key), "command_digest": command_digest,
        "changed_offer_ids": [str(offer.id) for offer in affected],
        "result": dict(product_version=product.version, axis_ids=[str(value) for value in next_ids],
                       changed_offer_ids=[str(offer.id) for offer in affected]),
    })
    return result


async def apply_catalog_variant_axes(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, attribute_ids: list[UUID], offer_values: list[tuple],
    request_id: UUID, preview_token: str, idempotency_key: UUID,
) -> dict:
    """Повторно проверяет снимок под блокировками и применяет изменения атомарно."""
    _require_request_id(request_id)
    _require_request_id(idempotency_key)
    if not isinstance(preview_token, str) or not re.fullmatch(r"[a-f0-9]{64}", preview_token):
        raise CatalogDraftError("INVALID_VARIANT_AXES", "Нужен снимок предпросмотра")
    assignments = _axis_proposal(attribute_ids, offer_values)
    command_digest = _axis_digest(["catalog.axes.apply.v1", preview_token, attribute_ids,
                                   _axis_assignment_snapshot(assignments)])
    try:
        async with session.begin_nested():
            # Текущий продавец → товар → предложения в порядке UUID → справочник и значения.
            product = await _axis_product(session, owner_id, product_id, True, lookup_receipt=True)
            replay = await _axis_previous_receipt(session, product, idempotency_key, command_digest)
            if replay is not None:
                return replay
            _require_axis_product_editable(product)
            context = await _axis_context(session, product, attribute_ids, assignments, True)
            preview, axes, changes = _axis_build_preview(product, attribute_ids, assignments, context)
            if preview["preview_token"] != preview_token:
                raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр", product.version)
            if not preview["can_apply"]:
                raise CatalogDraftError("AXIS_CHANGE_CONFLICT", "Сначала устраните конфликты предпросмотра")
            result = await _axis_save_changes(
                session, product, request_id, idempotency_key, command_digest, preview, axes, context, changes,
            )
            session.add(CatalogVariantAxisReceipt(
                user_id=owner_id, product_id=product.id, idempotency_key=idempotency_key, command_digest=command_digest,
                result=dict(product_version=result["product_version"], axis_ids=[str(v) for v in result["axis_ids"]],
                            changed_offer_ids=[str(v) for v in result["changed_offer_ids"]]),
            ))
            await session.flush()
            return result
    except IntegrityError as exc:
        if _catalog_constraint_name(exc) in ("uq_catalog_offers_active_variant_signature", "uq_catalog_pva_position"):
            raise CatalogDraftError("VERSION_CONFLICT", "Комбинации изменились, повторите предпросмотр") from None
        raise
