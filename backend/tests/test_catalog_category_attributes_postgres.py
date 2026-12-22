"""Правила категорий: PostgreSQL и публичный HTTP-контракт."""
import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
import pytest

from models.catalog import CatalogCategoryAttributeRule, CatalogCategoryAttributeValue, CatalogOfferAttributeValue
from test_catalog_categories_postgres import _create
from test_catalog_variant_axes_postgres import group, _ok, pytestmark


def rule_path(group, category, name):
    return f"/catalog/categories/{category['id']}/attributes/{group.attrs[name].id}"


async def assign(group, categories, primary=None):
    response = await group.client.put(f"/catalog/products/{group.product.id}/categories", headers=group.headers(), json={
        "expected_version": group.product.version, "category_ids": [category["id"] for category in categories],
        "primary_id": primary,
    })
    assert response.status_code == 200, response.text
    return response.json()


async def resolve(group, name, offer=None):
    path = f"/catalog/products/{group.product.id}/category-attributes/{group.attrs[name].id}"
    return _ok(await group.client.get(path, headers=group.headers(), params={"offer_id": str(offer.id)} if offer else {}))


async def set_rule(group, category, name, values, required=False, remove=False):
    path = rule_path(group, category, name)
    body = {"expected_version": category["version"], "values": values, "required": required, "remove": remove}
    preview = _ok(await group.client.post(path+"/preview", headers=group.headers(), json=body))
    response = await group.client.put(path, headers=group.headers(), json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["impact"] == preview
    return result


async def test_defaults_ancestor_explicit_and_no_op(group):
    root, child = await _create(group, "root"), None
    child = await _create(group, "child", root["id"])
    await assign(group, [child])
    before = await group.snapshot()
    path = rule_path(group, root, "flag")
    initial = _ok(await group.client.get(path, headers=group.headers()))
    assert not initial["exists"]
    body = {"expected_version":root["version"], "values":[False], "required":True}
    preview = _ok(await group.client.post(path+"/preview", headers=group.headers(), json=body))
    assert preview["affected_products"] == 1 and preview["items"][0]["after"]["values"] == [False]
    assert _ok(await group.client.get(path, headers=group.headers())) == initial
    result = await set_rule(group, root, "flag", [False], required=True)
    assert (await resolve(group, "flag"))["values"] == [False]
    noop = await set_rule(group, root | {"version": result["category_version"]}, "flag", [False], required=True)
    assert not noop["impact"]["changed"] and noop["category_version"] == result["category_version"]
    child_rule = await set_rule(group, child, "flag", [True])
    assert (await resolve(group, "flag"))["values"] == [True]
    masked = await set_rule(group, child | {"version":child_rule["category_version"]}, "flag", [])
    effective = await resolve(group, "flag")
    assert effective["source"] == "none" and effective["required"] and effective["missing_required"]
    await set_rule(group, child | {"version":masked["category_version"]}, "flag", [], remove=True)
    assert (await resolve(group, "flag"))["values"] == [False]
    assert await group.snapshot() == before


async def test_multicategory_conflict_not_silently_resolved_and_explicit_wins(group):
    first, second = await _create(group, "first"), await _create(group, "second")
    await assign(group, [first, second], primary=first["id"])
    before = await group.snapshot()
    f = await set_rule(group, first, "material", ["10"])
    s = await set_rule(group, second, "material", ["20"])
    value = await resolve(group, "material")
    assert value["default_conflict"] and value["source"] == "product" and value["values"] == ["0"]
    await set_rule(group, first | {"version":f["category_version"]}, "flag", [False])
    await set_rule(group, second | {"version":s["category_version"]}, "flag", [True])
    conflict = await resolve(group, "flag")
    assert conflict["default_conflict"] and conflict["source"] == "none" and not conflict["values"]
    assert await group.snapshot() == before


async def test_offer_override_and_axis_not_inherited(group):
    category = await _create(group, "root")
    await assign(group, [category])
    before = await group.snapshot()
    r = await set_rule(group, category, "color", ["#123456"])
    axis = await resolve(group, "color")
    assert axis["selected_axis"] and axis["source"] == "axis" and not axis["values"]
    offer = await resolve(group, "color", group.offers[0])
    assert offer["source"] == "offer" and offer["values"] != ["#123456"]
    await set_rule(group, category | {"version":r["category_version"]}, "material", ["17"])
    assert (await resolve(group, "material", group.offers[0]))["source"] == "product"
    assert await group.snapshot() == before
    async with group.sessions() as db, db.begin():
        db.add(CatalogOfferAttributeValue(user_id=group.owner.id, offer_id=group.offers[0].id,
                                         attribute_id=group.attrs["material"].id, value_type="number", value_number=3))
    explicit = await resolve(group, "material", group.offers[0])
    assert explicit["source"] == "offer" and explicit["values"] == ["3"] and not explicit["offer_policy_conflict"]


async def test_acl_validation_concurrency_and_database_contract(group):
    cat = await _create(group, "own")
    path = rule_path(group, cat, "size")
    body = {"expected_version":cat["version"],"values":[{"option_id":str(group.options["s"].id)}]}
    wrong = body | {"values":[{"option_id":str(group.options["foreign"].id)}]}
    assert (await group.client.put(path, headers=group.headers(), json=wrong)).status_code == 422
    for user, code in ((group.other,404),(group.reader,403)):
        assert (await group.client.put(path, headers=group.headers(user), json=body)).status_code == code
    replies = await asyncio.gather(*(group.client.put(path, headers=group.headers(), json=body | {
        "values":[{"option_id":str(group.options[key].id)}],
    }) for key in ("s","m")))
    assert sorted(reply.status_code for reply in replies) == [200,409]
    saved = _ok(await group.client.get(path, headers=group.headers()))
    assert saved["category_version"] == cat["version"] + 1
    async with group.sessions() as db:
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(CatalogCategoryAttributeValue(user_id=group.owner.id, category_id=UUID(cat["id"]),
                    attribute_id=group.attrs["size"].id, position=1, value_type="enum", option_id=group.options["foreign"].id))
                await db.flush()


async def test_nonempty_category_rules_prevent_destructive_downgrade(group):
    from pathlib import Path
    from importlib.util import module_from_spec, spec_from_file_location
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    category = await _create(group, "retained")
    await set_rule(group, category, "flag", [False])
    path = Path(__file__).resolve().parents[1] / "alembic/versions/a267cf4107e6_category_attribute_defaults.py"
    spec = spec_from_file_location("category_defaults_migration", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)

    def downgrade(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()

    from sqlalchemy.exc import DBAPIError
    async with group.sessions() as db:
        with pytest.raises(DBAPIError, match="откат схемы остановлен"):
            async with db.begin_nested():
                connection = await db.connection()
                await connection.run_sync(downgrade)
        assert await db.get(CatalogCategoryAttributeRule, (group.owner.id, UUID(category["id"]), group.attrs["flag"].id)) is not None
    assert _ok(await group.client.get(rule_path(group, category, "flag"), headers=group.headers()))["values"] == [False]
