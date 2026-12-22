"""Сериализованное дерево категорий продавца и его назначения."""
from uuid import uuid4

from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import IntegrityError

from models.catalog import CatalogCategory, CatalogProduct, CatalogProductCategory
from models.users_model import User
from services.catalog_draft_common import (
    CatalogDraftError, _append_revision, _catalog_constraint_name, _require_active_seller,
)

_MAX_CATEGORIES = 1000
_MAX_DEPTH = 16


async def _lock_seller(session, owner_id):
    # Единая блокировка продавца сериализует изменение дерева и назначений.
    owner = await session.scalar(select(User.id).where(
        User.id == owner_id, User.account_kind == "seller", User.is_active.is_(True),
    ).with_for_update())
    if owner is None:
        raise CatalogDraftError("CATALOG_FORBIDDEN", "Каталог доступен только активному продавцу")


async def _tree(session, owner_id):
    return {row.id: row for row in await session.scalars(
        select(CatalogCategory).where(CatalogCategory.user_id == owner_id)
        .order_by(CatalogCategory.sort_order, CatalogCategory.id).limit(_MAX_CATEGORIES + 1)
    )}


def _get(tree, category_id, *, active=True):
    category = tree.get(category_id)
    if category is None or (active and not category.active):
        raise CatalogDraftError("CATEGORY_NOT_FOUND", "Категория не найдена")
    return category


def _validate_tree(tree, category_id, parent_id):
    if parent_id is not None:
        _get(tree, parent_id)
    parents = {key: row.parent_id for key, row in tree.items()}
    parents[category_id] = parent_id
    for start in parents:
        visited, current = set(), start
        while current is not None:
            if current in visited:
                raise CatalogDraftError("CATEGORY_CYCLE", "Нельзя переместить категорию под своего потомка")
            if current not in parents:
                raise CatalogDraftError("CATEGORY_NOT_FOUND", "Родительская категория не найдена")
            visited.add(current)
            if len(visited) > _MAX_DEPTH:
                raise CatalogDraftError("CATEGORY_DEPTH", "Превышена максимальная глубина категорий")
            current = parents[current]


def _version(row, expected):
    if row.version != expected:
        raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите запрос", row.version)


async def list_categories(session, owner_id):
    await _require_active_seller(session, owner_id, lock=False)
    return list((await _tree(session, owner_id)).values())


async def create_category(session, owner_id, payload):
    try:
        async with session.begin_nested():
            await _lock_seller(session, owner_id)
            tree = await _tree(session, owner_id)
            if len(tree) >= _MAX_CATEGORIES:
                raise CatalogDraftError("CATEGORY_LIMIT", "Достигнут предел справочника категорий")
            category = CatalogCategory(user_id=owner_id, **payload.model_dump())
            # UUID нужен до проверки дерева; не записываем сущность до валидации.
            category.id = uuid4()
            _validate_tree(tree, category.id, category.parent_id)
            session.add(category)
            await session.flush()
            return category
    except IntegrityError as exc:
        if _catalog_constraint_name(exc) == "uq_catalog_categories_slug":
            raise CatalogDraftError("CATEGORY_SLUG_CONFLICT", "Такой код категории уже есть") from None
        raise


async def move_category(session, owner_id, category_id, payload):
    async with session.begin_nested():
        await _lock_seller(session, owner_id)
        tree = await _tree(session, owner_id)
        category = _get(tree, category_id)
        _version(category, payload.expected_version)
        _validate_tree(tree, category_id, payload.parent_id)
        if (category.parent_id, category.sort_order) != (payload.parent_id, payload.sort_order):
            category.parent_id, category.sort_order = payload.parent_id, payload.sort_order
            category.version += 1
            await session.flush()
        return category


async def _archive_impact(session, category):
    children = await session.scalar(select(func.count()).select_from(CatalogCategory).where(
        CatalogCategory.user_id == category.user_id, CatalogCategory.parent_id == category.id,
        CatalogCategory.active.is_(True),
    ))
    state = case((CatalogProduct.deleted_at.is_not(None), "deleted"), else_=CatalogProduct.status)
    scope = (
        select(CatalogProduct.id, CatalogProduct.version, state.label("state"))
        .join(CatalogProductCategory, (CatalogProductCategory.user_id == CatalogProduct.user_id)
              & (CatalogProductCategory.product_id == CatalogProduct.id))
        .where(CatalogProductCategory.user_id == category.user_id, CatalogProductCategory.category_id == category.id)
        .subquery()
    )
    counts = dict.fromkeys(("draft", "active", "archived", "deleted"), 0)
    counts.update(dict((await session.execute(select(scope.c.state, func.count()).group_by(scope.c.state))).all()))
    products = sum(counts.values())
    dependencies = (await session.execute(select(scope).order_by(scope.c.id).limit(100))).mappings().all()
    blockers = (["ACTIVE_CHILDREN"] if children else []) + (["PRODUCT_ASSIGNMENTS"] if products else [])
    if not category.active:
        blockers.append("CATEGORY_ALREADY_ARCHIVED")
    return dict(version=category.version, active_children=children, assigned_products=products,
                assignments_by_state=counts, dependencies=[dict(row) for row in dependencies],
                dependencies_truncated=products > len(dependencies), blockers=blockers,
                can_archive=not blockers)


async def preview_archive_category(session, owner_id, category_id):
    await _require_active_seller(session, owner_id, lock=False)
    return await _archive_impact(session, _get(await _tree(session, owner_id), category_id, active=False))


async def archive_category(session, owner_id, category_id, expected_version):
    async with session.begin_nested():
        await _lock_seller(session, owner_id)
        category = _get(await _tree(session, owner_id), category_id)
        _version(category, expected_version)
        if not (await _archive_impact(session, category))["can_archive"]:
            raise CatalogDraftError("CATEGORY_DEPENDENCIES", "Сначала переназначьте товары и переместите дочерние категории")
        category.active = False
        category.version += 1
        await session.flush()
        return category


async def _product(session, owner_id, product_id, *, lock):
    stmt = select(CatalogProduct).where(
        CatalogProduct.user_id == owner_id, CatalogProduct.id == product_id,
    )
    product = await session.scalar(stmt.with_for_update() if lock else stmt)
    if product is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    return product


async def _assignments(session, product):
    return list(await session.scalars(select(CatalogProductCategory).where(
        CatalogProductCategory.user_id == product.user_id, CatalogProductCategory.product_id == product.id,
    ).order_by(CatalogProductCategory.category_id)))


def _result(product, rows):
    return dict(product_version=product.version, category_ids=[row.category_id for row in rows],
                primary_id=next((row.category_id for row in rows if row.is_primary), None))


async def read_product_categories(session, owner_id, product_id):
    await _require_active_seller(session, owner_id, lock=False)
    product = await _product(session, owner_id, product_id, lock=False)
    return _result(product, await _assignments(session, product))


async def set_product_categories(session, owner_id, product_id, payload, request_id):
    ids = sorted(set(payload.category_ids))
    if len(ids) != len(payload.category_ids) or (payload.primary_id is not None and payload.primary_id not in ids):
        raise CatalogDraftError("INVALID_CATEGORY_ASSIGNMENT", "Основная категория должна входить в уникальный список")
    async with session.begin_nested():
        await _lock_seller(session, owner_id)
        product = await _product(session, owner_id, product_id, lock=True)
        _version(product, payload.expected_version)
        previous = await _assignments(session, product)
        before = _result(product, previous)
        if product.deleted_at is not None or product.status == "archived":
            # Только явное снятие существующих связей, без новых назначений и смены основной.
            if not set(ids).issubset(before["category_ids"]) or payload.primary_id not in (None, before["primary_id"]):
                raise CatalogDraftError("INACTIVE_PRODUCT_CATEGORY", "У архивного или скрытого товара можно только снять категории")
        else:
            tree = await _tree(session, owner_id)
            for category_id in ids:
                _get(tree, category_id)
        if before["category_ids"] == ids and before["primary_id"] == payload.primary_id:
            return before
        await session.execute(delete(CatalogProductCategory).where(
            CatalogProductCategory.user_id == owner_id, CatalogProductCategory.product_id == product_id,
        ))
        rows = [CatalogProductCategory(user_id=owner_id, product_id=product_id, category_id=key,
                                       is_primary=key == payload.primary_id) for key in ids]
        session.add_all(rows)
        product.version += 1
        def snapshot(values, primary):
            return {"category_ids": [str(key) for key in values], "primary_id": str(primary) if primary else None}
        await _append_revision(session, product, request_id, "categories", category_change={
            "before": snapshot(before["category_ids"], before["primary_id"]),
            "after": snapshot(ids, payload.primary_id),
        })
        return _result(product, rows)
