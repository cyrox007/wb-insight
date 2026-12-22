"""Явное пакетное создание локальных комбинаций черновой вариативной карточки."""

from uuid import UUID, uuid4

from sqlalchemy import func, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.catalog import CatalogOffer, CatalogProductRevision
from schemas.catalog import CatalogCombinationProposal
from services.catalog_draft_common import (
    CatalogDraftError, _append_revision, _attribute_revision_value, _catalog_constraint_name,
    _require_request_id, _save_offer_revision,
)
from services.catalog_draft_service import _normalize_offer_sku
from services.catalog_variant_axes_service import (
    _MAX_AXIS_OFFERS, _axis_checked_row, _axis_context, _axis_current_combination,
    _axis_digest, _axis_product, _axis_snapshot, _axis_value_tuple,
    catalog_offer_variant_signature,
)

_ACTION = "create_combinations"


def _issue(code, message, index=None):
    return dict(code=code, message=message, index=index)


def _require_draft(product):
    if product.deleted_at is not None or product.kind != "variable" or product.status != "draft":
        raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Выберите вариативную карточку-черновик")


async def _build_plan(session, product, proposal, *, lock):
    # UUID-кандидаты нужны только валидатору строк. В токен включаем стабильный запрос,
    # а не временные идентификаторы; до подтверждения они нигде не сохраняются.
    candidates = [
        CatalogOffer(id=uuid4(), user_id=product.user_id, product_id=product.id, sku=_normalize_offer_sku(item.sku))
        for item in proposal.items
    ]
    assignments = {(offer.id, value.attribute_id): value.value
                   for offer, item in zip(candidates, proposal.items, strict=True) for value in item.values}
    context = await _axis_context(session, product, [], assignments, lock)
    axes, offers, definitions, rows, options = context
    axis_ids = [axis.attribute_id for axis in axes]
    normalized = (await session.execute(select(*(func.lower(literal(offer.sku)) for offer in candidates)))).one()
    occupied_skus = set(await session.scalars(select(CatalogOffer.sku_normalized).where(
        CatalogOffer.user_id == product.user_id, CatalogOffer.sku_normalized.in_(list(normalized)),
    )))
    conflicts, signatures, seen_skus, preview_items, prepared = [], set(), set(), [], []
    if not axes:
        conflicts.append(_issue("INVALID_VARIANT_AXES", "Выберите оси карточки"))
    if len(offers) + len(candidates) > _MAX_AXIS_OFFERS:
        conflicts.append(_issue("COMBINATION_LIMIT", "Группа не может превышать предел одной операции"))
    for offer in offers:
        signature, _ = _axis_current_combination(offer, axes, rows)
        if signature is None or signature in signatures:
            conflicts.append(_issue("EXISTING_COMBINATION_CONFLICT", "Сначала исправьте существующие комбинации"))
        if signature is not None:
            signatures.add(signature)
    for index, (candidate, item, sku) in enumerate(zip(candidates, proposal.items, normalized, strict=True)):
        if sku in occupied_skus or sku in seen_skus:
            conflicts.append(_issue("SKU_CONFLICT", "Такой SKU уже есть в каталоге или запросе", index))
        seen_skus.add(sku)
        supplied = {value.attribute_id: value.value for value in item.values}
        selected, signature = [], None
        try:
            if len(supplied) != len(item.values) or set(supplied) != set(axis_ids):
                raise CatalogDraftError("INVALID_AXIS_ASSIGNMENT", "Заполните ровно по одному значению каждой выбранной оси")
            for axis in axes:
                definition = definitions.get(axis.attribute_id)
                if definition is None or definition.multiple or not definition.is_variant_axis:
                    raise CatalogDraftError("INVALID_VARIANT_AXIS", "Характеристика недоступна как одиночная ось")
                selected.append(_axis_checked_row(candidate, definition, (), supplied[axis.attribute_id], options))
            signature = catalog_offer_variant_signature(candidate, axes, selected)
            if signature in signatures:
                conflicts.append(_issue("DUPLICATE_VARIANT_COMBINATION", "Такая комбинация уже существует или повторена в запросе", index))
            signatures.add(signature)
        except CatalogDraftError as exc:
            conflicts.append(_issue(exc.code, str(exc), index))
        preview_items.append(dict(index=index, sku=candidate.sku, signature=signature))
        prepared.append((candidate, selected, signature))
    payload = proposal.model_dump(mode="json", include={"expected_version", "items"})
    token = _axis_digest(["catalog.combinations.preview.v1", _axis_snapshot(product, *context), payload, sorted(occupied_skus)])
    return dict(product_version=product.version, axis_ids=axis_ids, items=preview_items,
                conflicts=conflicts, preview_token=token, can_apply=not conflicts,
                marketplace_operation_performed=False), prepared


async def preview_catalog_combinations(session: AsyncSession, *, owner_id: UUID, product_id: UUID,
                                       proposal: CatalogCombinationProposal):
    with session.no_autoflush:
        product = await _axis_product(session, owner_id, product_id, False)
        _require_draft(product)
        if product.version != proposal.expected_version:
            raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр", product.version)
        preview, _ = await _build_plan(session, product, proposal, lock=False)
        return preview


async def _previous_receipt(session, product, key, digest):
    revision = CatalogProductRevision
    receipt = await session.scalar(select(revision.snapshot["combination_create"]).where(
        revision.user_id == product.user_id, revision.product_id == product.id, revision.action == _ACTION,
        revision.snapshot["combination_create"]["idempotency_key"].astext == str(key),
    ))
    if receipt is None:
        return None
    if receipt["command_digest"] != digest:
        raise CatalogDraftError("IDEMPOTENCY_CONFLICT", "Ключ уже использован для другого набора комбинаций")
    return receipt["result"] | {"replayed": True}


async def apply_catalog_combinations(session: AsyncSession, *, owner_id: UUID, product_id: UUID, proposal,
                                     request_id: UUID):
    _require_request_id(request_id)
    digest = _axis_digest(["catalog.combinations.apply.v1", proposal.model_dump(mode="json")])
    try:
        async with session.begin_nested():
            product = await _axis_product(session, owner_id, product_id, True, lookup_receipt=True)
            saved = await _previous_receipt(session, product, proposal.idempotency_key, digest)
            if saved is not None:
                return saved
            _require_draft(product)
            if product.version != proposal.expected_version:
                raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр", product.version)
            preview, prepared = await _build_plan(session, product, proposal, lock=True)
            if preview["preview_token"] != proposal.preview_token:
                raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр", product.version)
            if not preview["can_apply"]:
                raise CatalogDraftError("COMBINATION_CONFLICT", "Сначала устраните конфликты предпросмотра")
            created = []
            for offer, values, signature in prepared:
                offer.variant_signature = signature
                session.add(offer)
                await session.flush()
                session.add_all(values)
                snapshot = {"signature": signature, "values": {
                    str(row.attribute_id): _attribute_revision_value(_axis_value_tuple(row)) for row in values
                }}
                await _save_offer_revision(session, offer, request_id, "create", combination_create=snapshot)
                created.append({"id": str(offer.id), "sku": offer.sku, "version": offer.version, "signature": signature})
            product.version += 1
            result = dict(product_version=product.version, created=created, marketplace_operation_performed=False)
            await _append_revision(session, product, request_id, _ACTION, combination_create={
                "idempotency_key": str(proposal.idempotency_key), "command_digest": digest, "result": result,
            })
            return result | {"replayed": False}
    except IntegrityError as exc:
        if _catalog_constraint_name(exc) in ("uq_catalog_offers_owner_sku", "uq_catalog_offers_active_variant_signature"):
            raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр") from None
        raise
