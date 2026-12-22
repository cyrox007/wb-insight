"""Явные комбинации на мигрированной PostgreSQL через HTTP."""

import asyncio
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select

from models.catalog import CatalogOffer, CatalogOfferAttributeValue, CatalogOfferRevision, CatalogProduct, CatalogProductRevision
from services import catalog_combination_service as combinations
from services.catalog_draft_common import CatalogDraftError
from test_catalog_variant_axes_postgres import group, _ok, pytestmark


@pytest_asyncio.fixture
async def draft_group(group):
    async with group.sessions() as db, db.begin():
        product = await db.get(CatalogProduct, group.product.id)
        product.status = "draft"
        for offer in group.offers[:4]:
            (await db.get(CatalogOffer, offer.id)).status = "draft"
    return group


def _path(group):
    return f"/catalog/products/{group.product.id}/variant-combinations"


def _item(group, sku, color="#abcdef", size="s"):
    return {"sku": sku, "values": [
        {"attribute_id": str(group.attrs["color"].id), "value": color},
        {"attribute_id": str(group.attrs["size"].id), "value": {"option_id": str(group.options[size].id)}},
    ]}


def _body(group):
    return {"expected_version": group.product.version, "items": [
        _item(group, "new-A"), _item(group, "new-B", size="m"),
    ]}


async def _preview(group, body):
    return _ok(await group.client.post(_path(group) + "/preview", headers=group.headers(), json=body))


def _command(body, preview):
    return body | {"preview_token": preview["preview_token"], "idempotency_key": str(uuid4())}


async def _apply(group, command):
    return await group.client.post(_path(group), headers=group.headers(), json=command)


async def test_explicit_combinations_preview_and_atomic_create(draft_group):
    group = draft_group
    before = await group.snapshot()
    body = _body(group)
    preview = await _preview(group, body)
    assert preview["can_apply"] and not preview["conflicts"]
    assert preview == await _preview(group, body)
    assert await group.snapshot() == before
    command = _command(body, preview)
    result = _ok(await _apply(group, command))
    assert result["product_version"] == group.product.version + 1 and not result["replayed"]
    assert not result["marketplace_operation_performed"] and len(result["created"]) == 2
    assert [row["sku"] for row in result["created"]] == ["new-A", "new-B"]
    assert [row["signature"] for row in result["created"]] == [row["signature"] for row in preview["items"]]
    async with group.sessions() as db:
        created = (await db.scalars(select(CatalogOffer).where(CatalogOffer.user_id == group.owner.id,
                   CatalogOffer.sku.in_(["new-A", "new-B"])).order_by(CatalogOffer.sku))).all()
        assert len(created) == 2 and all(row.status == "draft" and row.version == 1 for row in created)
        for actual, expected in zip(created, result["created"], strict=True):
            assert str(actual.id) == expected["id"] and actual.variant_signature == expected["signature"]
            values = (await db.scalars(select(CatalogOfferAttributeValue).where(
                CatalogOfferAttributeValue.offer_id == actual.id))).all()
            assert len(values) == 2
            revision = await db.get(CatalogOfferRevision, (group.owner.id, actual.id, 1))
            assert revision.snapshot["combination_create"]["signature"] == actual.variant_signature
        revision = await db.get(CatalogProductRevision, (group.owner.id, group.product.id, result["product_version"]))
        assert revision.action == "create_combinations"
    after = await group.snapshot()
    old_ids = {row.id for row in before[1]}
    assert [row for row in after[1] if row.id in old_ids] == before[1]
    assert [row for row in after[3] if row.offer_id in old_ids] == before[3]
    assert after[2] == before[2] and after[6:] == before[6:]
    replay = _ok(await _apply(group, command))
    assert replay == result | {"replayed": True} and await group.snapshot() == after


async def test_combination_conflicts_and_no_writes(draft_group):
    group = draft_group
    base = _body(group)
    before = await group.snapshot()
    for items, expected in (
        ([_item(group, "SKU-005")], "SKU_CONFLICT"),
        ([_item(group, "same"), _item(group, " SAME ", size="m")], "SKU_CONFLICT"),
        ([_item(group, "another"), _item(group, "different")], "DUPLICATE_VARIANT_COMBINATION"),
        ([_item(group, "another", color={"option_id": str(group.options["red"].id)})], "DUPLICATE_VARIANT_COMBINATION"),
        ([_item(group, "another", size="foreign")], "INVALID_AXIS_VALUE"),
        ([{"sku": "missing", "values": _item(group, "missing")["values"][:1]}], "INVALID_AXIS_ASSIGNMENT"),
    ):
        body = base | {"items": items}
        result = await _preview(group, body)
        assert not result["can_apply"] and any(issue["code"] == expected for issue in result["conflicts"])
        assert (await _apply(group, _command(body, result))).status_code == 422
    assert await group.snapshot() == before
    too_many = base | {"items": [_item(group, str(i)) for i in range(31)]}
    assert (await group.client.post(_path(group) + "/preview", headers=group.headers(), json=too_many)).status_code == 422


async def test_combination_versions_access_and_concurrent_replay(draft_group):
    group = draft_group
    body = _body(group)
    path = _path(group)
    before = await group.snapshot()
    for user, code in ((group.other, 404), (group.reader, 403)):
        response = await group.client.post(path + "/preview", headers=group.headers(user), json=body)
        assert response.status_code == code
    preview = await _preview(group, body)
    command = _command(body, preview)
    for user, code in ((group.other, 404), (group.reader, 403)):
        response = await group.client.post(path, headers=group.headers(user), json=command)
        assert response.status_code == code
    assert await group.snapshot() == before
    replies = await asyncio.gather(_apply(group, command), _apply(group, command))
    applied = [_ok(response) for response in replies]
    assert {item["replayed"] for item in applied} == {True, False}
    assert applied[0]["created"] == applied[1]["created"]
    stale = await _apply(group, command | {"idempotency_key": str(uuid4())})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "VERSION_CONFLICT"
    changed = await _apply(group, command | {"items": [_item(group, "other")]})
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


async def test_combination_revalidates_axes_and_rolls_back_whole_batch(draft_group, monkeypatch):
    group = draft_group
    body = _body(group)
    preview = await _preview(group, body)
    async with group.sessions() as db, db.begin():
        row = await db.get(CatalogOffer, group.offers[0].id)
        row.version += 1
    before = await group.snapshot()
    stale = await _apply(group, _command(body, preview))
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "VERSION_CONFLICT"
    assert await group.snapshot() == before
    command = _command(body, await _preview(group, body))
    original = combinations._save_offer_revision
    calls = 0

    async def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CatalogDraftError("INVALID_AXIS_VALUE", "Контрольная ошибка второй записи")
        return await original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(combinations, "_save_offer_revision", fail_second)
        assert (await _apply(group, command)).status_code == 422
    assert calls == 2 and await group.snapshot() == before
    assert _ok(await _apply(group, command))["replayed"] is False


async def test_combination_active_group_cannot_be_modified(group):
    before = await group.snapshot()
    response = await group.client.post(_path(group) + "/preview", headers=group.headers(), json=_body(group))
    assert response.status_code == 409 and response.json()["error"]["code"] == "PRODUCT_NOT_DRAFT"
    assert await group.snapshot() == before
