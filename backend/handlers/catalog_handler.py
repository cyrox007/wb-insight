"""Локальный каталог черновиков, без публикации и запросов на площадки."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import Database
from core.dependencies import get_db_session
from core.middleware import auth_middle
from schemas.catalog import (
    CatalogActivationCommand, CatalogActivationPreview, CatalogActivationResult, CatalogArchivePreview, CatalogArchiveResult, CatalogDeletePreview, CatalogDraftCreate, CatalogDraftPage, CatalogDraftPatch,
    CatalogAttributeDefinitionCreate, CatalogAttributeDefinitionCreated, CatalogAttributeDefinitionPage, CatalogAttributeOptionPage, CatalogDraftQuery, CatalogDraftResult,
    CatalogEffectiveOfferAttributePage, CatalogOfferAttributeCommand, CatalogOfferDraftCreate, CatalogOfferDraftPage, CatalogOfferDraftPatch, CatalogOfferDraftResult, CatalogOfferRevisionPage,
    CatalogVariantAxesApplied, CatalogVariantAxesConfirm, CatalogVariantAxesPreview, CatalogVariantAxesProposal,
    CatalogSimpleVariantProposal, CatalogSimpleVariantPreview,
    CatalogCombinationProposal, CatalogCombinationConfirm, CatalogCombinationPreview, CatalogCombinationApplied,
    CatalogPageQuery, CatalogProductAttributeCommand, CatalogProductAttributePage, CatalogProductResult, CatalogProductRevisionPage, CatalogProductVersionCommand, CatalogSoftDeleteResult, CatalogVariantAxisPage,
)
from services.catalog_draft_service import (
    CatalogDraftError, activate_catalog_draft, catalog_list_limit_types, catalog_write_limit_types, has_catalog_tariff_access, archive_catalog_draft, create_catalog_draft, create_catalog_offer_draft, list_catalog_drafts,
    create_catalog_attribute_definition, list_catalog_attribute_definitions, list_catalog_attribute_options, list_catalog_offer_attributes, list_catalog_offer_drafts, list_catalog_offer_revisions, list_effective_catalog_offer_attributes, list_catalog_product_attributes, list_catalog_product_revisions,
    preview_catalog_draft_activation, preview_catalog_draft_archive, preview_catalog_draft_delete,
    read_catalog_product, restore_catalog_draft, set_catalog_draft_offer_attribute, set_catalog_draft_product_attribute, soft_delete_catalog_draft, update_catalog_draft, update_catalog_offer_draft,
)
from services.catalog_variant_axes_service import (
    apply_catalog_variant_axes, list_catalog_variant_axes, preview_catalog_variant_axes,
)
from services.catalog_product_conversion_service import preview_simple_to_variable
from services.catalog_combination_service import apply_catalog_combinations, preview_catalog_combinations
from schemas.catalog_categories import (
    CategoryFields, CategoryMove, CategoryResult, CategoryArchivePreview, ProductCategoryCommand, ProductCategoryResult,
    CategoryAttributeCommand, CategoryAttributeApplyCommand, CategoryAttributeRuleResult, CategoryAttributeResolution, CategoryAttributeImpact, CategoryAttributeApplied,
)
from services import catalog_category_service as category_service
from services import catalog_category_attribute_service as category_attributes
from utils.responce_helps import response_error


router = APIRouter(prefix="/catalog/products", tags=["Catalog"])
attribute_router = APIRouter(prefix="/catalog/attributes", tags=["Catalog"])
category_router = APIRouter(prefix="/catalog/categories", tags=["Catalog"])
_STATUS_BY_CODE = {
    "CATALOG_FORBIDDEN": status.HTTP_403_FORBIDDEN,
    "CATEGORY_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "CATEGORY_SLUG_CONFLICT": status.HTTP_409_CONFLICT,
    "CATEGORY_DEPENDENCIES": status.HTTP_409_CONFLICT,
    "INACTIVE_PRODUCT_CATEGORY": status.HTTP_409_CONFLICT,
    "OFFER_OVERRIDE_FORBIDDEN": status.HTTP_403_FORBIDDEN,
    "ATTRIBUTE_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "OFFER_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "PRODUCT_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "VERSION_CONFLICT": status.HTTP_409_CONFLICT,
    "OFFERS_CHANGED": status.HTTP_409_CONFLICT,
    "IDEMPOTENCY_CONFLICT": status.HTTP_409_CONFLICT,
    "INVALID_OFFER_SNAPSHOT": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "PRODUCT_NOT_DRAFT": status.HTTP_409_CONFLICT,
    "PRODUCT_ALREADY_DELETED": status.HTTP_409_CONFLICT,
    "PRODUCT_NOT_READY": status.HTTP_409_CONFLICT,
    "PRODUCT_NOT_RESTORABLE": status.HTTP_409_CONFLICT,
    "SKU_CONFLICT": status.HTTP_409_CONFLICT,
    "ATTRIBUTE_SLUG_CONFLICT": status.HTTP_409_CONFLICT,
}


async def _catalog_actor_with_limits(
    request: Request, session: AsyncSession, limit_types: tuple[str, ...],
) -> UUID:
    if not limit_types:
        raise HTTPException(status_code=404, detail="Маршрут недоступен")
    await auth_middle(request)
    identity = request.state.user
    if identity.get("type") != "access":
        raise HTTPException(status_code=403, detail="Каталог доступен только продавцу")
    try:
        user_id = UUID(str(identity.get("sub")))
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Недействительная сессия") from None
    if await has_catalog_tariff_access(session, user_id, limit_types):
        return user_id
    raise HTTPException(
        status_code=403,
        detail={"code": "CATALOG_FORBIDDEN", "message": "Тариф не разрешает доступ к каталогу"},
    )


async def _catalog_actor(
    request: Request,
    session: AsyncSession = Depends(get_db_session, scope="function"),
) -> UUID:
    return await _catalog_actor_with_limits(
        request, session, catalog_write_limit_types(),
    )


async def _catalog_preview_session() -> AsyncIterator[AsyncSession]:
    # Не используем общий HTTP-сеанс: соседние зависимости могут уже читать из него.
    # Фабрика остаётся общей (в том числе для изолированных PostgreSQL-тестов).
    async with Database.sessionmaker()() as session:
        async with session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            yield session


async def _catalog_preview_actor(
    request: Request,
    session: AsyncSession = Depends(_catalog_preview_session, scope="function"),
) -> UUID:
    return await _catalog_actor(request, session)


async def _catalog_list_actor(
    request: Request,
    session: AsyncSession = Depends(get_db_session, scope="function"),
) -> UUID:
    # Право просмотра не наследуется командами; прежний доступ редактора сохранён.
    return await _catalog_actor_with_limits(request, session, catalog_list_limit_types())


async def _catalog_resolution_actor(
    request: Request,
    session: AsyncSession = Depends(_catalog_preview_session, scope="function"),
) -> UUID:
    # Только диагностическое GET: тот же тариф чтения, согласованный снимок.
    return await _catalog_list_actor(request, session)


def _draft_error(exc: CatalogDraftError) -> JSONResponse:
    details = {} if exc.current_version is None else {"current_version": exc.current_version}
    return JSONResponse(
        status_code=_STATUS_BY_CODE.get(exc.code, status.HTTP_422_UNPROCESSABLE_CONTENT),
        content=response_error(code=exc.code, message=str(exc), details=details),
    )


@attribute_router.post(
    "", response_model=CatalogAttributeDefinitionCreated, status_code=status.HTTP_201_CREATED,
)
async def create_attribute_definition(
    payload: CatalogAttributeDefinitionCreate,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await create_catalog_attribute_definition(session, owner_id=owner_id, payload=payload)
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        return _draft_error(exc)


@attribute_router.get("", response_model=CatalogAttributeDefinitionPage)
async def list_attribute_definitions(
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_attribute_definitions(
            session, owner_id=owner_id, limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@attribute_router.get("/{attribute_id}/options", response_model=CatalogAttributeOptionPage)
async def list_attribute_options(
    attribute_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_attribute_options(
            session, owner_id=owner_id, attribute_id=attribute_id, limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("", response_model=CatalogDraftPage)
async def list_products(
    query: Annotated[CatalogDraftQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_list_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_drafts(
            session, owner_id=owner_id, limit=query.limit, offset=query.offset, kind=query.kind, q=query.q,
            status=query.status,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}", response_model=CatalogProductResult)
async def read_product(
    product_id: UUID,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await read_catalog_product(session, owner_id=owner_id, product_id=product_id)
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.put("/{product_id}/attributes/{attribute_id}", response_model=CatalogDraftResult)
async def set_product_attribute(
    product_id: UUID,
    attribute_id: UUID,
    payload: CatalogProductAttributeCommand,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        product = await set_catalog_draft_product_attribute(
            session, owner_id=owner_id, product_id=product_id, attribute_id=attribute_id,
            request_id=uuid4(), payload=payload,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return product
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/revisions", response_model=CatalogProductRevisionPage, response_model_exclude_unset=True)
async def list_product_revisions(
    product_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_product_revisions(
            session, owner_id=owner_id, product_id=product_id, limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/activation-preview", response_model=CatalogActivationPreview)
async def preview_activation(
    product_id: UUID,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await preview_catalog_draft_activation(session, owner_id=owner_id, product_id=product_id)
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/archive-preview", response_model=CatalogArchivePreview)
async def preview_archive(
    product_id: UUID,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await preview_catalog_draft_archive(session, owner_id=owner_id, product_id=product_id)
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/preview-delete", response_model=CatalogDeletePreview)
async def preview_delete(
    product_id: UUID,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await preview_catalog_draft_delete(session, owner_id=owner_id, product_id=product_id)
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("/{product_id}/soft-delete", response_model=CatalogSoftDeleteResult)
async def soft_delete_product(
    product_id: UUID,
    payload: CatalogProductVersionCommand,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        deleted = await soft_delete_catalog_draft(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
            expected_version=payload.expected_version,
        )
        return {
            "id": deleted.id, "status": deleted.status, "version": deleted.version,
            "deleted_at": deleted.deleted_at,
            "physical_delete_performed": False,
            "marketplace_operation_performed": False,
            "history_preserved": True,
        }
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("/{product_id}/activate", response_model=CatalogActivationResult)
async def activate_product(
    product_id: UUID,
    payload: CatalogActivationCommand,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        product, offer = await activate_catalog_draft(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
            expected_version=payload.expected_version,
            offers_snapshot=[(item.id, item.version) for item in payload.offers_snapshot],
        )
        return {
            "id": product.id, "status": product.status, "version": product.version,
            "offer_id": offer.id, "offer_version": offer.version,
            "marketplace_operation_performed": False,
        }
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("/{product_id}/archive", response_model=CatalogArchiveResult)
async def archive_product(
    product_id: UUID,
    payload: CatalogProductVersionCommand,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        archived = await archive_catalog_draft(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
            expected_version=payload.expected_version,
        )
        return {
            "id": archived.id, "status": archived.status, "version": archived.version,
            "marketplace_operation_performed": False,
        }
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("/{product_id}/restore", response_model=CatalogDraftResult)
async def restore_product(
    product_id: UUID,
    payload: CatalogProductVersionCommand,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        return await restore_catalog_draft(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
            expected_version=payload.expected_version,
        )
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("", response_model=CatalogDraftResult, status_code=201)
async def create_product(
    payload: CatalogDraftCreate,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        return await create_catalog_draft(
            session, owner_id=owner_id, request_id=uuid4(), fields=payload.model_dump(exclude_unset=True),
        )
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.patch("/{product_id}", response_model=CatalogDraftResult)
async def update_product(
    product_id: UUID,
    payload: CatalogDraftPatch,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        return await update_catalog_draft(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
            expected_version=payload.expected_version,
            fields=payload.model_dump(exclude_unset=True, exclude={"expected_version"}),
        )
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/attributes", response_model=CatalogProductAttributePage)
async def read_product_attributes(
    product_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_product_attributes(
            session, owner_id=owner_id, product_id=product_id, limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/variant-axes", response_model=CatalogVariantAxisPage)
async def read_variant_axes(
    product_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_variant_axes(
            session, owner_id=owner_id, product_id=product_id, limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("/{product_id}/variant-axes/preview", response_model=CatalogVariantAxesPreview)
async def preview_variant_axes(
    product_id: UUID,
    payload: CatalogVariantAxesProposal,
    response: Response,
    owner_id: UUID = Depends(_catalog_preview_actor),
    session: AsyncSession = Depends(_catalog_preview_session, scope="function"),
):
    try:
        result = await preview_catalog_variant_axes(
            session, owner_id=owner_id, product_id=product_id,
            attribute_ids=payload.attribute_ids, offer_values=payload.explicit_values(),
        )
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        error = _draft_error(exc)
        error.headers["Cache-Control"] = "private, no-store"
        return error


@router.post("/{product_id}/variant-combinations/preview", response_model=CatalogCombinationPreview)
async def preview_combinations(
    product_id: UUID, payload: CatalogCombinationProposal, response: Response,
    owner_id: UUID = Depends(_catalog_preview_actor),
    session: AsyncSession = Depends(_catalog_preview_session, scope="function"),
):
    try:
        result = await preview_catalog_combinations(session, owner_id=owner_id, product_id=product_id, proposal=payload)
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        error = _draft_error(exc)
        error.headers["Cache-Control"] = "private, no-store"
        return error


@router.post("/{product_id}/variant-combinations", response_model=CatalogCombinationApplied)
async def create_combinations(
    product_id: UUID, payload: CatalogCombinationConfirm, response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await apply_catalog_combinations(
            session, owner_id=owner_id, product_id=product_id, proposal=payload, request_id=uuid4(),
        )
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        error = _draft_error(exc)
        error.headers["Cache-Control"] = "private, no-store"
        return error


@router.post("/{product_id}/simple-to-variable/preview", response_model=CatalogSimpleVariantPreview)
async def preview_product_conversion(
    product_id: UUID,
    payload: CatalogSimpleVariantProposal,
    response: Response,
    owner_id: UUID = Depends(_catalog_preview_actor),
    session: AsyncSession = Depends(_catalog_preview_session, scope="function"),
):
    try:
        result = await preview_simple_to_variable(
            session, owner_id=owner_id, product_id=product_id, expected_version=payload.expected_version,
            expected_offer=(payload.expected_offer.id, payload.expected_offer.version) if payload.expected_offer else None,
            attribute_ids=payload.attribute_ids, offer_values=payload.explicit_values(),
        )
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        error = _draft_error(exc)
        error.headers["Cache-Control"] = "private, no-store"
        return error


@router.put("/{product_id}/variant-axes", response_model=CatalogVariantAxesApplied)
async def apply_variant_axes(
    product_id: UUID,
    payload: CatalogVariantAxesConfirm,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await apply_catalog_variant_axes(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
            attribute_ids=payload.attribute_ids, offer_values=payload.explicit_values(),
            preview_token=payload.preview_token, idempotency_key=payload.idempotency_key,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        error = _draft_error(exc)
        error.headers["Cache-Control"] = "private, no-store"
        return error


@router.get("/{product_id}/offers", response_model=CatalogOfferDraftPage)
async def list_offers(
    product_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_offer_drafts(
            session, owner_id=owner_id, product_id=product_id, limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.post("/{product_id}/offers", response_model=CatalogOfferDraftResult, status_code=201)
async def create_offer(
    product_id: UUID,
    payload: CatalogOfferDraftCreate,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        return await create_catalog_offer_draft(
            session, owner_id=owner_id, product_id=product_id, request_id=uuid4(), sku=payload.sku,
        )
    except CatalogDraftError as exc:
        return _draft_error(exc)



@router.get("/{product_id}/offers/{offer_id}/attributes", response_model=CatalogProductAttributePage)
async def read_offer_attributes(
    product_id: UUID,
    offer_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_offer_attributes(
            session, owner_id=owner_id, product_id=product_id, offer_id=offer_id,
            limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/offers/{offer_id}/effective-attributes", response_model=CatalogEffectiveOfferAttributePage)
async def read_effective_offer_attributes(
    product_id: UUID,
    offer_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_effective_catalog_offer_attributes(
            session, owner_id=owner_id, product_id=product_id, offer_id=offer_id,
            limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.put("/{product_id}/offers/{offer_id}/attributes/{attribute_id}", response_model=CatalogOfferDraftResult)
async def set_offer_attribute(
    product_id: UUID,
    offer_id: UUID,
    attribute_id: UUID,
    payload: CatalogOfferAttributeCommand,
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        result = await set_catalog_draft_offer_attribute(
            session, owner_id=owner_id, product_id=product_id, offer_id=offer_id,
            attribute_id=attribute_id, request_id=uuid4(), payload=payload,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/offers/{offer_id}/revisions", response_model=CatalogOfferRevisionPage)
async def list_offer_revisions(
    product_id: UUID,
    offer_id: UUID,
    query: Annotated[CatalogPageQuery, Query()],
    response: Response,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        items, has_more = await list_catalog_offer_revisions(
            session, owner_id=owner_id, product_id=product_id, offer_id=offer_id,
            limit=query.limit, offset=query.offset,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": items, "limit": query.limit, "offset": query.offset, "has_more": has_more}
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.patch("/{product_id}/offers/{offer_id}", response_model=CatalogOfferDraftResult)
async def update_offer(
    product_id: UUID,
    offer_id: UUID,
    payload: CatalogOfferDraftPatch,
    owner_id: UUID = Depends(_catalog_actor),
    session: AsyncSession = Depends(get_db_session, scope="function"),
):
    try:
        return await update_catalog_offer_draft(
            session, owner_id=owner_id, product_id=product_id, offer_id=offer_id,
            request_id=uuid4(), expected_version=payload.expected_version, sku=payload.sku,
        )
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.get("", response_model=list[CategoryResult])
async def read_categories(response: Response, owner_id: UUID = Depends(_catalog_preview_actor),
                          session: AsyncSession = Depends(_catalog_preview_session, scope="function")):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await category_service.list_categories(session, owner_id)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.post("", response_model=CategoryResult, status_code=201)
async def create_category(payload: CategoryFields, owner_id: UUID = Depends(_catalog_actor),
                          session: AsyncSession = Depends(get_db_session, scope="function")):
    try:
        return await category_service.create_category(session, owner_id, payload)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.put("/{category_id}/move", response_model=CategoryResult)
async def move_category(category_id: UUID, payload: CategoryMove, owner_id: UUID = Depends(_catalog_actor),
                        session: AsyncSession = Depends(get_db_session, scope="function")):
    try:
        return await category_service.move_category(session, owner_id, category_id, payload)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.get("/{category_id}/archive-preview", response_model=CategoryArchivePreview)
async def preview_category_archive(category_id: UUID, response: Response, owner_id: UUID = Depends(_catalog_preview_actor),
                                   session: AsyncSession = Depends(_catalog_preview_session, scope="function")):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await category_service.preview_archive_category(session, owner_id, category_id)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.post("/{category_id}/archive", response_model=CategoryResult)
async def archive_category(category_id: UUID, payload: CatalogProductVersionCommand, owner_id: UUID = Depends(_catalog_actor),
                           session: AsyncSession = Depends(get_db_session, scope="function")):
    try:
        return await category_service.archive_category(session, owner_id, category_id, payload.expected_version)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/categories", response_model=ProductCategoryResult)
async def read_product_categories(product_id: UUID, response: Response, owner_id: UUID = Depends(_catalog_preview_actor),
                                  session: AsyncSession = Depends(_catalog_preview_session, scope="function")):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await category_service.read_product_categories(session, owner_id, product_id)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.put("/{product_id}/categories", response_model=ProductCategoryResult)
async def set_product_categories(product_id: UUID, payload: ProductCategoryCommand,
                                 owner_id: UUID = Depends(_catalog_actor),
                                 session: AsyncSession = Depends(get_db_session, scope="function")):
    try:
        return await category_service.set_product_categories(session, owner_id, product_id, payload, uuid4())
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.get("/{category_id}/attributes/{attribute_id}", response_model=CategoryAttributeRuleResult)
async def read_category_attribute(category_id: UUID, attribute_id: UUID, response: Response,
                                  owner_id: UUID = Depends(_catalog_preview_actor),
                                  session: AsyncSession = Depends(_catalog_preview_session, scope="function")):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await category_attributes.read_category_attribute(session, owner_id, category_id, attribute_id)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.post("/{category_id}/attributes/{attribute_id}/preview", response_model=CategoryAttributeImpact)
async def preview_category_attribute(category_id: UUID, attribute_id: UUID, payload: CategoryAttributeCommand,
                                     response: Response, owner_id: UUID = Depends(_catalog_preview_actor),
                                     session: AsyncSession = Depends(_catalog_preview_session, scope="function")):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await category_attributes.preview_category_attribute(session, owner_id, category_id, attribute_id, payload)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@category_router.put("/{category_id}/attributes/{attribute_id}", response_model=CategoryAttributeApplied)
async def apply_category_attribute(category_id: UUID, attribute_id: UUID, payload: CategoryAttributeApplyCommand,
                                   owner_id: UUID = Depends(_catalog_actor),
                                   session: AsyncSession = Depends(get_db_session, scope="function")):
    try:
        return await category_attributes.apply_category_attribute(session, owner_id, category_id, attribute_id, payload)
    except CatalogDraftError as exc:
        return _draft_error(exc)


@router.get("/{product_id}/category-attributes/{attribute_id}", response_model=CategoryAttributeResolution)
async def read_category_resolution(product_id: UUID, attribute_id: UUID, response: Response,
                                   offer_id: UUID | None = None, owner_id: UUID = Depends(_catalog_resolution_actor),
                                   session: AsyncSession = Depends(_catalog_preview_session, scope="function")):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await category_attributes.read_product_category_attribute(session, owner_id, product_id, attribute_id, offer_id)
    except CatalogDraftError as exc:
        return _draft_error(exc)
