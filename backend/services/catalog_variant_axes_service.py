"""Управление осями вариативности: чтение, подпись, предпросмотр и атомарное применение."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import re
from uuid import UUID

from sqlalchemy import delete, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.catalog import (
    CatalogAttributeDefinition, CatalogAttributeOption, CatalogOffer, CatalogOfferAttributeValue,
    CatalogProduct, CatalogProductRevision, CatalogProductVariantAxis, CatalogVariantAxisReceipt,
)
from schemas.catalog import CatalogAttributeOptionReference
from services.catalog_draft_common import (
    CatalogDraftError, _ATTRIBUTE_VALUE_COLUMNS, _append_revision, _attribute_changes, _attribute_revision_value,
    _catalog_constraint_name, _new_attribute_rows, _own_products, _parse_attribute_value, _require_active_seller,
    _require_request_id, _save_offer_revision, _validate_page,
)


# Верхние границы относятся к одной явно подтверждаемой операции.
_MAX_AXIS_COUNT = 16
_MAX_AXIS_OFFERS = 100
_MAX_AXIS_ASSIGNMENTS = _MAX_AXIS_COUNT * _MAX_AXIS_OFFERS
_AXIS_CHANGE_ACTION = "variant_axes"
_AXIS_UNCHECKED_DEPENDENCIES = ["marketplace_bindings", "bundles", "collections", "costs", "facts"]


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
        return await preview_axis_impact(session, product, attribute_ids, assignments)


async def preview_axis_impact(session, product, attribute_ids, assignments):
    """Общий расчёт локальных последствий для уже авторизованной карточки."""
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
