"""HTTP/PG — категории и атомарные назначения локального каталога."""
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from models.catalog import CatalogCategory, CatalogProductCategory, CatalogProductRevision
from test_catalog_variant_axes_postgres import group, _ok, pytestmark


_PATH = "/catalog/categories"


async def _create(group, slug, parent=None, user=None):
    response = await group.client.post(_PATH, headers=group.headers(user), json={
        "name": slug, "slug": slug, "parent_id": parent,
    })
    assert response.status_code == 201, response.text
    return response.json()


async def _move(group, item, parent, version=None):
    return await group.client.put(f"{_PATH}/{item['id']}/move", headers=group.headers(), json={
        "expected_version": item["version"] if version is None else version,
        "parent_id": parent, "sort_order": 5,
    })


async def test_tree_owner_cycles_and_depth(group):
    root = await _create(group, "root")
    child = await _create(group, "child", root["id"])
    other = await _create(group, "root", user=group.other)
    assert (await _move(group, root, child["id"])).status_code == 422
    assert (await _move(group, root, other["id"])).status_code == 404
    assert (await _move(group, root, root["id"])).status_code == 422
    response = await group.client.post(_PATH, headers=group.headers(), json={"name":"duplicate","slug":"root"})
    assert response.status_code == 409
    grand = child
    for i in range(14):
        grand = await _create(group, f"node-{i}", grand["id"])
    overflow = await group.client.post(_PATH, headers=group.headers(), json={
        "name":"overflow","slug":"overflow","parent_id":grand["id"],
    })
    assert overflow.status_code == 422 and overflow.json()["error"]["code"] == "CATEGORY_DEPTH"
    result = _ok(await group.client.get(_PATH, headers=group.headers()))
    assert len(result) == 16 and all(item["id"] != other["id"] for item in result)
    assert (await group.client.get(_PATH, headers=group.headers(group.reader))).status_code == 403


async def test_parallel_tree_move_and_archive(group):
    first = await _create(group, "first")
    second = await _create(group, "second")
    replies = await asyncio.gather(_move(group, first, second["id"]), _move(group, second, first["id"]))
    assert sorted(response.status_code for response in replies) == [200, 422]
    tree = _ok(await group.client.get(_PATH, headers=group.headers()))
    parent = next(item for item in tree if item["parent_id"] is None)
    child = next(item for item in tree if item["parent_id"] == parent["id"])
    assert (await _move(group, child, None, version=1)).status_code == 409
    preview = _ok(await group.client.get(f"{_PATH}/{parent['id']}/archive-preview", headers=group.headers()))
    assert preview["active_children"] == 1 and not preview["can_archive"]
    denied = await group.client.post(f"{_PATH}/{parent['id']}/archive", headers=group.headers(),
                                     json={"expected_version":parent["version"]})
    assert denied.status_code == 409
    moved = await _move(group, child, None)
    assert moved.status_code == 200
    archived = await group.client.post(f"{_PATH}/{parent['id']}/archive", headers=group.headers(),
                                       json={"expected_version":parent["version"]})
    assert archived.status_code == 200 and not archived.json()["active"]
    assert (await _move(group, child, parent["id"], version=moved.json()["version"])).status_code == 404


async def test_assignments_preserve_offers_and_history(group):
    first, second = await _create(group, "first"), await _create(group, "second")
    other = await _create(group, "other", user=group.other)
    path = f"/catalog/products/{group.product.id}/categories"
    before = await group.snapshot()
    body = {"expected_version": group.product.version, "category_ids": [first["id"], second["id"]],
            "primary_id": second["id"]}
    for bad in (body | {"category_ids": [first["id"], first["id"]], "primary_id":first["id"]},
                body | {"primary_id":other["id"]}):
        assert (await group.client.put(path, headers=group.headers(), json=bad)).status_code == 422
    foreign = body | {"category_ids":[other["id"]], "primary_id":other["id"]}
    assert (await group.client.put(path, headers=group.headers(), json=foreign)).status_code == 404
    assert (await group.client.put(path, headers=group.headers(group.other), json=body)).status_code == 404
    assert await group.snapshot() == before
    reply = await group.client.put(path, headers=group.headers(), json=body)
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert set(result["category_ids"]) == set(body["category_ids"])
    assert result["primary_id"] == second["id"] and result["product_version"] == group.product.version + 1
    assert _ok(await group.client.get(path, headers=group.headers())) == result
    after = await group.snapshot()
    assert before[1:4] == after[1:4] and before[5:] == after[5:]
    async with group.sessions() as db:
        history = await db.get(CatalogProductRevision, (group.owner.id, group.product.id, result["product_version"]))
        assert history.snapshot["category_change"]["after"]["primary_id"] == second["id"]
    stale = await group.client.put(path, headers=group.headers(), json=body)
    assert stale.status_code == 409
    noop = await group.client.put(path, headers=group.headers(), json=body | {"expected_version":result["product_version"]})
    assert noop.json() == result and await group.snapshot() == after
    blocked = _ok(await group.client.get(f"{_PATH}/{first['id']}/archive-preview", headers=group.headers()))
    assert blocked["assigned_products"] == 1 and not blocked["can_archive"]
    clear = await group.client.put(path, headers=group.headers(), json={
        "expected_version": result["product_version"], "category_ids": [],
    })
    assert clear.status_code == 200
    assert _ok(await group.client.get(f"{_PATH}/{first['id']}/archive-preview", headers=group.headers()))["can_archive"]


async def test_database_owner_fk_and_primary_unique(group):
    from uuid import UUID
    first = await _create(group, "first")
    second = await _create(group, "second")
    foreign = await _create(group, "foreign", user=group.other)
    async with group.sessions() as db:
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(CatalogProductCategory(user_id=group.owner.id, product_id=group.product.id,
                                               category_id=UUID(foreign["id"])))
                await db.flush()
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add_all([CatalogProductCategory(user_id=group.owner.id, product_id=group.product.id,
                                                   category_id=UUID(item["id"]), is_primary=True)
                            for item in (first, second)])
                await db.flush()
        assert not (await db.scalars(select(CatalogProductCategory).where(
            CatalogProductCategory.product_id == group.product.id))).all()


async def test_concurrent_assignment_versions(group):
    first, second = await _create(group, "first"), await _create(group, "second")
    path = f"/catalog/products/{group.product.id}/categories"
    responses = await asyncio.gather(*(group.client.put(path, headers=group.headers(), json={
        "expected_version": group.product.version, "category_ids":[category["id"]], "primary_id":category["id"],
    }) for category in (first, second)))
    assert sorted(reply.status_code for reply in responses) == [200,409]
    winner = next(reply.json() for reply in responses if reply.status_code == 200)
    assert _ok(await group.client.get(path, headers=group.headers())) == winner
