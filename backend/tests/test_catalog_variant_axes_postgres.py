"""Сквозной HTTP-контракт изменения осей на мигрированной PostgreSQL."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
import requests
from sqlalchemy import delete, event, func, inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import create_app
from core.database import Database
from models.catalog import (
    CatalogAttributeDefinition, CatalogAttributeOption, CatalogOffer,
    CatalogOfferAttributeValue, CatalogOfferRevision, CatalogProduct,
    CatalogProductAttributeValue, CatalogProductRevision, CatalogProductVariantAxis,
)
from models.subscription_model import Subscription, SubscriptionStatus
from models.tariffs_model import TariffLimit, TariffPlan
from models.tokens_model import APIToken, Marketplace
from models.wb_price import WbPriceCurrent
from models.wb_stock import WbStock
from services.catalog_draft_service import catalog_offer_variant_signature
from settings import config
from test_catalog_schema_postgres import _draft_test_engine, _seller_fixture, pytestmark
from utils.jwt import create_access_token


@dataclass
class Group:
    sessions: async_sessionmaker
    client: httpx.AsyncClient
    owner: object
    other: object
    reader: object
    product: CatalogProduct
    offers: list[CatalogOffer]
    attrs: dict[str, CatalogAttributeDefinition]
    options: dict[str, CatalogAttributeOption]

    def headers(self, user=None):
        return {"Authorization": f"Bearer {create_access_token({'sub': str((user or self.owner).id), 'sv': 1})}"}

    @property
    def path(self):
        return f"/catalog/products/{self.product.id}/variant-axes"

    def body(self, names, overrides=()):
        return {
            "attribute_ids": [str(self.attrs[name].id) for name in names],
            "offer_values": [
                {"offer_id": str(offer.id), "attribute_id": str(self.attrs[name].id), "value": value}
                for offer, name, value in overrides
            ],
        }

    async def preview(self, body, user=None):
        return await self.client.post(f"{self.path}/preview", headers=self.headers(user), json=body)

    async def confirm(self, body, preview, *, key=None, user=None):
        return await self.client.put(
            self.path, headers=self.headers(user),
            json=body | {"preview_token": preview["preview_token"], "idempotency_key": str(key or uuid4())},
        )

    async def snapshot(self):
        async with self.sessions() as db:
            queries = (
                select(CatalogProduct.version, CatalogProduct.updated_at).where(CatalogProduct.id == self.product.id),
                select(*CatalogOffer.__table__.columns).where(CatalogOffer.product_id == self.product.id)
                .order_by(CatalogOffer.id),
                select(*CatalogProductVariantAxis.__table__.columns)
                .where(CatalogProductVariantAxis.product_id == self.product.id).order_by(CatalogProductVariantAxis.position),
                select(*CatalogOfferAttributeValue.__table__.columns)
                .where(CatalogOfferAttributeValue.offer_id.in_(select(CatalogOffer.id).where(
                    CatalogOffer.product_id == self.product.id,
                )))
                .order_by(CatalogOfferAttributeValue.offer_id, CatalogOfferAttributeValue.attribute_id,
                          CatalogOfferAttributeValue.position),
                select(func.count()).select_from(CatalogProductRevision)
                .where(CatalogProductRevision.product_id == self.product.id),
                select(func.count()).select_from(CatalogOfferRevision)
                .where(CatalogOfferRevision.offer_id.in_(select(CatalogOffer.id).where(
                    CatalogOffer.product_id == self.product.id,
                ))),
                select(*WbPriceCurrent.__table__.columns).where(WbPriceCurrent.user_id == self.owner.id)
                .order_by(WbPriceCurrent.id),
                select(*WbStock.__table__.columns).where(WbStock.user_id == self.owner.id).order_by(WbStock.id),
            )
            return [(await db.execute(query)).all() for query in queries]


@pytest_asyncio.fixture
async def group(monkeypatch):
    def unexpected_http(*args, **kwargs):
        pytest.fail("Локальная операция с осями не должна обращаться к площадкам")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected_http)
    monkeypatch.setattr(requests.Session, "request", unexpected_http)
    monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)
    engine = _draft_test_engine()
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(Database, "_async_session_maker", sessions)
    owner, other, reader = [_seller_fixture() for _ in range(3)]
    token_id = None

    try:
        now = datetime.now(timezone.utc)
        async with sessions() as db, db.begin():
            tariffs = [TariffPlan(id=uuid4(), code=f"test-{uuid4()}", name="Тест", description="Тест",
                                  is_public=False) for _ in range(2)]
            db.add_all([owner, other, reader, *tariffs])
            await db.flush()
            db.add_all([
                TariffLimit(tariff_id=tariffs[0].id, limit_type="catalog_write", limit_value=1),
                TariffLimit(tariff_id=tariffs[1].id, limit_type="catalog_read", limit_value=1),
                *(Subscription(user_id=u.id, tariff_id=tariffs[u is reader].id, status=SubscriptionStatus.ACTIVE,
                               current_period_start=now - timedelta(days=1), current_period_end=now + timedelta(days=1))
                  for u in (owner, other, reader)),
            ])
            product = CatalogProduct(user_id=owner.id, kind="variable", status="active", title="Тестовая группа")
            attrs = {}
            for name, kind in (("color", "color"), ("size", "enum"), ("material", "number"),
                               ("flag", "boolean"), ("multiple", "string"), ("foreign", "enum")):
                attrs[name] = CatalogAttributeDefinition(
                    user_id=other.id if name == "foreign" else owner.id, slug=name, type=kind,
                    required=True, multiple=name == "multiple", is_variant_axis=name != "multiple",
                    allow_custom=name == "color", allow_offer_override=True,
                )
            token = APIToken(user_id=owner.id, marketplace=Marketplace.WILDBERRIES,
                             encrypted_token="synthetic-revoked-token", is_active=False, is_revoked=True)
            db.add_all([product, token, *attrs.values()])
            await db.flush()
            token_id = token.id
            axes = [
                CatalogProductVariantAxis(user_id=owner.id, product_id=product.id,
                                          attribute_id=attrs[key].id, position=position)
                for position, key in enumerate(("color", "size"))
            ]
            options = {}
            for key, name, label in (("red", "color", "Красный"), ("blue", "color", "Синий"),
                                     ("s", "size", "S"), ("m", "size", "M"),
                                     ("foreign", "foreign", "Чужой вариант")):
                options[key] = CatalogAttributeOption(user_id=attrs[name].user_id, attribute_id=attrs[name].id,
                                                      code=key, label=label)
            offers = [CatalogOffer(user_id=owner.id, product_id=product.id, sku=f"SKU-{i + 1:03}",
                                   status="archived" if i == 4 else "active") for i in range(5)]
            db.add_all([*axes, *options.values(), *offers])
            await db.flush()
            for i, offer in enumerate(offers[:4]):
                color, size = ("red" if i < 2 else "blue"), ("s" if i % 2 == 0 else "m")
                values = [
                    CatalogOfferAttributeValue(user_id=owner.id, offer_id=offer.id, attribute_id=attrs[name].id,
                                               value_type=attrs[name].type, option_id=options[option].id,
                                               position=0, multiple=False)
                    for name, option in (("color", color), ("size", size))
                ]
                offer.variant_signature = catalog_offer_variant_signature(offer, axes, values)
                db.add_all(values)
                nm_id = 12100 + i
                db.add_all([
                    WbPriceCurrent(user_id=owner.id, token_id=token.id, nm_id=nm_id, size_id=nm_id,
                                   vendor_code=offer.sku, base_price=Decimal("1450.50"),
                                   discounted_price=Decimal("1380.25")),
                    WbStock(user_id=owner.id, token_id=token.id, nm_id=nm_id, chrt_id=nm_id, warehouse_id=1,
                            quantity=17 + i, price=Decimal("1380.25")),
                ])
            db.add(CatalogProductAttributeValue(user_id=owner.id, product_id=product.id,
                                                attribute_id=attrs["material"].id, value_type="number",
                                                value_number=Decimal("0")))
        transport = httpx.ASGITransport(app=create_app(), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Group(sessions, client, owner, other, reader, product, offers, attrs, options)
    finally:
        try:
            if token_id is not None:
                # Только временные факты данного теста: соседний комплект проверяет
                # глобальное число записей в общей одноразовой базе. Историю каталога
                # сохраняем, не отключая проверку неизменности ревизий.
                async with sessions() as db, db.begin():
                    for model in (WbPriceCurrent, WbStock):
                        await db.execute(delete(model).where(model.user_id == owner.id, model.token_id == token_id))
                    await db.execute(delete(APIToken).where(APIToken.user_id == owner.id, APIToken.id == token_id))
        finally:
            await engine.dispose()


def _ok(response):
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store", response.text
    return response.json()


async def test_axis_preview_read_only_and_returns_machine_conflicts(group):
    before = await group.snapshot()
    current_ids = [str(group.attrs[name].id) for name in ("color", "size")]
    assert [row["attribute_id"] for row in _ok(await group.client.get(group.path, headers=group.headers()))["items"]] == current_ids

    collision = _ok(await group.preview(group.body(["color"])))
    ids = [str(offer.id) for offer in group.offers[:4]]
    assert not collision["can_apply"] and collision["current_axis_ids"] == current_ids
    assert {frozenset(c["offer_ids"]) for c in collision["conflicts"]
            if c["code"] == "DUPLICATE_VARIANT_COMBINATION"} == {frozenset(ids[:2]), frozenset(ids[2:])}

    missing = _ok(await group.preview(group.body(["color", "size", "material"])))
    assert not missing["can_apply"]
    assert {offer for c in missing["conflicts"] if c["code"] == "MISSING_AXIS_VALUE"
            and c["attribute_id"] == str(group.attrs["material"].id) for offer in c["offer_ids"]} == set(ids)
    assert (await group.confirm(group.body(["color"]), collision)).status_code == 422

    permissive = group.body(["color", "size"], [(group.offers[0], "color", "#aB12cd")])
    allowed = _ok(await group.preview(permissive))
    assert allowed["can_apply"]
    assert next(row for row in allowed["offers"] if row["offer_id"] == ids[0])["proposed_values"][
        str(group.attrs["color"].id)
    ] == "#AB12CD"

    foreign_option = group.body(["color", "size"], [
        (group.offers[0], "size", {"option_id": str(group.options["foreign"].id)}),
    ])
    invalid = await group.preview(foreign_option)
    if invalid.status_code == 200:
        assert not invalid.json()["can_apply"]
        assert any(c["code"] == "INVALID_AXIS_VALUE" for c in invalid.json()["conflicts"])
    else:
        assert invalid.status_code == 422

    for keys in (["multiple"], ["color", "color"]):
        response = await group.preview(group.body(keys))
        if response.status_code == 200:
            assert not response.json()["can_apply"]
            assert response.json()["conflicts"]
        else:
            assert response.status_code == 422

    hidden = await group.preview(group.body(["color"]), user=group.other)
    assert hidden.status_code == 404
    assert await group.snapshot() == before
    assert (await group.preview(group.body(["color"]), user=group.reader)).status_code == 403
    assert (await group.client.get(group.path, headers=group.headers(group.reader))).status_code == 403
    foreign = await group.preview(group.body(["foreign"]))
    assert foreign.status_code in {404, 422} or (
        foreign.status_code == 200 and not foreign.json()["can_apply"]
    )
    assert (await group.preview({"attribute_ids": [str(uuid4()) for _ in range(17)]})).status_code == 422


async def test_axis_preview_reports_policy_for_removed_explicit_values(group):
    async with group.sessions() as db, db.begin():
        (await db.get(CatalogAttributeDefinition, group.attrs["size"].id)).allow_offer_override = False
    before = await group.snapshot()
    payload = group.body(["color"])
    preview = _ok(await group.preview(payload))
    assert not preview["can_apply"]
    conflicts = [item for item in preview["conflicts"] if item["code"] == "OFFER_OVERRIDE_POLICY_CONFLICT"]
    assert {offer_id for item in conflicts if item["attribute_id"] == str(group.attrs["size"].id)
            for offer_id in item["offer_ids"]} == {str(offer.id) for offer in group.offers[:4]}
    assert await group.snapshot() == before


async def test_axis_confirmation_reorder_replace_noop_replay_and_commercial_identity(group):
    before = await group.snapshot()
    reversed_axes = group.body(["size", "color"])
    preview = _ok(await group.preview(reversed_axes))
    assert preview["can_apply"] and preview["reordered"]
    assert len(preview["offers"]) == 4
    signatures = {row["offer_id"]: row["current_signature"] for row in preview["offers"]}
    assert all(value is not None for value in signatures.values())
    assert signatures == {row["offer_id"]: row["proposed_signature"] for row in preview["offers"]}
    key1, key2 = uuid4(), uuid4()
    responses = await asyncio.gather(
        group.confirm(reversed_axes, preview, key=key1), group.confirm(reversed_axes, preview, key=key2),
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = responses[0].status_code == 200
    applied = _ok(responses[0] if winner else responses[1])
    replay = _ok(await group.confirm(reversed_axes, preview, key=key1 if winner else key2))
    assert replay["replayed"] and replay["product_version"] == applied["product_version"]
    assert not applied["replayed"] and applied["product_version"] == preview["product_version"] + 1
    assert not applied["changed_offer_ids"]
    assert (await group.confirm(group.body(["color", "size"]), preview,
                                key=key1 if winner else key2)).status_code == 409

    unchanged = await group.snapshot()
    again = _ok(await group.preview(reversed_axes))
    assert _ok(await group.confirm(reversed_axes, again))["product_version"] == applied["product_version"]
    # Сравниваем предметные данные и истории, не механизм хранения чека команды.
    assert await group.snapshot() == unchanged

    material = [(offer, "material", "0" if index % 2 == 0 else "2.12345678")
                for index, offer in enumerate(group.offers[:4])]
    added = group.body(["color", "size", "material"], material)
    add_preview = _ok(await group.preview(added))
    assert add_preview["can_apply"]
    assert _ok(await group.confirm(added, add_preview))["product_version"] == applied["product_version"] + 1

    boolean = [(offer, "flag", False) for offer in group.offers[:4]]
    replace = group.body(["material", "color", "flag"], boolean)
    replace_preview = _ok(await group.preview(replace))
    assert replace_preview["can_apply"] and replace_preview["removed_axis_ids"] == [str(group.attrs["size"].id)]
    assert {row["proposed_values"][str(group.attrs["flag"].id)] for row in replace_preview["offers"]} == {False}
    final = _ok(await group.confirm(replace, replace_preview))
    assert set(final["changed_offer_ids"]) == {str(offer.id) for offer in group.offers[:4]}
    actual = [row["attribute_id"] for row in _ok(await group.client.get(group.path, headers=group.headers()))["items"]]
    assert actual == replace["attribute_ids"]

    after = await group.snapshot()
    keep = lambda rows: {(row.id, row.sku, row.product_id, row.status, row.created_at) for row in rows}
    assert keep(before[1]) == keep(after[1]) and before[-2:] == after[-2:]
    assert next(row for row in before[1] if row.status == "archived") == next(
        row for row in after[1] if row.status == "archived"
    )
    size = group.attrs["size"].id
    assert [row for row in before[3] if row.attribute_id == size] == [row for row in after[3] if row.attribute_id == size]
    assert len({row.variant_signature for row in after[1] if row.status == "active"}) == 4
    assert after[4][0][0] > before[4][0][0] and after[5][0][0] > before[5][0][0]
    parent_history = _ok(await group.client.get(group.path.replace("/variant-axes", "/revisions"),
                                               headers=group.headers()))["items"]
    product_change = parent_history[0]["snapshot"]["variant_axis_change"]
    assert set(product_change) == {"before", "after", "changed_offer_ids"}
    assert product_change["after"] == replace["attribute_ids"]
    assert set(product_change["changed_offer_ids"]) == set(final["changed_offer_ids"])
    offer_url = group.path.replace("/variant-axes", f"/offers/{group.offers[0].id}/revisions")
    offer_history = _ok(await group.client.get(offer_url, headers=group.headers()))["items"]
    offer_change = offer_history[0]["snapshot"]["variant_axis_change"]
    assert offer_change["signature_before"] != offer_change["signature_after"]
    assert any(change["after"] == [False] for change in offer_change["attribute_changes"])


async def test_axis_confirmation_swaps_active_signatures_without_intermediate_collision(group):
    first, third = group.offers[0], group.offers[2]
    proposal = group.body(["color", "size"], [
        (first, "color", {"option_id": str(group.options["blue"].id)}),
        (third, "color", {"option_id": str(group.options["red"].id)}),
    ])
    preview = _ok(await group.preview(proposal))
    assert preview["can_apply"]
    found = {row["offer_id"]: row for row in preview["offers"]}
    a, b = found[str(first.id)], found[str(third.id)]
    assert a["current_signature"] == b["proposed_signature"]
    assert b["current_signature"] == a["proposed_signature"]
    result = _ok(await group.confirm(proposal, preview))
    assert set(result["changed_offer_ids"]) == {str(first.id), str(third.id)}


@pytest.mark.parametrize("change", ["product", "offer", "new_offer", "definition", "option", "value"])
async def test_axis_confirmation_requires_new_preview_after_dependency_change(group, change):
    proposal = group.body(["size", "color"])
    preview = _ok(await group.preview(proposal))
    async with group.sessions() as db, db.begin():
        if change == "product":
            (await db.get(CatalogProduct, group.product.id)).version += 1
        elif change == "offer":
            (await db.get(CatalogOffer, group.offers[0].id)).version += 1
        elif change == "new_offer":
            db.add(CatalogOffer(user_id=group.owner.id, product_id=group.product.id, sku="LATE-SKU"))
        elif change == "definition":
            (await db.get(CatalogAttributeDefinition, group.attrs["size"].id)).required = False
        elif change == "option":
            (await db.get(CatalogAttributeOption, group.options["red"].id)).label = "Иное название"
        elif change == "value":
            key = group.owner.id, group.offers[0].id, group.attrs["size"].id, 0
            (await db.get(CatalogOfferAttributeValue, key)).option_id = group.options["m"].id
    before = await group.snapshot()
    response = await group.confirm(proposal, preview)
    assert response.status_code == 409, response.text
    assert await group.snapshot() == before


@pytest.mark.parametrize("failure_point", ["signature", "history"])
async def test_axis_confirmation_rolls_back_whole_group(group, failure_point):
    proposal = group.body(["size", "color", "material"], [
        (offer, "material", str(i)) for i, offer in enumerate(group.offers[:4])
    ])
    preview = _ok(await group.preview(proposal))
    assert preview["can_apply"]
    before = await group.snapshot()
    called = []

    def fail_write(session, flush_context, instances):
        history = any(isinstance(row, (CatalogProductRevision, CatalogOfferRevision)) for row in session.new)
        signatures = any(isinstance(row, CatalogOffer) and inspect(row).attrs.variant_signature.history.has_changes()
                         for row in session.dirty)
        if (failure_point == "history" and history) or (failure_point == "signature" and signatures):
            called.append(failure_point)
            raise RuntimeError("Управляемый сбой транзакции изменения осей")

    from sqlalchemy.orm import Session

    event.listen(Session, "before_flush", fail_write)
    try:
        response = await group.confirm(proposal, preview)
        assert response.status_code == 500, response.text
        assert called == [failure_point]
    finally:
        event.remove(Session, "before_flush", fail_write)
    assert await group.snapshot() == before
    assert (await group.confirm(proposal, preview)).status_code == 200


async def test_axis_noop_receipt_replays_after_catalog_change_without_revisions(group):
    request = group.body(["color", "size"])
    preview = _ok(await group.preview(request))
    before = await group.snapshot()
    key = uuid4()
    initial = _ok(await group.confirm(request, preview, key=key))
    assert not initial["replayed"] and initial["changed_offer_ids"] == []
    assert await group.snapshot() == before

    reordered = group.body(["size", "color"])
    new_preview = _ok(await group.preview(reordered))
    updated = _ok(await group.confirm(reordered, new_preview))
    assert updated["product_version"] > initial["product_version"]

    replay = _ok(await group.confirm(request, preview, key=key))
    assert replay == {**initial, "replayed": True}
    assert (await group.confirm(reordered, new_preview, key=key)).status_code == 409


async def test_axis_noop_key_serializes_identical_and_different_commands(group):
    request = group.body(["color", "size"])
    next_request = group.body(["size", "color"])
    preview = _ok(await group.preview(request))
    next_preview = _ok(await group.preview(next_request))
    key = uuid4()
    before = await group.snapshot()
    replies = await asyncio.gather(*(group.confirm(request, preview, key=key) for _ in range(2)))
    assert sorted(_ok(reply)["replayed"] for reply in replies) == [False, True]
    assert await group.snapshot() == before

    different_key = uuid4()
    replies = await asyncio.gather(
        group.confirm(request, preview, key=different_key),
        group.confirm(next_request, next_preview, key=different_key),
    )
    assert sorted(reply.status_code for reply in replies) == [200, 409]


async def test_axis_noop_receipt_failure_is_retryable_and_archived_replay_is_stable(group):
    from models.catalog import CatalogVariantAxisReceipt

    request = group.body(["color", "size"])
    preview = _ok(await group.preview(request))
    key = uuid4()
    before = await group.snapshot()

    def fail_receipt(session, *_):
        if any(isinstance(row, CatalogVariantAxisReceipt) for row in session.new):
            raise RuntimeError("Искусственный отказ сохранения квитанции")

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    event.listen(Session, "before_flush", fail_receipt)
    try:
        assert (await group.confirm(request, preview, key=key)).status_code == 500
    finally:
        event.remove(Session, "before_flush", fail_receipt)

    assert await group.snapshot() == before
    initial = _ok(await group.confirm(request, preview, key=key))
    assert not initial["replayed"]

    async with group.sessions() as db, db.begin():
        product = await db.get(CatalogProduct, group.product.id)
        product.status = "archived"
        product.version += 1

    assert _ok(await group.confirm(request, preview, key=key)) == {**initial, "replayed": True}
    assert (await group.confirm(request, preview, key=uuid4())).status_code == 404
