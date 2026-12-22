"""Локальный предпросмотр преобразования: HTTP + мигрированная PostgreSQL."""

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.catalog import (
    CatalogOffer, CatalogOfferAttributeValue, CatalogOfferRevision, CatalogProduct, CatalogProductAttributeValue,
    CatalogProductRevision, CatalogProductVariantAxis, CatalogVariantAxisReceipt,
)
from services import catalog_product_conversion_service as conversion_service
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


@pytest.mark.parametrize("explicit_none", [False, True])
async def test_simple_preview_accepts_optional_offer_snapshot_without_writes(simple, explicit_none):
    group, offer = simple
    before = await _snapshot(group, offer)
    path, body = _path(group.product.id), _body(group, offer)
    expected = _ok(await group.client.post(path, headers=group.headers(), json=body))
    body.pop("expected_offer")
    if explicit_none:
        body["expected_offer"] = None
    result = _ok(await group.client.post(path, headers=group.headers(), json=body))
    assert result == expected and result["locally_ready"]
    assert not result["can_apply"] and not result["execution_supported"]
    assert await _snapshot(group, offer) == before


@pytest.mark.parametrize("with_snapshot", [False, True])
async def test_simple_preview_missing_offer_after_count_returns_conflict(simple, monkeypatch, with_snapshot):
    group, offer = simple
    before = await _snapshot(group, offer)
    path, body = _path(group.product.id), _body(group, offer)
    if not with_snapshot:
        body.pop("expected_offer")
    original = AsyncSession.scalar
    intercepted = False

    async def missing_offer(session, statement, *args, **kwargs):
        nonlocal intercepted
        result = await original(session, statement, *args, **kwargs)
        # Имитируем нарушение согласованности результата выборки, не меняя строки БД.
        descriptions = getattr(statement, "column_descriptions", [])
        if descriptions and descriptions[0].get("expr") is CatalogOffer:
            assert isinstance(result, CatalogOffer) and result.id == offer.id
            intercepted = True
            return None
        return result

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "scalar", missing_offer)
        response = await group.client.post(path, headers=group.headers(), json=body)
    assert intercepted and response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "OFFERS_CHANGED"
    assert response.headers["cache-control"] == "private, no-store"
    assert await _snapshot(group, offer) == before


@pytest.mark.parametrize("defect, code", [
    ("status", "OFFER_STATUS_MISMATCH"),
    ("signature", "SIMPLE_VARIANT_STATE_CONFLICT"),
    ("axes", "SIMPLE_VARIANT_STATE_CONFLICT"),
])
async def test_simple_preview_reports_existing_inconsistent_state_without_repair(simple, defect, code):
    group, offer = simple
    async with group.sessions() as db, db.begin():
        actual = await db.get(CatalogOffer, offer.id)
        if defect == "status":
            actual.status = "draft"
        elif defect == "signature":
            actual.variant_signature = "a" * 64
        else:
            db.add(CatalogProductVariantAxis(
                user_id=group.owner.id, product_id=group.product.id,
                attribute_id=group.attrs["color"].id, position=0,
            ))
    before = await _snapshot(group, offer)
    result = _ok(await group.client.post(
        _path(group.product.id), headers=group.headers(), json=_body(group, offer),
    ))
    assert result["axis_preview_performed"]
    assert any(issue["code"] == code and issue["blocking"] and str(offer.id) in issue["offer_ids"]
               for issue in result["conflicts"])
    assert not result["locally_ready"] and not result["can_apply"] and not result["execution_supported"]
    assert result["retained_offer"]["offer_id"] == str(offer.id)
    assert result["retained_offer"]["sku"] == offer.sku and result["retained_offer"]["version"] == offer.version
    if defect == "status":
        assert result["product_status"] == "active" and result["retained_offer"]["status"] == "draft"
    elif defect == "signature":
        assert result["stored_variant_signature"] == "a" * 64
    else:
        assert result["current_axis_ids"] == [str(group.attrs["color"].id)]
    assert await _snapshot(group, offer) == before


async def test_simple_preview_observes_one_snapshot_without_blocking_writer(simple, monkeypatch):
    group, offer = simple
    path, body = _path(group.product.id), _body(group, offer)
    before = await _snapshot(group, offer)
    initial = _ok(await group.client.post(path, headers=group.headers(), json=body))
    assert await _snapshot(group, offer) == before
    original = conversion_service.preview_axis_impact
    writer_snapshot = None
    new_sku = f"updated-{uuid4()}"

    async def write_dependent_rows():
        async with group.sessions() as db, db.begin():
            product = await db.get(CatalogProduct, group.product.id)
            product.version += 1
            product.status = "draft"
            actual = await db.get(CatalogOffer, offer.id)
            actual.version += 1
            actual.status = "draft"
            actual.sku = new_sku
            actual.variant_signature = "b" * 64
            value = await db.get(
                CatalogOfferAttributeValue, (group.owner.id, offer.id, group.attrs["size"].id, 0),
            )
            value.option_id = group.options["m"].id
        return await _snapshot(group, offer)

    async def interleaved(*args, **kwargs):
        nonlocal writer_snapshot
        if writer_snapshot is None:
            # Счётчик и предложение уже прочитаны; следующий запрос осей ещё не выполнен.
            # Независимый коммит должен завершиться без ожидания завершения HTTP-предпросмотра.
            writer_snapshot = await asyncio.wait_for(write_dependent_rows(), timeout=5)
        return await original(*args, **kwargs)

    monkeypatch.setattr(conversion_service, "preview_axis_impact", interleaved)
    observed = _ok(await group.client.post(path, headers=group.headers(), json=body))
    assert writer_snapshot is not None and writer_snapshot != before
    assert observed == initial
    assert await _snapshot(group, offer) == writer_snapshot

    stale = await group.client.post(path, headers=group.headers(), json=body)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "VERSION_CONFLICT"
    revised = body | {"expected_version": group.product.version + 1}
    stale_offer = await group.client.post(path, headers=group.headers(), json=revised)
    assert stale_offer.status_code == 409 and stale_offer.json()["error"]["code"] == "OFFERS_CHANGED"
    revised["expected_offer"] = {"id": str(offer.id), "version": offer.version + 1}
    current = _ok(await group.client.post(path, headers=group.headers(), json=revised))
    retained = current["retained_offer"]
    assert current["product_version"] == group.product.version + 1 and current["product_status"] == "draft"
    assert current["offers_by_status"] == {"draft": 1, "active": 0, "archived": 0, "deleted": 0}
    assert retained["offer_id"] == str(offer.id) and retained["sku"] == new_sku
    assert retained["version"] == offer.version + 1 and retained["status"] == "draft"
    assert retained["proposed_values"][str(group.attrs["size"].id)] == {"option_id": str(group.options["m"].id)}
    assert retained["proposed_signature"] != initial["retained_offer"]["proposed_signature"]
    assert current["stored_variant_signature"] == "b" * 64
    assert not current["locally_ready"] and not current["can_apply"] and not current["execution_supported"]
    assert await _snapshot(group, offer) == writer_snapshot
