"""Внутренние команды сохранения. Владелец берётся из доверенной сессии, не из тела запроса."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.catalog import CatalogProduct, CatalogProductRevision
from models.users_model import User


_KINDS = ("simple", "variable", "fixed_bundle", "variable_bundle")
_TEXT_LIMITS = {"title": 255, "description": 32_000, "brand": 255, "manufacturer": 255}


class CatalogDraftError(ValueError):
    def __init__(self, code: str, message: str, current_version: int | None = None):
        super().__init__(message)
        self.code = code
        self.current_version = current_version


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


async def _require_active_seller(session: AsyncSession, owner_id: UUID) -> None:
    owner = await session.scalar(
        select(User.id).where(
            User.id == owner_id, User.account_kind == "seller", User.is_active.is_(True),
        ).with_for_update(read=True)
    )
    if owner is None:
        raise CatalogDraftError("CATALOG_FORBIDDEN", "Изменять каталог может только активный продавец")


async def _append_revision(
    session: AsyncSession, product: CatalogProduct, request_id: UUID, action: str,
) -> None:
    session.add(CatalogProductRevision(
        user_id=product.user_id, product_id=product.id, version=product.version,
        actor_id=product.user_id, request_id=request_id, action=action,
        snapshot={
            "kind": product.kind, "status": product.status,
            **{name: getattr(product, name) for name in _TEXT_LIMITS},
        },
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


async def update_catalog_draft(
    session: AsyncSession, *, owner_id: UUID, product_id: UUID, request_id: UUID,
    expected_version: int, fields: dict,
) -> CatalogProduct:
    """Меняет только поля собственного черновика и добавляет снимок при изменении."""
    _require_request_id(request_id)
    if type(expected_version) is not int or expected_version < 1:
        raise CatalogDraftError("INVALID_VERSION", "Укажите положительный номер версии")
    values = _normalize(fields, allow_kind=False)
    async with session.begin_nested():
        await _require_active_seller(session, owner_id)
        product = await session.scalar(
            select(CatalogProduct).where(
                CatalogProduct.user_id == owner_id, CatalogProduct.id == product_id,
                CatalogProduct.deleted_at.is_(None),
            ).with_for_update().execution_options(populate_existing=True)
        )
        if product is None:
            raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
        if product.version != expected_version:
            raise CatalogDraftError("VERSION_CONFLICT", "Товар уже изменён", product.version)
        if product.status != "draft":
            raise CatalogDraftError("PRODUCT_NOT_DRAFT", "Можно изменить только черновик")
        changes = {name: value for name, value in values.items() if getattr(product, name) != value}
        if not changes:
            return product
        for name, value in changes.items():
            setattr(product, name, value)
        product.version += 1
        return await _save_revision(session, product, request_id, "edit")
