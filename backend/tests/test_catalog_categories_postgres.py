"""HTTP/PG — категории и атомарные назначения локального каталога."""
import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Delete
from sqlalchemy.exc import IntegrityError

from models.catalog import CatalogCategory, CatalogProductCategory, CatalogProductRevision
from services import catalog_category_service as service
from services.catalog_draft_common import CatalogDraftError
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


@pytest.mark.parametrize("operation", ["assign", "create", "move"])
@pytest.mark.parametrize("archive_first", [False, True])
async def test_archive_conflicts_serialize_in_both_orders(group, monkeypatch, operation, archive_first):
    parent = await _create(group, "parent")
    child = await _create(group, "child")
    entered, attempted, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = service._lock_seller
    calls = 0

    async def gated(session, owner_id):
        nonlocal calls
        calls += 1
        first = calls == 1
        if not first:
            attempted.set()
        await original(session, owner_id)
        if first:
            entered.set()
            await asyncio.wait_for(release.wait(), 5)

    async def archive():
        return await group.client.post(f"{_PATH}/{parent['id']}/archive", headers=group.headers(),
                                       json={"expected_version":parent["version"]})

    async def mutate():
        if operation == "assign":
            return await group.client.put(f"/catalog/products/{group.product.id}/categories", headers=group.headers(), json={
                "expected_version": group.product.version, "category_ids":[parent["id"]], "primary_id":parent["id"],
            })
        if operation == "move":
            return await _move(group, child, parent["id"])
        return await group.client.post(_PATH, headers=group.headers(), json={
            "name":"new", "slug":"new", "parent_id":parent["id"],
        })

    monkeypatch.setattr(service, "_lock_seller", gated)
    first, second = (archive, mutate) if archive_first else (mutate, archive)
    a = asyncio.create_task(first())
    await asyncio.wait_for(entered.wait(), 5)
    b = asyncio.create_task(second())
    try:
        await asyncio.wait_for(attempted.wait(), 5)
        assert not b.done()
    finally:
        release.set()
    responses = await asyncio.wait_for(asyncio.gather(a, b), 10)
    assert responses[0].status_code in (200, 201), responses[0].text
    assert responses[1].status_code == (404 if archive_first else 409), responses[1].text
    preview = _ok(await group.client.get(f"{_PATH}/{parent['id']}/archive-preview", headers=group.headers()))
    if archive_first:
        assert preview["assigned_products"] == preview["active_children"] == 0
    else:
        assert not preview["can_archive"]
        assert preview["assigned_products" if operation == "assign" else "active_children"] == 1


@pytest.mark.parametrize("transition", ["archive", "soft-delete"])
async def test_inactive_product_resolves_assignments_and_restores(group, transition):
    first, second, unrelated = [await _create(group, name) for name in ("first", "second", "unrelated")]
    created = await group.client.post("/catalog/products", headers=group.headers(), json={"kind":"simple","title":"Товар"})
    assert created.status_code == 201, created.text
    product = created.json()
    path = f"/catalog/products/{product['id']}"
    assigned = await group.client.put(path + "/categories", headers=group.headers(), json={
        "expected_version":product["version"], "category_ids":[first["id"], second["id"]], "primary_id":first["id"],
    })
    assert assigned.status_code == 200
    changed = await group.client.post(path + "/" + transition, headers=group.headers(), json={
        "expected_version":assigned.json()["product_version"],
    })
    assert changed.status_code == 200, changed.text
    version = changed.json()["version"]
    current = _ok(await group.client.get(path + "/categories", headers=group.headers()))
    assert set(current["category_ids"]) == {first["id"], second["id"]}
    state = "archived" if transition == "archive" else "deleted"
    impact = _ok(await group.client.get(f"{_PATH}/{first['id']}/archive-preview", headers=group.headers()))
    assert impact["assignments_by_state"][state] == 1 and not impact["can_archive"]
    assert impact["dependencies"] == [{"id":product["id"],"version":version,"state":state}]
    denied = await group.client.post(f"{_PATH}/{first['id']}/archive", headers=group.headers(), json={"expected_version":first["version"]})
    assert denied.status_code == 409
    for ids, primary in [([unrelated["id"]], None), ([first["id"], second["id"]], second["id"])]:
        reject = await group.client.put(path+"/categories", headers=group.headers(), json={
            "expected_version":version,"category_ids":ids,"primary_id":primary,
        })
        assert reject.status_code == 409
    release = await group.client.put(path+"/categories", headers=group.headers(), json={
        "expected_version":version,"category_ids":[second["id"]],"primary_id":None,
    })
    assert release.status_code == 200, release.text
    # Вторая категорийная ревизия тоже не отменяет доказательство исходного перехода.
    cleared = await group.client.put(path+"/categories", headers=group.headers(), json={
        "expected_version":version+1,"category_ids":[],"primary_id":None,
    })
    assert cleared.status_code == 200
    archived = await group.client.post(f"{_PATH}/{first['id']}/archive", headers=group.headers(), json={"expected_version":first["version"]})
    assert archived.status_code == 200
    restored = await group.client.post(path+"/restore", headers=group.headers(), json={"expected_version":version+2})
    assert restored.status_code == 200, restored.text
    assert restored.json()["id"] == product["id"] and restored.json()["version"] == version+3
    assert restored.json()["status"] == "draft"
    assert _ok(await group.client.get(path+"/categories", headers=group.headers()))["category_ids"] == []
    async with group.sessions() as db:
        history = (await db.scalars(select(CatalogProductRevision).where(
            CatalogProductRevision.product_id == UUID(product["id"])).order_by(CatalogProductRevision.version))).all()
        assert len(history) == version+3
        assert history[-3].snapshot["category_change"]["before"]["primary_id"] == first["id"]


@pytest.mark.parametrize("stage", ["delete", "insert", "revision"])
async def test_assignment_rollback_preserves_history_and_commerce(group, monkeypatch, stage):
    first, second = await _create(group, "first"), await _create(group, "second")
    path = f"/catalog/products/{group.product.id}/categories"
    assigned = await group.client.put(path, headers=group.headers(), json={
        "expected_version":group.product.version,"category_ids":[first["id"]],"primary_id":first["id"],
    })
    assert assigned.status_code == 200
    before = await group.snapshot()
    state = _ok(await group.client.get(path, headers=group.headers()))
    command = {"expected_version":state["product_version"],"category_ids":[second["id"]],"primary_id":second["id"]}
    original_execute, original_revision = AsyncSession.execute, service._append_revision
    async def fail_delete(session, statement, *args, **kwargs):
        result = await original_execute(session, statement, *args, **kwargs)
        if isinstance(statement, Delete) and statement.table.name == "catalog_product_categories":
            raise CatalogDraftError("INVALID_CATEGORY_ASSIGNMENT", "Контрольная ошибка после удаления")
        return result

    async def fail_revision(session, *args, **kwargs):
        if stage == "insert":
            await session.flush()
        else:
            await original_revision(session, *args, **kwargs)
        raise CatalogDraftError("INVALID_CATEGORY_ASSIGNMENT", "Контрольная ошибка записи")
    with monkeypatch.context() as patch:
        if stage == "delete":
            patch.setattr(AsyncSession, "execute", fail_delete)
        else:
            patch.setattr(service, "_append_revision", fail_revision)
        failed = await group.client.put(path, headers=group.headers(), json=command)
        assert failed.status_code == 422, failed.text
    assert await group.snapshot() == before
    assert _ok(await group.client.get(path, headers=group.headers())) == state
    retry = await group.client.put(path, headers=group.headers(), json=command)
    assert retry.status_code == 200 and retry.json()["primary_id"] == second["id"]


async def test_restore_refuses_unavailable_remaining_category(group):
    category = await _create(group, "legacy")
    created = await group.client.post("/catalog/products", headers=group.headers(), json={"kind":"simple","title":"Товар"})
    assert created.status_code == 201
    path = f"/catalog/products/{created.json()['id']}"
    assigned = await group.client.put(path+"/categories", headers=group.headers(), json={
        "expected_version":created.json()["version"], "category_ids":[category["id"]],"primary_id":category["id"],
    })
    assert assigned.status_code == 200
    archived = await group.client.post(path+"/archive", headers=group.headers(), json={"expected_version":assigned.json()["product_version"]})
    assert archived.status_code == 200
    # Воспроизводим старое неконсистентное состояние вне API; штатно категория не архивируется при зависимости.
    async with group.sessions() as db, db.begin():
        (await db.get(CatalogCategory, UUID(category["id"]))).active = False
    version = archived.json()["version"]
    denied = await group.client.post(path+"/restore", headers=group.headers(), json={"expected_version":version})
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "PRODUCT_NOT_RESTORABLE"
    for user, code in ((group.other,404),(group.reader,403)):
        response = await group.client.put(path+"/categories", headers=group.headers(user), json={
            "expected_version":version,"category_ids":[],"primary_id":None,
        })
        assert response.status_code == code
    noop = await group.client.put(path+"/categories", headers=group.headers(), json={
        "expected_version":version,"category_ids":[category["id"]],"primary_id":category["id"],
    })
    assert noop.status_code == 200 and noop.json()["product_version"] == version
    clear = await group.client.put(path+"/categories", headers=group.headers(), json={
        "expected_version":version,"category_ids":[],"primary_id":None,
    })
    assert clear.status_code == 200
    assert (await group.client.post(path+"/restore", headers=group.headers(), json={"expected_version":version+1})).status_code == 200
