"""Предпросмотр преобразования simple → variable без создания или записи сущностей."""

from uuid import UUID

from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from models.catalog import CatalogOffer, CatalogProduct
from services.catalog_draft_common import (
    CatalogDraftError, _catalog_offer_counts, _own_products, _require_active_seller,
)
from services.catalog_variant_axes_service import (
    _AXIS_UNCHECKED_DEPENDENCIES, _axis_issue, _axis_proposal, preview_axis_impact,
)


async def preview_simple_to_variable(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, expected_version: int,
    expected_offer: tuple[UUID, int] | None, attribute_ids: list[UUID], offer_values: list[tuple],
) -> dict:
    """Снимок локального плана; вызов HTTP обеспечивает REPEATABLE READ READ ONLY."""
    assignments = _axis_proposal(attribute_ids, offer_values)
    with session.no_autoflush:
        await _require_active_seller(session, owner_id, lock=False)
        counts = _catalog_offer_counts()
        row = (await session.execute(
            _own_products(owner_id).where(CatalogProduct.id == product_id)
            .with_only_columns(CatalogProduct, counts.c.draft, counts.c.active, counts.c.archived, counts.c.deleted)
            .join(counts, true())
        )).one_or_none()
        if row is None:
            raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
        product = row[0]
        if product.kind != "simple" or product.status not in ("draft", "active"):
            raise CatalogDraftError("INVALID_CONVERSION_SOURCE", "Выберите простой черновой или активный товар")
        if product.version != expected_version:
            raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр", product.version)

        offers_by_status = {state: getattr(row, state) for state in ("draft", "active", "archived", "deleted")}
        result = dict(
            product_id=product.id, product_version=product.version, product_status=product.status,
            current_kind="simple", proposed_kind="variable", offers_by_status=offers_by_status,
            retained_offer=None, stored_variant_signature=None, current_axis_ids=None, proposed_axis_ids=attribute_ids,
            archived_offers=[], conflicts=[], warnings=[], axis_preview_performed=False, locally_ready=False,
            execution_supported=False, can_apply=False, marketplace_operation_performed=False,
            unchecked_dependencies=[*_AXIS_UNCHECKED_DEPENDENCIES, "prices", "stocks", "media", "categories"],
        )
        if row.draft + row.active != 1:
            if expected_offer is not None:
                raise CatalogDraftError("OFFERS_CHANGED", "Набор предложений изменился, повторите предпросмотр")
            result["conflicts"].append(_axis_issue(
                "OFFER_COUNT_INVALID", "Нужно ровно одно неудалённое черновое или активное предложение",
            ))
            return result

        offer = await session.scalar(select(CatalogOffer).where(
            CatalogOffer.user_id == owner_id, CatalogOffer.product_id == product.id,
            CatalogOffer.deleted_at.is_(None), CatalogOffer.status.in_(("draft", "active")),
        ))
        if offer is None or (expected_offer is not None and expected_offer != (offer.id, offer.version)):
            raise CatalogDraftError("OFFERS_CHANGED", "Предложение изменилось, повторите предпросмотр")
        if offer.status != product.status:
            result["conflicts"].append(_axis_issue(
                "OFFER_STATUS_MISMATCH", "Состояние предложения не соответствует состоянию карточки",
                offer_ids=[offer.id],
            ))
        impact = await preview_axis_impact(session, product, attribute_ids, assignments)
        result.update(
            retained_offer=impact["offers"][0], stored_variant_signature=offer.variant_signature,
            current_axis_ids=impact["current_axis_ids"], archived_offers=impact["archived_offers"],
            warnings=impact["warnings"], axis_preview_performed=True,
        )
        if impact["current_axis_ids"] or offer.variant_signature is not None:
            result["conflicts"].append(_axis_issue(
                "SIMPLE_VARIANT_STATE_CONFLICT", "У простого товара уже есть оси или сохранённая подпись",
                offer_ids=[offer.id],
            ))
        result["conflicts"].extend(impact["conflicts"])
        # Локальная диагностика не подтверждает доступность полного преобразования.
        result["locally_ready"] = not any(issue["blocking"] for issue in result["conflicts"])
        return result
