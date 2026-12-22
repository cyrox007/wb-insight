"""Локальный предпросмотр преобразования: HTTP + мигрированная PostgreSQL."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select

from models.catalog import (
    CatalogOffer, CatalogOfferRevision, CatalogProduct, CatalogProductAttributeValue,
    CatalogProductRevision, CatalogVariantAxisReceipt,
)
from settings import config
from test_catalog_variant_axes_postgres import group, _ok
from test_catalog_schema_postgres import pytestmark


@pytest_asyncio.fixture
async def simple(group):
    # Факт WB из существующей синтетической фикстуры остаётся у прежнего SKU.
    async with group.sessions() as db, db.begin():
        product = CatalogProduct(user_id=group.owner.id, kind="simple", status="active", title="Простой товар")
        db.add(product)
        await db.flush()
        offer = await db.get(CatalogOffer, group.offers[0].id)
        offer.product_id = product.id
        offer.variant_signature = None
        db.add_all([
            CatalogProductRevision(
                user_id=group.owner.id, product_id=product.id, version=product.version,
                actor_id=group.owner.id, request_id=uuid4(), action="create", snapshot={"kind": "simple"},
            ),
            CatalogOfferRevision(
                user_id=group.owner.id, offer_id=offer.id, version=offer.version,
                actor_id=group.owner.id, request_id=uuid4(), action="create", snapshot={"sku": offer.sku},
            ),
            CatalogProductAttributeValue(
                user_id=group.owner.id, product_id=product.id, attribute_id=group.attrs["material"].id,
                value_type="number", value_number=0,
            ),
        ])
        await db.flush()
    group.product = product
    return group, offer


def _path(product_id):
    return f"/catalog/products/{product_id}/simple-to-variable/preview"


def _body(group, offer, names=("color", "size"), overrides=()):
    return group.body(names, overrides) | {
        "expected_version": group.product.version,
        "expected_offer": {"id": str(offer.id), "version": offer.version},
    }


async def _snapshot(group, offer):
    async with group.sessions() as db:
        statements = (
            select(*CatalogProduct.__table__.columns).where(CatalogProduct.id == group.product.id),
            select(*CatalogProductAttributeValue.__table__.columns)
            .where(CatalogProductAttributeValue.product_id == group.product.id),
            select(*CatalogProductRevision.__table__.columns).where(CatalogProductRevision.product_id == group.product.id),
            select(*CatalogOfferRevision.__table__.columns).where(CatalogOfferRevision.offer_id == offer.id),
            select(*CatalogVariantAxisReceipt.__table__.columns)
            .where(CatalogVariantAxisReceipt.product_id == group.product.id),
        )
        return [*(await group.snapshot()), *[(await db.execute(stmt)).all() for stmt in statements]]


async def test_simple_preview_preserves_identity_and_uses_existing_axis_signature(simple):
    group, offer = simple
    before = await _snapshot(group, offer)
    path, body = _path(group.product.id), _body(group, offer)
    result = _ok(await group.client.post(path, headers=group.headers(), json=body))
    assert result["current_kind"] == "simple" and result["proposed_kind"] == "variable"
    assert result["product_id"] == str(group.product.id) and result["product_version"] == group.product.version
    assert result["retained_offer"]["offer_id"] == str(offer.id)
    assert result["retained_offer"]["sku"] == offer.sku and result["retained_offer"]["version"] == offer.version
    assert result["current_axis_ids"] == [] and result["stored_variant_signature"] is None
    assert result["retained_offer"]["proposed_signature"] == group.offers[0].variant_signature
    assert result["locally_ready"] and result["axis_preview_performed"]
    assert not result["can_apply"] and not result["execution_supported"] and not result["marketplace_operation_performed"]
    assert {"marketplace_bindings", "bundles", "prices", "stocks", "media", "costs"} <= set(result["unchecked_dependencies"])
    assert await _snapshot(group, offer) == before

    reordered = _ok(await group.client.post(path, headers=group.headers(), json=_body(group, offer, ("size", "color"))))
    assert reordered["retained_offer"]["proposed_signature"] == result["retained_offer"]["proposed_signature"]
    assert await _snapshot(group, offer) == before


async def test_simple_preview_requires_explicit_typed_axis_values(simple):
    group, offer = simple
    before = await _snapshot(group, offer)
    path = _path(group.product.id)

    async def preview(names, overrides=()):
        body = _body(group, offer, names, overrides)
        return _ok(await group.client.post(path, headers=group.headers(), json=body))

    inherited = await preview(("material",))
    assert not inherited["locally_ready"]
    assert any(item["code"] == "MISSING_AXIS_VALUE" for item in inherited["conflicts"])
    valid = await preview(("material", "flag"), ((offer, "material", "0"), (offer, "flag", False)))
    assert valid["locally_ready"]
    assert valid["retained_offer"]["proposed_values"] == {
        str(group.attrs["material"].id): "0", str(group.attrs["flag"].id): False,
    }
    for names, values in (
        ((), ()), (("multiple",), ()), (("foreign",), ()),
        (("size",), ((offer, "size", {"option_id": str(group.options["foreign"].id)}),)),
        (("color",), ((group.offers[1], "color", "#aB12cd"),)),
    ):
        result = await preview(names, values)
        assert not result["locally_ready"] and result["conflicts"]
    duplicate = await group.client.post(path, headers=group.headers(), json=_body(group, offer, ("size", "size")))
    assert duplicate.status_code == 422
    assert await _snapshot(group, offer) == before


async def test_simple_preview_access_versions_and_absence_of_confirmation(simple, monkeypatch):
    group, offer = simple
    path = _path(group.product.id)
    body = _body(group, offer)
    before = await _snapshot(group, offer)
    assert (await group.client.post(path, headers=group.headers(group.other), json=body)).status_code == 404
    assert (await group.client.post(path, headers=group.headers(group.reader), json=body)).status_code == 403
    assert (await group.client.post(path, headers=group.headers(), json=body | {"expected_version": 2})).status_code == 409
    stale_offer = body | {"expected_offer": {"id": str(offer.id), "version": offer.version + 1}}
    assert (await group.client.post(path, headers=group.headers(), json=stale_offer)).status_code == 409
    assert (await group.client.post(path, headers=group.headers(), json=body | {"owner_id": str(group.other.id)})).status_code == 422
    assert (await group.client.post(path, headers=group.headers(), json=body | {"sku": "NEW-SKU"})).status_code == 422
    assert (await group.client.put(path.removesuffix("/preview"), headers=group.headers(), json=body)).status_code in (404, 405)
    monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", False)
    assert (await group.client.post(path, headers=group.headers(), json=body)).status_code == 404
    assert await _snapshot(group, offer) == before


async def test_simple_preview_rejects_ambiguous_offers_and_other_kinds(simple):
    group, offer = simple
    path = _path(group.product.id)
    async with group.sessions() as db, db.begin():
        product = await db.get(CatalogProduct, group.product.id)
        product.status = "draft"
        actual = await db.get(CatalogOffer, offer.id)
        actual.status = "draft"
    # Действующий черновик также поддержан: ни его статус, ни SKU не меняются.
    result = _ok(await group.client.post(path, headers=group.headers(), json=_body(group, offer)))
    assert result["locally_ready"] and result["product_status"] == "draft"
    async with group.sessions() as db, db.begin():
        db.add(CatalogOffer(user_id=group.owner.id, product_id=group.product.id, sku=f"extra-{uuid4()}"))
    query = _body(group, offer)
    assert (await group.client.post(path, headers=group.headers(), json=query)).status_code == 409
    query.pop("expected_offer")
    result = _ok(await group.client.post(path, headers=group.headers(), json=query))
    assert not result["axis_preview_performed"] and result["retained_offer"] is None
    assert result["offers_by_status"]["draft"] == 2 and result["conflicts"][0]["code"] == "OFFER_COUNT_INVALID"
    async with group.sessions() as db, db.begin():
        product = await db.get(CatalogProduct, group.product.id)
        product.kind = "fixed_bundle"
    assert (await group.client.post(path, headers=group.headers(), json=query)).status_code == 422


async def test_simple_preview_archived_deleted_and_empty_groups_are_not_rewritten(simple):
    group, offer = simple
    path = _path(group.product.id)
    async with group.sessions() as db, db.begin():
        db.add_all([
            CatalogOffer(user_id=group.owner.id, product_id=group.product.id, sku=f"archived-{uuid4()}",
                         status="archived"),
            CatalogOffer(user_id=group.owner.id, product_id=group.product.id, sku=f"deleted-{uuid4()}",
                         deleted_at=datetime.now(timezone.utc)),
        ])
    before = await _snapshot(group, offer)
    result = _ok(await group.client.post(path, headers=group.headers(), json=_body(group, offer)))
    assert result["locally_ready"]  # Только текущая локальная комбинация, не разрешение трансформации.
    assert result["offers_by_status"] == {"draft": 0, "active": 1, "archived": 1, "deleted": 1}
    assert len(result["archived_offers"]) == 1
    assert result["warnings"] and all(not item["blocking"] for item in result["warnings"])
    assert await _snapshot(group, offer) == before

    async with group.sessions() as db, db.begin():
        actual = await db.get(CatalogOffer, offer.id)
        actual.status = "archived"
    payload = _body(group, offer)
    payload.pop("expected_offer")
    missing = _ok(await group.client.post(path, headers=group.headers(), json=payload))
    assert missing["retained_offer"] is None and not missing["locally_ready"]
    assert missing["conflicts"][0]["code"] == "OFFER_COUNT_INVALID"
