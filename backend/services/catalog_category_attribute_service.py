"""Правила категорий: вычисление значений и предоценка без записи в карточки."""

from collections import defaultdict

from sqlalchemy import delete, func, literal, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by

from models.catalog import (
    CatalogCategory, CatalogCategoryAttributeRule as Rule, CatalogCategoryAttributeValue as Default,
    CatalogProduct, CatalogOffer, CatalogProductCategory, CatalogProductAttributeValue,
    CatalogOfferAttributeValue, CatalogProductVariantAxis,
)
from services.catalog_category_service import _lock_seller, _version
from services.catalog_draft_common import (
    CatalogDraftError, _ATTRIBUTE_VALUE_COLUMNS, _attribute_revision_value, _new_attribute_rows,
    _require_active_seller,
)
from services.catalog_draft_service import _owned_attribute_definition, _validate_attribute_values
from services.catalog_variant_axes_service import _axis_digest

_SAMPLE = 100
_OFFER_SAMPLE = 100


def _typed(row):
    return tuple(getattr(row, field) for field in _ATTRIBUTE_VALUE_COLUMNS)


def _values(rows):
    return [_attribute_revision_value(row) for row in rows]


def _path(tree, category_id):
    visited = set()
    while category_id is not None:
        if category_id in visited or category_id not in tree or not tree[category_id].active:
            raise CatalogDraftError("INVALID_CATEGORY_TREE", "Дерево категорий недоступно или повреждено")
        visited.add(category_id)
        yield category_id
        category_id = tree[category_id].parent_id


async def _category(session, owner_id, category_id, *, active=True):
    category = await session.scalar(select(CatalogCategory).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.id == category_id,
    ))
    if category is None or (active and not category.active):
        raise CatalogDraftError("CATEGORY_NOT_FOUND", "Категория не найдена")
    return category


def _ancestor_ids(owner_id, seeds):
    # UNION (не UNION ALL) ограничивает повторный обход общих предков и циклов.
    walk = select(CatalogCategory.id, CatalogCategory.parent_id).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.id.in_(seeds),
    ).cte("category_ancestors", recursive=True)
    return walk.union(select(CatalogCategory.id, CatalogCategory.parent_id).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.id == walk.c.parent_id,
    ))


def _descendant_ids(owner_id, category_id):
    walk = select(CatalogCategory.id).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.id == category_id,
        CatalogCategory.active.is_(True),
    ).cte("category_descendants", recursive=True)
    return walk.union(select(CatalogCategory.id).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.parent_id == walk.c.id,
        CatalogCategory.active.is_(True),
    ))


async def _ancestor_tree(session, owner_id, category_ids):
    walk = _ancestor_ids(owner_id, sorted(category_ids))
    return {row.id: row for row in await session.scalars(select(CatalogCategory).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.id.in_(select(walk.c.id)),
    ))}


async def _rules(session, owner_id, attribute_id, category_ids):
    category_ids = sorted(category_ids)
    required = {row.category_id: row.required for row in await session.scalars(
        select(Rule).where(Rule.user_id == owner_id, Rule.attribute_id == attribute_id,
                           Rule.category_id.in_(category_ids)),
    )}
    defaults = defaultdict(list)
    for row in await session.scalars(select(Default).where(
        Default.user_id == owner_id, Default.attribute_id == attribute_id,
        Default.category_id.in_(category_ids),
    ).order_by(Default.category_id, Default.position)):
        defaults[row.category_id].append(_typed(row))
    return {key: (flag, tuple(defaults[key])) for key, flag in required.items()}


async def _product_context(session, owner_id, product_ids, attribute_id):
    assigned, explicit = defaultdict(list), defaultdict(list)
    for row in await session.scalars(select(CatalogProductCategory).where(
        CatalogProductCategory.user_id == owner_id, CatalogProductCategory.product_id.in_(product_ids),
    )):
        assigned[row.product_id].append(row.category_id)
    for row in await session.scalars(select(CatalogProductAttributeValue).where(
        CatalogProductAttributeValue.user_id == owner_id, CatalogProductAttributeValue.product_id.in_(product_ids),
        CatalogProductAttributeValue.attribute_id == attribute_id,
    ).order_by(CatalogProductAttributeValue.product_id, CatalogProductAttributeValue.position)):
        explicit[row.product_id].append(_typed(row))
    axes = set(await session.scalars(select(CatalogProductVariantAxis.product_id).where(
        CatalogProductVariantAxis.user_id == owner_id, CatalogProductVariantAxis.product_id.in_(product_ids),
        CatalogProductVariantAxis.attribute_id == attribute_id,
    )))
    return assigned, explicit, axes


def _semantic(rows, multiple):
    # Равенство типизированных кортежей сохраняет Decimal, UUID, дату, false и 0.
    return frozenset(rows) if multiple else tuple(rows)


def _same_rule(before, after, multiple):
    if before is None or after is None:
        return before is after
    return before[0] == after[0] and _semantic(before[1], multiple) == _semantic(after[1], multiple)


def _paths(tree, category_ids):
    return {key: tuple(_path(tree, key)) for key in category_ids}


def _resolve(product, definition, paths, rules, context, offer_rows=(), offer=None):
    assigned, explicit, axes = context
    required = definition.required
    nearest = {}
    for category_id in assigned[product.id]:
        path = [key for key in paths[category_id] if key in rules]
        required = required or any(rules[key][0] for key in path)
        if path:
            nearest[path[0]] = rules[path[0]][1]
    distinct = {_semantic(rows, definition.multiple) for rows in nearest.values()}
    conflict = len(distinct) > 1
    selected = product.id in axes
    own = explicit[product.id]
    source, values = "none", ()
    if offer_rows:
        source, values = "offer", offer_rows
    elif selected:
        # Оси никогда не получают значения из карточки или категории.
        source = "axis"
    elif own:
        source, values = "product", own
    elif not conflict and nearest:
        # При эквивалентных наборах берём порядок правила с минимальным UUID категории.
        values = nearest[min(nearest)]
        if values:
            source = "category"
    return dict(product_id=product.id, product_version=product.version,
                offer_id=offer.id if offer is not None else None, offer_version=offer.version if offer is not None else None,
                source=source, values=_values(values),
                required=required, category_ids=sorted(nearest), default_conflict=conflict,
                missing_required=((selected and offer is not None) or (not selected and required)) and not values,
                selected_axis=selected, offer_policy_conflict=bool(offer_rows and not selected and not definition.allow_offer_override))


async def read_product_category_attribute(session, owner_id, product_id, attribute_id, offer_id=None):
    await _require_active_seller(session, owner_id, lock=False)
    product = await session.scalar(select(CatalogProduct).where(
        CatalogProduct.user_id == owner_id, CatalogProduct.id == product_id, CatalogProduct.deleted_at.is_(None),
        CatalogProduct.status.in_(("draft", "active")),
    ))
    if product is None:
        raise CatalogDraftError("PRODUCT_NOT_FOUND", "Товар не найден")
    definition = await _owned_attribute_definition(session, owner_id, attribute_id)
    offer_rows, offer = [], None
    if offer_id is not None:
        offer = await session.scalar(select(CatalogOffer).where(
            CatalogOffer.user_id == owner_id, CatalogOffer.product_id == product_id, CatalogOffer.id == offer_id,
            CatalogOffer.deleted_at.is_(None),
        ))
        if offer is None:
            raise CatalogDraftError("OFFER_NOT_FOUND", "Предложение не найдено")
        offer_rows = [_typed(row) for row in await session.scalars(select(CatalogOfferAttributeValue).where(
            CatalogOfferAttributeValue.user_id == owner_id, CatalogOfferAttributeValue.offer_id == offer_id,
            CatalogOfferAttributeValue.attribute_id == attribute_id,
        ).order_by(CatalogOfferAttributeValue.position))]
    context = await _product_context(session, owner_id, [product_id], attribute_id)
    tree = await _ancestor_tree(session, owner_id, context[0][product_id])
    rules = await _rules(session, owner_id, attribute_id, tree.keys())
    return _resolve(product, definition, _paths(tree, context[0][product_id]), rules, context, offer_rows, offer)


async def _proposed(session, owner_id, category_id, attribute_id, payload):
    category = await _category(session, owner_id, category_id)
    _version(category, payload.expected_version)
    definition = await _owned_attribute_definition(session, owner_id, attribute_id)
    if payload.remove and (payload.required or payload.values):
        raise CatalogDraftError("INVALID_ATTRIBUTE_VALUE", "Удаление правила не принимает значения или обязательность")
    value = None if payload.remove else (payload.required, tuple(await _validate_attribute_values(session, definition, payload.values)))
    current = (await _rules(session, owner_id, attribute_id, [category_id])).get(category_id)
    # Перестановка множества без иных изменений — no-op; сохранённый порядок остаётся.
    if _same_rule(current, value, definition.multiple):
        value = current
    return category, definition, current, value


async def _offer_context(session, owner_id, offer_ids, attribute_id):
    values = defaultdict(list)
    for row in await session.scalars(select(CatalogOfferAttributeValue).where(
        CatalogOfferAttributeValue.user_id == owner_id, CatalogOfferAttributeValue.offer_id.in_(offer_ids),
        CatalogOfferAttributeValue.attribute_id == attribute_id,
    ).order_by(CatalogOfferAttributeValue.offer_id, CatalogOfferAttributeValue.position)):
        values[row.offer_id].append(_typed(row))
    return values


def _sample_statistics(items):
    return {flag: {
        "introduced": sum(not row["before"][flag] and row["after"][flag] for row in items),
        "resolved": sum(row["before"][flag] and not row["after"][flag] for row in items),
    } for flag in ("default_conflict", "missing_required", "offer_policy_conflict")}


def _version_summary(scope):
    # Снимок версий всех зависимых строк, включая объекты за пределами выборки.
    ordered = func.string_agg(func.concat(scope.c.id, ":", scope.c.version),
                              aggregate_order_by(literal(","), scope.c.id))
    return select(func.count(), func.md5(func.coalesce(ordered, ""))).select_from(scope)


async def _category_fingerprint(session, owner_id, category_id, scope):
    # Все пути затронутых товаров, в том числе в других ветвях дерева.
    assignments = select(CatalogProductCategory.category_id).where(
        CatalogProductCategory.user_id == owner_id,
        CatalogProductCategory.product_id.in_(select(scope.c.id)),
    )
    seeds = select(CatalogCategory.id).where(
        CatalogCategory.user_id == owner_id,
        or_(CatalogCategory.id == category_id, CatalogCategory.id.in_(assignments)),
    )
    walk = _ancestor_ids(owner_id, seeds)
    related = select(CatalogCategory.id, CatalogCategory.version).where(
        CatalogCategory.user_id == owner_id, CatalogCategory.id.in_(select(walk.c.id)),
    ).subquery()
    return tuple((await session.execute(_version_summary(related))).one())


async def _impact(session, category, definition, current, proposed):
    owner_id = category.user_id
    descendants = _descendant_ids(owner_id, category.id)
    scope = select(CatalogProduct.id, CatalogProduct.version).join(CatalogProductCategory, (
        CatalogProduct.user_id == CatalogProductCategory.user_id) & (CatalogProduct.id == CatalogProductCategory.product_id),
    ).where(CatalogProductCategory.user_id == owner_id,
            CatalogProductCategory.category_id.in_(select(descendants.c.id)),
            CatalogProduct.deleted_at.is_(None), CatalogProduct.status.in_(("draft", "active"))).distinct().cte("affected_products")
    total, product_version_digest = (await session.execute(_version_summary(scope))).one()
    ids = list(await session.scalars(select(scope.c.id).order_by(scope.c.id).limit(_SAMPLE)))
    offer_filter = (
        CatalogOffer.user_id == owner_id, CatalogOffer.product_id.in_(select(scope.c.id)),
        CatalogOffer.deleted_at.is_(None), CatalogOffer.status.in_(("draft", "active")),
    )
    offer_scope = select(CatalogOffer.id, CatalogOffer.version).where(*offer_filter).subquery()
    offer_total, offer_version_digest = (await session.execute(_version_summary(offer_scope))).one()
    offers = list(await session.scalars(select(CatalogOffer).where(*offer_filter).order_by(CatalogOffer.id).limit(_OFFER_SAMPLE)))
    # Независимые выборки: контекст ТП может относиться к карточке вне первых 100.
    all_ids = set(ids) | {offer.product_id for offer in offers}
    products = {product.id: product for product in await session.scalars(select(CatalogProduct).where(
        CatalogProduct.user_id == owner_id, CatalogProduct.id.in_(all_ids),
    ))}
    context = await _product_context(session, owner_id, all_ids, definition.id)
    category_ids = {key for values in context[0].values() for key in values} | {category.id}
    tree = await _ancestor_tree(session, owner_id, category_ids)
    paths = _paths(tree, category_ids)  # Один обход каждого пути, в том числе при пустом scope.
    rules = await _rules(session, owner_id, definition.id, tree.keys())
    offer_values = await _offer_context(session, owner_id, [offer.id for offer in offers], definition.id)
    next_rules = dict(rules)
    if proposed is None:
        next_rules.pop(category.id, None)
    else:
        next_rules[category.id] = proposed

    def compare(product, values=(), offer=None):
        return dict(before=_resolve(product, definition, paths, rules, context, values, offer),
                    after=_resolve(product, definition, paths, next_rules, context, values, offer))

    items = [compare(products[key]) for key in ids]
    offer_items = [compare(products[offer.product_id], offer_values[offer.id], offer) for offer in offers]
    impact = dict(category_version=category.version, affected_products=total, truncated=total > len(items),
                  affected_offers=offer_total, offers_truncated=offer_total > len(offer_items),
                  changed=not _same_rule(current, proposed, definition.multiple), items=items,
                  offer_items=offer_items, product_sample_statistics=_sample_statistics(items),
                  offer_sample_statistics=_sample_statistics(offer_items))
    category_versions = await _category_fingerprint(session, owner_id, category.id, scope)
    # Токен подтверждения — отпечаток, а не credential; ACL проверяется отдельно.
    # Не храним результаты preview и не записываем новые версии зависимых объектов.
    rule = None if proposed is None else (proposed[0], _values(proposed[1]))
    previous = None if current is None else (current[0], _values(current[1]))
    impact["preview_token"] = _axis_digest([
        "catalog.category-attribute.preview.v1", owner_id, category.id, definition.id,
        definition.type, definition.multiple, definition.required, definition.allow_offer_override,
        definition.is_variant_axis, definition.allow_custom, previous, rule, total, product_version_digest,
        offer_total, offer_version_digest,
        category_versions, impact,
    ])
    return impact


async def preview_category_attribute(session, owner_id, category_id, attribute_id, payload):
    await _require_active_seller(session, owner_id, lock=False)
    return await _impact(session, *await _proposed(session, owner_id, category_id, attribute_id, payload))


def _rule_result(category, value):
    return dict(category_version=category.version, exists=value is not None,
                required=value[0] if value else False, values=_values(value[1]) if value else [])


async def read_category_attribute(session, owner_id, category_id, attribute_id):
    await _require_active_seller(session, owner_id, lock=False)
    category = await _category(session, owner_id, category_id, active=False)
    await _owned_attribute_definition(session, owner_id, attribute_id)
    return _rule_result(category, (await _rules(session, owner_id, attribute_id, [category_id])).get(category.id))


async def apply_category_attribute(session, owner_id, category_id, attribute_id, payload):
    async with session.begin_nested():
        await _lock_seller(session, owner_id)
        category, definition, current, value = await _proposed(session, owner_id, category_id, attribute_id, payload)
        impact = await _impact(session, category, definition, current, value)
        if payload.preview_token != impact["preview_token"]:
            raise CatalogDraftError("VERSION_CONFLICT", "Каталог изменился, повторите предпросмотр", category.version)
        if impact["changed"]:
            scope = (Default.user_id == owner_id, Default.category_id == category.id, Default.attribute_id == attribute_id)
            await session.execute(delete(Default).where(*scope))
            current = await session.get(Rule, (owner_id, category.id, attribute_id))
            if value is None:
                await session.delete(current)
            else:
                if current is None:
                    current = Rule(user_id=owner_id, category_id=category.id, attribute_id=attribute_id)
                    session.add(current)
                current.required = value[0]
                await session.flush()
                session.add_all(_new_attribute_rows(Default, "category_id", category.id, definition, value[1]))
                await session.flush()
            category.version += 1
            await session.flush()
        return _rule_result(category, value) | {"impact": impact}
