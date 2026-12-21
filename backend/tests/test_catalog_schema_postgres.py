"""Проверки схемы каталога на отдельной мигрированной PostgreSQL."""

import asyncio
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from models.catalog import (
    CatalogAttributeDefinition, CatalogAttributeOption, CatalogOffer, CatalogOfferRevision,
    CatalogProduct, CatalogProductAttributeValue, CatalogOfferAttributeValue, CatalogProductRevision,
    CatalogProductVariantAxis,
)
from models.users_model import User
from services import catalog_draft_service as drafts
from settings import config


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("WB_TEST_CATALOG_POSTGRES") != "1", reason="Нужна тестовая PostgreSQL"),
]


async def test_catalog_four_draft_forms_owner_scope_and_reserved_archived_sku():
    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "Нужна одноразовая БД"
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owners = [uuid4() for _ in range(3)]
                for i, owner in enumerate(owners):
                    session.add(User(
                        id=owner, email=f"{owner}@example.invalid", phone=f"0000000090{i}",
                        full_name="Тестовый продавец", entity_type="individual", hashed_password="fixture",
                        account_kind="showcase_demo" if owner == owners[2] else "seller",
                    ))
                await session.flush()

                kinds = ("simple", "variable", "fixed_bundle", "variable_bundle")
                products = [CatalogProduct(user_id=owners[0], kind=kind) for kind in kinds]
                other = CatalogProduct(user_id=owners[1], kind="simple", title="Другой товар")
                session.add_all([*products, other])
                await session.flush()
                assert {p.kind for p in products} == set(kinds)
                assert all(p.status == "draft" and p.version == 1 for p in products)
                first = CatalogOffer(user_id=owners[0], product_id=products[0].id, sku="  SKU-07 ")
                second = CatalogOffer(user_id=owners[1], product_id=other.id, sku="sku-07")
                session.add_all([first, second])
                await session.flush()
                assert first.sku == "  SKU-07 " and first.sku_normalized == second.sku_normalized == "sku-07"
                assert first.version == 1 and first.status == "draft"
                first.status = "archived"
                await session.flush()

                async def must_reject(record, constraint):
                    with pytest.raises(IntegrityError, match=constraint):
                        async with session.begin_nested():
                            session.add(record)
                            await session.flush()

                await must_reject(
                    CatalogOffer(user_id=owners[0], product_id=products[1].id, sku="\tSku-07\r\n"),
                    "uq_catalog_offers_owner_sku",
                )
                await must_reject(
                    CatalogOffer(user_id=owners[1], product_id=products[0].id, sku="foreign"),
                    "fk_catalog_offers_owner_product",
                )
                await must_reject(
                    CatalogOffer(user_id=owners[0], product_id=products[0].id, sku=" \t\n "),
                    "ck_catalog_offers_sku",
                )
                await must_reject(
                    CatalogProduct(user_id=owners[2], kind="simple"), "fk_catalog_products_seller",
                )
                await must_reject(
                    CatalogProduct(user_id=owners[2], kind="simple", account_kind="showcase_demo"),
                    "ck_catalog_products_seller",
                )
                await must_reject(
                    CatalogProduct(user_id=owners[0], kind="variable_and_bundle"), "ck_catalog_products_kind",
                )
                await must_reject(
                    CatalogProduct(user_id=owners[0], kind="simple", status="published"),
                    "ck_catalog_products_status",
                )
                await must_reject(
                    CatalogProduct(user_id=owners[0], kind="simple", version=0),
                    "ck_catalog_products_version",
                )
                with pytest.raises(IntegrityError, match="fk_catalog_offers_owner_product"):
                    async with session.begin_nested():
                        await session.execute(delete(CatalogProduct).where(CatalogProduct.id == products[0].id))
                assert set(await session.scalars(select(CatalogOffer.id).where(
                    CatalogOffer.user_id.in_(owners),
                ))) == {first.id, second.id}
                stored = await session.scalars(select(CatalogProduct.id).where(
                    CatalogProduct.user_id.in_(owners),
                ))
                assert set(stored) == {other.id, *(p.id for p in products)}
            await transaction.rollback()
    finally:
        await engine.dispose()


def _draft_test_engine():
    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "Нужна одноразовая БД"
    return create_async_engine(url)


def _seller_fixture(**overrides):
    identity = uuid4()
    fields = {
        "id": identity, "email": f"{identity}@example.invalid", "phone": str(identity.int)[-11:],
        "entity_type": "individual", "full_name": "Тестовый продавец", "hashed_password": "fixture",
    }
    return User(**(fields | overrides))


async def test_catalog_activation_rejects_stale_offer_snapshot():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()

                async def create_ready_product(sku):
                    product = await drafts.create_catalog_draft(
                        session, owner_id=owner.id, request_id=uuid4(),
                        fields={"kind": "simple", "title": "Товар"},
                    )
                    offer = await drafts.create_catalog_offer_draft(
                        session, owner_id=owner.id, product_id=product.id, request_id=uuid4(), sku=sku,
                    )
                    preview = await drafts.preview_catalog_draft_activation(
                        session, owner_id=owner.id, product_id=product.id,
                    )
                    assert preview["ready_for_local_activation"] is True
                    snapshot = [(item["id"], item["version"]) for item in preview["offers_snapshot"]]
                    return product, offer, snapshot

                added_product, added_offer, added_snapshot = await create_ready_product("ADD-01")
                await drafts.create_catalog_offer_draft(
                    session, owner_id=owner.id, product_id=added_product.id, request_id=uuid4(), sku="ADD-02",
                )
                with pytest.raises(drafts.CatalogDraftError) as added:
                    await drafts.activate_catalog_draft(
                        session, owner_id=owner.id, product_id=added_product.id, request_id=uuid4(),
                        expected_version=added_product.version, offers_snapshot=added_snapshot,
                    )
                assert added.value.code == "OFFERS_CHANGED"
                await session.refresh(added_product)
                added_offers = (await session.scalars(
                    select(CatalogOffer).where(CatalogOffer.product_id == added_product.id)
                    .order_by(CatalogOffer.id)
                )).all()
                assert (added_product.status, added_product.version) == ("draft", 1)
                assert [(item.status, item.version) for item in added_offers] == [("draft", 1), ("draft", 1)]

                edited_product, edited_offer, edited_snapshot = await create_ready_product("EDIT-01")
                await drafts.update_catalog_offer_draft(
                    session, owner_id=owner.id, product_id=edited_product.id, offer_id=edited_offer.id,
                    request_id=uuid4(), expected_version=1, sku="EDIT-02",
                )
                with pytest.raises(drafts.CatalogDraftError) as edited:
                    await drafts.activate_catalog_draft(
                        session, owner_id=owner.id, product_id=edited_product.id, request_id=uuid4(),
                        expected_version=edited_product.version, offers_snapshot=edited_snapshot,
                    )
                assert edited.value.code == "OFFERS_CHANGED"
                await session.refresh(edited_product)
                await session.refresh(edited_offer)
                assert (edited_product.status, edited_product.version, edited_offer.status, edited_offer.version) == (
                    "draft", 1, "draft", 2,
                )
                assert await session.scalar(select(func.count()).select_from(CatalogProductRevision).where(
                    CatalogProductRevision.product_id.in_((added_product.id, edited_product.id)),
                    CatalogProductRevision.action == "activate",
                )) == 0
                assert await session.scalar(select(func.count()).select_from(CatalogOfferRevision).where(
                    CatalogOfferRevision.offer_id.in_((added_offer.id, edited_offer.id)),
                    CatalogOfferRevision.action == "activate",
                )) == 0
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_catalog_draft_snapshots_scope_and_savepoint(monkeypatch):
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other = _seller_fixture(), _seller_fixture()
                demo = _seller_fixture(account_kind="showcase_demo")
                inactive = _seller_fixture(is_active=False)
                session.add_all((owner, other, demo, inactive))
                await session.flush()
                owner_id = owner.id
                request_id = uuid4()
                kinds = ("simple", "variable", "fixed_bundle", "variable_bundle")
                products = [await drafts.create_catalog_draft(
                    session, owner_id=owner_id, request_id=request_id,
                    fields={"kind": kind, "title": f"  {kind}  ", "description": " Черновик "},
                ) for kind in kinds]
                assert [(p.kind, p.title, p.status, p.version) for p in products] == [
                    (kind, kind, "draft", 1) for kind in kinds
                ]
                product_id = products[0].id

                async def edit(fields, *, version=1, **overrides):
                    args = dict(owner_id=owner_id, product_id=product_id, request_id=uuid4(),
                                expected_version=version, fields=fields) | overrides
                    return await drafts.update_catalog_draft(session, **args)

                for bad_owner in (demo.id, inactive.id, uuid4()):
                    with pytest.raises(drafts.CatalogDraftError) as forbidden:
                        await drafts.create_catalog_draft(
                            session, owner_id=bad_owner, request_id=request_id, fields={"kind": "simple"},
                        )
                    assert forbidden.value.code == "CATALOG_FORBIDDEN"
                for denied_id in (product_id, uuid4()):
                    with pytest.raises(drafts.CatalogDraftError) as hidden:
                        await edit({"title": "Скрытый"}, owner_id=other.id, product_id=denied_id)
                    assert hidden.value.code == "PRODUCT_NOT_FOUND"
                for fields in ({"user_id": other.id}, {"status": "active"}, {"kind": "variable"},
                               {"title": None}, {"brand": "x" * 256}, {"title": "a\0b"},
                               {"description": "\ud800"}):
                    with pytest.raises(drafts.CatalogDraftError):
                        await edit(fields)
                with pytest.raises(drafts.CatalogDraftError) as invalid:
                    await edit({"title": "x"}, version=True)
                assert invalid.value.code == "INVALID_VERSION"
                assert (await edit({"title": "simple", "description": "Черновик"})).version == 1

                edited = await edit({"title": " Версия 2 ", "description": None, "brand": "  Марка "})
                assert (edited.id, edited.version, edited.title, edited.brand) == (product_id, 2, "Версия 2", "Марка")
                with pytest.raises(drafts.CatalogDraftError) as stale:
                    await edit({"title": "Поздняя запись"})
                assert (stale.value.code, stale.value.current_version) == ("VERSION_CONFLICT", 2)

                async def fail_append(*args):
                    raise RuntimeError("Искусственный сбой при сохранении снимка")

                with monkeypatch.context() as patch:
                    patch.setattr(drafts, "_append_revision", fail_append)
                    with pytest.raises(RuntimeError, match="Искусственный сбой"):
                        await edit({"title": "Не сохранится"}, version=2)
                    with pytest.raises(RuntimeError, match="Искусственный сбой"):
                        await drafts.create_catalog_draft(
                            session, owner_id=owner_id, request_id=request_id,
                            fields={"kind": "simple", "title": "Не появится"},
                        )

                revision = CatalogProductRevision
                product = await session.get(CatalogProduct, product_id)
                assert product.title == "Версия 2" and product.version == 2
                assert await session.scalar(select(func.count()).select_from(CatalogProduct).where(CatalogProduct.user_id == owner_id)) == 4
                history = (await session.scalars(
                    select(revision).where(revision.user_id == owner_id, revision.product_id == product_id)
                    .order_by(revision.version)
                )).all()
                assert [(r.version, r.actor_id, r.action, r.snapshot["title"]) for r in history] == [
                    (1, owner_id, "create", "simple"), (2, owner_id, "edit", "Версия 2")
                ]
                assert history[0].request_id == request_id and history[0].snapshot["description"] == "Черновик"
                assert history[1].snapshot["description"] is None
                assert set(history[0].snapshot) == {"kind", "status", "title", "description", "brand", "manufacturer"}
                for statement in (
                    update(revision).where(revision.product_id == product_id).values(action="changed"),
                    delete(revision).where(revision.product_id == product_id),
                    text("TRUNCATE catalog_product_revisions"),
                ):
                    with pytest.raises(IntegrityError, match="История версий товара неизменяема"):
                        async with session.begin_nested():
                            await session.execute(statement)
                with pytest.raises(IntegrityError, match="fk_catalog_product_revisions_owner_product"):
                    async with session.begin_nested():
                        session.add(revision(
                            user_id=other.id, product_id=product_id, version=1, actor_id=other.id,
                            request_id=uuid4(), action="create", snapshot={},
                        ))
                        await session.flush()
                product.status = "archived"
                await session.flush()
                with pytest.raises(drafts.CatalogDraftError) as archived:
                    await edit({"title": "Не менять архив"}, version=2)
                assert archived.value.code == "PRODUCT_NOT_DRAFT"
                assert await session.scalar(select(func.count()).select_from(revision).where(revision.user_id == owner_id)) == 5
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_concurrent_catalog_edit_persists_one_version():
    """Два независимых соединения; оставляем только синтетический товар в одноразовой БД."""
    engine = _draft_test_engine()
    try:
        owner = _seller_fixture()
        owner_id = owner.id
        async with AsyncSession(engine) as session, session.begin():
            session.add(owner)
            product = await drafts.create_catalog_draft(
                session, owner_id=owner_id, request_id=uuid4(), fields={"kind": "simple"},
            )
            product_id = product.id

        ready = asyncio.Event()
        locked = asyncio.Event()

        async def edit(title):
            async with AsyncSession(engine) as session, session.begin():
                if title == "Вторая запись":
                    await asyncio.wait_for(locked.wait(), timeout=10)
                    ready.set()
                product = await drafts.update_catalog_draft(
                    session, owner_id=owner_id, product_id=product_id, request_id=uuid4(),
                    expected_version=1, fields={"title": title},
                )
                if title == "Первая запись":
                    locked.set()
                    await asyncio.wait_for(ready.wait(), timeout=10)
                return product.version

        first, second = await asyncio.wait_for(asyncio.gather(
            edit("Первая запись"), edit("Вторая запись"), return_exceptions=True,
        ), timeout=15)
        assert first == 2 and isinstance(second, drafts.CatalogDraftError)
        assert (second.code, second.current_version) == ("VERSION_CONFLICT", 2)
        async with AsyncSession(engine) as session:
            product = await session.get(CatalogProduct, product_id)
            revision = CatalogProductRevision
            history = (await session.scalars(select(revision).where(
                revision.user_id == owner_id, revision.product_id == product_id,
            ).order_by(revision.version))).all()
            assert (product.version, product.title) == (2, "Первая запись")
            assert [(r.version, r.snapshot["title"]) for r in history] == [(1, ""), (2, "Первая запись")]
    finally:
        await engine.dispose()


async def test_catalog_http_reads_and_writes_only_own_drafts_with_current_entitlement(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import create_app
    from core.database import Database
    from models.subscription_model import Subscription, SubscriptionStatus
    from models.tariffs_model import TariffLimit, TariffPlan
    from utils.jwt import create_access_token, create_demo_token

    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "Нужна одноразовая БД"
    engine = create_async_engine(url)
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(Database, "_async_session_maker", sessions)
    monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", False)
    monkeypatch.setattr(config, "CATALOG_READ_ENABLED", False)
    now = datetime.now(timezone.utc)
    ids = {key: uuid4() for key in ("owner", "other", "none", "expired", "demo", "future", "reader")}
    tariff_id, no_grant_id, read_grant_id = uuid4(), uuid4(), uuid4()
    reader_product_id = uuid4()
    endpoint = "/catalog/products"

    def headers(role, version=1):
        token = create_access_token({"sub": str(ids[role]), "sv": version})
        return {"Authorization": f"Bearer {token}"}

    try:
        async with sessions() as db, db.begin():
            for key, user_id in ids.items():
                db.add(User(
                    id=user_id, email=f"{user_id}@example.invalid", phone=str(user_id.int)[-11:],
                    full_name="Тестовый продавец", entity_type="individual", hashed_password="fixture",
                    account_kind="showcase_demo" if key == "demo" else "seller",
                ))
            for plan_id in (tariff_id, no_grant_id, read_grant_id):
                db.add(TariffPlan(
                    id=plan_id, code=f"test-{plan_id}", name="Тестовый тариф",
                    description="Синтетический тариф", is_public=False,
                ))
            await db.flush()
            db.add(TariffLimit(tariff_id=tariff_id, limit_type="catalog_write", limit_value=1))
            db.add(TariffLimit(tariff_id=read_grant_id, limit_type="catalog_read", limit_value=1))
            db.add(CatalogProduct(id=reader_product_id, user_id=ids["reader"], kind="simple", title="Товар для просмотра"))
            plans = {"none": no_grant_id, "reader": read_grant_id}
            for key in ("owner", "other", "none", "expired", "future", "reader"):
                db.add(Subscription(
                    user_id=ids[key], tariff_id=plans.get(key, tariff_id),
                    status=SubscriptionStatus.ACTIVE,
                    current_period_start=now + timedelta(days=1 if key == "future" else -2),
                    current_period_end=now + timedelta(days=-1 if key == "expired" else 2),
                ))

        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            def create(data=None, role="owner"):
                return client.post(endpoint, json={"kind": "simple"} if data is None else data, headers=headers(role))

            async def assert_catalog_capabilities(role, *, can_list=False, can_write=False):
                profile = await client.get("/dashboard/profile/", headers=headers(role))
                assert profile.status_code == 200, profile.text
                assert profile.headers["cache-control"] == "private, no-store"
                assert profile.json()["capabilities"] == {
                    "catalog_list": can_list, "catalog_write": can_write,
                }

            assert (await client.get("/dashboard/profile/")).status_code == 401
            await assert_catalog_capabilities("owner")
            await assert_catalog_capabilities("reader")

            off_offer = f"{endpoint}/{uuid4()}/offers"
            assert (await client.post(off_offer, json={"sku": "NOT-ENABLED"}, headers=headers("owner"))).status_code == 404
            assert (await client.get(off_offer, headers=headers("owner"))).status_code == 404
            assert (await client.get(
                f"{endpoint}/{uuid4()}/variant-axes", headers=headers("owner"),
            )).status_code == 404
            assert (await client.get(
                f"{endpoint}/{uuid4()}/archive-preview", headers=headers("owner"),
            )).status_code == 404
            assert (await client.get(
                f"{endpoint}/{uuid4()}/preview-delete", headers=headers("owner"),
            )).status_code == 404
            assert (await client.get(f"{endpoint}/{uuid4()}/revisions", headers=headers("owner"))).status_code == 404
            assert (await client.get(f"{endpoint}/{uuid4()}/offers/{uuid4()}/revisions", headers=headers("owner"))).status_code == 404
            assert (await client.get(f"{endpoint}/{uuid4()}/activation-preview", headers=headers("owner"))).status_code == 404
            assert (await client.post(f"{endpoint}/{uuid4()}/activate", json={"expected_version": 1}, headers=headers("owner"))).status_code == 404
            assert (await create()).status_code == 404
            assert (await client.post(
                f"{endpoint}/{uuid4()}/archive", json={"expected_version": 1}, headers=headers("owner"),
            )).status_code == 404
            assert (await client.get(endpoint, headers=headers('owner'))).status_code == 404
            assert (await client.post(
                f"{endpoint}/{uuid4()}/restore", json={"expected_version": 1}, headers=headers("owner"),
            )).status_code == 404
            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)
            assert (await client.post(endpoint, json={"kind": "simple"})).status_code == 401
            demo_token = create_demo_token(ids["demo"])
            denied_demo = await client.post(endpoint, json={"kind": "simple"}, headers={"Authorization": f"Bearer {demo_token}"})
            assert denied_demo.status_code in {401, 403}
            for role in ("none", "expired", "future"):
                assert (await create(role=role)).status_code == 403
                await assert_catalog_capabilities(role)
            assert (await client.get(
                f"{endpoint}/{uuid4()}/attributes",
            )).status_code == 401
            await assert_catalog_capabilities("owner", can_list=True, can_write=True)
            await assert_catalog_capabilities("reader")
            for forbidden in ("user_id", "status", "version", "marketplace_account_id"):
                assert (await create({"kind": "simple", forbidden: str(ids["other"])})).status_code == 422
            assert (await create({"kind": "invalid"})).status_code == 422

            dictionary_url = "/catalog/attributes"
            spec = {
                "slug": "  finish  ", "type": "color", "is_variant_axis": True,
                "options": [
                    {"code": "  oak  ", "label": "  Дуб  ", "color_hex": "#aABbcc"},
                    {"code": "birch", "label": "Берёза"},
                ],
            }

            def create_attribute(payload=None, role="owner"):
                return client.post(dictionary_url, json=spec if payload is None else payload, headers=headers(role))

            assert (await client.post(dictionary_url, json=spec)).status_code == 401
            assert (await client.post(dictionary_url, json=spec, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            assert (await create_attribute(role="reader")).status_code == 403
            assert (await create_attribute(role="expired")).status_code == 403
            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", False)
            assert (await create_attribute()).status_code == 404
            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)
            for invalid in (
                {**spec, "slug": "   "},
                {**spec, "multiple": True},
                {**spec, "required": "true"},
                {**spec, "type": "boolean"},
                {**spec, "options": [{"code": "x", "label": "X", "color_hex": "#abc"}]},
                {**spec, "options": [{"code": "x", "label": "X"}, {"code": " x ", "label": "Y"}]},
                {**spec, "options": [{"code": "x", "label": "  "}]},
                {**spec, "user_id": str(ids["other"])},
                {**spec, "options": [{"code": "x", "label": "X", "id": str(uuid4())}]},
            ):
                assert (await create_attribute(invalid)).status_code == 422, invalid
            outcomes = await asyncio.gather(create_attribute(), create_attribute())
            assert sorted(reply.status_code for reply in outcomes) == [201, 409]
            duplicate = next(reply for reply in outcomes if reply.status_code == 409)
            assert duplicate.json()["error"]["code"] == "ATTRIBUTE_SLUG_CONFLICT"
            own = next(reply for reply in outcomes if reply.status_code == 201)
            assert own.headers["cache-control"] == "private, no-store"
            definition = own.json()
            assert definition == {
                "id": definition["id"], "slug": "finish", "type": "color", "unit": None,
                "required": False, "multiple": False, "allow_custom": False,
                "allow_offer_override": False, "is_variant_axis": True, "sort_order": 0,
                "options": [
                    {"id": definition["options"][0]["id"], "code": "oak", "label": "Дуб", "color_hex": "#aABbcc"},
                    {"id": definition["options"][1]["id"], "code": "birch", "label": "Берёза", "color_hex": None},
                ],
            }
            other = await create_attribute(role="other")
            assert other.status_code == 201
            assert other.json()["id"] != definition["id"]
            amount = await create_attribute({"slug": "weight-rule", "type": "number", "unit": "кг", "sort_order": -5})
            assert amount.status_code == 201 and amount.json()["options"] == []
            def read_dictionary(path="", role="owner", **params):
                return client.get(dictionary_url + path, headers=headers(role), params=params)

            option_path = f"/{definition['id']}/options"
            assert (await client.get(dictionary_url)).status_code == 401
            assert (await client.get(dictionary_url + option_path)).status_code == 401
            for role in ("reader", "expired"):
                assert (await read_dictionary(role=role)).status_code == 403
                assert (await read_dictionary(option_path, role=role)).status_code == 403
            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", False)
            assert (await read_dictionary()).status_code == 404
            assert (await read_dictionary(option_path)).status_code == 404
            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)
            assert (await read_dictionary(limit=101)).status_code == 422
            assert (await read_dictionary(option_path, offset=-1)).status_code == 422
            assert (await read_dictionary(user_id=str(ids["other"]))).status_code == 422
            first = await read_dictionary(limit=1)
            assert first.status_code == 200 and first.headers["cache-control"] == "private, no-store"
            assert first.json() == {
                "items": [{k: v for k, v in amount.json().items() if k != "options"}],
                "limit": 1, "offset": 0, "has_more": True,
            }
            second = (await read_dictionary(limit=1, offset=1)).json()
            assert second == {"items": [{k: v for k, v in definition.items() if k != "options"}],
                              "limit": 1, "offset": 1, "has_more": False}
            assert (await read_dictionary(role="other")).json()["items"][0]["id"] == other.json()["id"]
            assert (await read_dictionary(limit=1, offset=2)).json()["items"] == []
            ordered = sorted(definition["options"], key=lambda row: row["code"])
            for index in (0, 1, 2):
                response = await read_dictionary(option_path, limit=1, offset=index)
                assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
                assert response.json() == {"items": ordered[index:index+1], "limit": 1,
                                           "offset": index, "has_more": index == 0}
            assert (await read_dictionary(f"/{amount.json()['id']}/options")).json()["items"] == []
            foreign = await read_dictionary(f"/{other.json()['id']}/options")
            absent = await read_dictionary(f"/{uuid4()}/options")
            assert foreign.status_code == absent.status_code == 404
            assert foreign.json()["error"] == absent.json()["error"]

            async with sessions() as db:
                definitions = (await db.scalars(select(CatalogAttributeDefinition).where(
                    CatalogAttributeDefinition.user_id.in_(ids.values()),
                ))).all()
                assert {(row.user_id, row.slug) for row in definitions} == {
                    (ids["owner"], "finish"), (ids["other"], "finish"), (ids["owner"], "weight-rule"),
                }
                options = (await db.scalars(select(CatalogAttributeOption).where(
                    CatalogAttributeOption.user_id.in_(ids.values()),
                ))).all()
                assert {(row.user_id, str(row.attribute_id), row.code) for row in options} == {
                    (ids[role], parent, code)
                    for role, parent in (("owner", definition["id"]), ("other", other.json()["id"]))
                    for code in ("oak", "birch")
                }

            many = await create_attribute({
                "slug": "dictionary-pagination-fixture", "type": "enum",
                "options": [{"code": f"code-{n:03}", "label": f"Материал {n}"} for n in range(99, -1, -1)],
            })
            assert many.status_code == 201
            many_id = many.json()["id"]
            many_path = f"/{many_id}/options"
            codes = []
            for offset, length in ((0, 30), (30, 30), (60, 30), (90, 10), (120, 0)):
                response = await read_dictionary(many_path, offset=offset)
                assert response.status_code == 200
                page = response.json()
                assert len(page["items"]) == length and page["has_more"] == (offset < 90)
                codes.extend(item["code"] for item in page["items"])
            assert codes == [f"code-{n:03}" for n in range(100)]
            async with sessions() as db:
                rows = (await db.scalars(select(CatalogAttributeOption).where(
                    CatalogAttributeOption.user_id == ids["owner"],
                    CatalogAttributeOption.attribute_id == UUID(many_id),
                ))).all()
                assert {str(row.id) for row in rows} == {item["id"] for item in many.json()["options"]}

            created = []
            for kind in ("simple", "variable", "fixed_bundle", "variable_bundle"):
                response = await create({"kind": kind, "title": "  Новый товар  ", "brand": "Марка"})
                assert response.status_code == 201, response.text
                created.append(response.json())
                assert response.json() == {
                    "id": response.json()["id"], "version": 1, "status": "draft", "kind": kind,
                    "title": "Новый товар", "description": None, "brand": "Марка", "manufacturer": None,
                }
            assert (await client.get(endpoint)).status_code == 401
            assert (await client.get(endpoint, headers={"Authorization": f"Bearer {demo_token}"})).status_code in {401, 403}
            first = (await client.get(endpoint, headers=headers("owner"), params={"limit": 2})).json()
            second = (await client.get(endpoint, headers=headers("owner"), params={"limit": 2, "offset": 2})).json()
            assert first["has_more"] and not second["has_more"]
            assert (first["limit"], first["offset"], second["offset"]) == (2, 0, 2)
            variable_id = UUID(created[1]["id"])
            axis_url = f"{endpoint}/{variable_id}/variant-axes"
            attrs_url = f"{endpoint}/{variable_id}/attributes"
            sibling_id = UUID(created[0]["id"])
            async with sessions() as db, db.begin():
                material = CatalogAttributeDefinition(user_id=ids["owner"], slug="material-list", type="enum",
                                                      multiple=True, sort_order=0)
                amount = CatalogAttributeDefinition(user_id=ids["owner"], slug="weight", type="number",
                                                    unit="кг", sort_order=5)
                flag = CatalogAttributeDefinition(user_id=ids["owner"], slug="delicate", type="boolean",
                                                  sort_order=6)
                db.add_all([material, amount, flag])
                await db.flush()
                oak = CatalogAttributeOption(user_id=ids["owner"], attribute_id=material.id,
                                             code="oak", label="Дуб")
                birch = CatalogAttributeOption(user_id=ids["owner"], attribute_id=material.id,
                                               code="birch", label="Берёза")
                offer = CatalogOffer(user_id=ids["owner"], product_id=variable_id, sku="LOCAL-ATTRIBUTES")
                empty_offer = CatalogOffer(user_id=ids["owner"], product_id=variable_id, sku="LOCAL-ATTRIBUTES-EMPTY")
                db.add_all([oak, birch, offer, empty_offer])
                await db.flush()
                def saved(attr, **fields):
                    return CatalogProductAttributeValue(user_id=ids["owner"], product_id=variable_id,
                                                        attribute_id=attr.id, value_type=attr.type,
                                                        multiple=attr.multiple, **fields)
                db.add_all([
                    saved(material, position=1, option_id=birch.id),
                    saved(material, position=0, option_id=oak.id),
                    saved(amount, value_number=Decimal("2.50")),
                    saved(flag, value_boolean=False),
                    CatalogOfferAttributeValue(user_id=ids["owner"], offer_id=offer.id, attribute_id=amount.id,
                                               value_type="number", value_number=Decimal("99")),
                    CatalogOfferAttributeValue(user_id=ids["owner"], offer_id=offer.id, attribute_id=material.id,
                                               value_type="enum", multiple=True, option_id=birch.id),
                    CatalogOfferAttributeValue(user_id=ids["owner"], offer_id=offer.id, attribute_id=flag.id,
                                               value_type="boolean", value_boolean=False),
                ])
                material_id, oak_id, birch_id = str(material.id), str(oak.id), str(birch.id)
                offer_fixture_id = offer.id
                other_fixture_id = empty_offer.id
                definitions_fixture_ids = [material.id, amount.id, flag.id]
            assert (await client.get(attrs_url, headers=headers("none"))).status_code == 403
            assert (await client.get(attrs_url, headers=headers("reader"))).status_code == 403
            foreign_attrs = await client.get(attrs_url, headers=headers("other"))
            missing_attrs = await client.get(f"{endpoint}/{uuid4()}/attributes", headers=headers("other"))
            assert foreign_attrs.status_code == missing_attrs.status_code == 404
            assert foreign_attrs.json()["error"] == missing_attrs.json()["error"]
            assert (await client.get(attrs_url, headers=headers("owner"), params={"limit": 101})).status_code == 422
            attrs = await client.get(attrs_url, headers=headers("owner"), params={"limit": 2})
            assert attrs.status_code == 200 and attrs.headers["cache-control"] == "private, no-store"
            assert attrs.json() == {
                "items": [
                    {"attribute_id": material_id, "slug": "material-list", "type": "enum", "unit": None,
                     "multiple": True, "position": position, "value": {"id": opt, "label": label}}
                    for position, opt, label in [(0, oak_id, "Дуб"), (1, birch_id, "Берёза")]
                ],
                "limit": 2, "offset": 0, "has_more": True,
            }
            attrs_next = (await client.get(attrs_url, headers=headers("owner"), params={"offset": 2})).json()
            assert [(item["slug"], item["value"], item["unit"]) for item in attrs_next["items"]] == [
                ("weight", "2.50", "кг"), ("delicate", False, None),
            ]
            assert attrs_next["has_more"] is False
            for path, params in [(attrs_url, {"offset": 4}), (f"{endpoint}/{sibling_id}/attributes", {})]:
                empty = await client.get(path, headers=headers("owner"), params=params)
                assert empty.status_code == 200 and empty.json()["items"] == []
            def offer_attrs_path(product, offer):
                return f"{endpoint}/{product}/offers/{offer}/attributes"

            offer_attrs_url = offer_attrs_path(variable_id, offer_fixture_id)
            own_offer_attrs = await client.get(offer_attrs_url, headers=headers("owner"), params={"limit": 1})
            assert own_offer_attrs.status_code == 200 and own_offer_attrs.headers["cache-control"] == "private, no-store"
            assert own_offer_attrs.json() == {
                "items": [{"attribute_id": material_id, "slug": "material-list", "type": "enum",
                           "unit": None, "multiple": True, "position": 0,
                           "value": {"id": birch_id, "label": "Берёза"}}],
                "limit": 1, "offset": 0, "has_more": True,
            }
            next_offer_attrs = await client.get(offer_attrs_url, headers=headers("owner"), params={"offset": 1})
            assert next_offer_attrs.status_code == 200
            assert [(item["slug"], item["value"], item["unit"])
                    for item in next_offer_attrs.json()["items"]] == [
                ("weight", "99", "кг"), ("delicate", False, None),
            ]
            assert next_offer_attrs.json()["has_more"] is False
            for path, params in [(offer_attrs_url, {"offset": 3}), (offer_attrs_path(variable_id, other_fixture_id), {})]:
                empty = await client.get(path, headers=headers("owner"), params=params)
                assert empty.status_code == 200 and empty.json()["items"] == [] and not empty.json()["has_more"]
            assert (await client.get(offer_attrs_url)).status_code == 401
            for role in ("none", "reader"):
                assert (await client.get(offer_attrs_url, headers=headers(role))).status_code == 403
            assert (await client.get(offer_attrs_url, headers=headers("owner"), params={"limit": 101})).status_code == 422
            missing_offer = await client.get(offer_attrs_path(variable_id, uuid4()), headers=headers("owner"))
            assert missing_offer.status_code == 404 and missing_offer.json()["error"]["code"] == "OFFER_NOT_FOUND"
            for role, path in [("other", offer_attrs_url), ("owner", offer_attrs_path(sibling_id, offer_fixture_id))]:
                response = await client.get(path, headers=headers(role))
                assert response.status_code == 404 and response.json()["error"] == missing_offer.json()["error"]
            async with sessions() as db, db.begin():
                stored_offer = await db.get(CatalogOffer, offer_fixture_id)
                assert stored_offer.version == 1
                stored_offer.deleted_at = datetime.now(timezone.utc)
            deleted_offer_attrs = await client.get(offer_attrs_url, headers=headers("owner"))
            assert deleted_offer_attrs.status_code == 404 and deleted_offer_attrs.json()["error"] == missing_offer.json()["error"]
            unchanged = await client.get(f"{endpoint}/{variable_id}", headers=headers("owner"))
            assert unchanged.json()["version"] == 1
            async with sessions() as db, db.begin():
                await db.execute(delete(CatalogOfferAttributeValue).where(
                    CatalogOfferAttributeValue.offer_id == offer_fixture_id,
                ))
                await db.execute(delete(CatalogOffer).where(CatalogOffer.id.in_([offer_fixture_id, other_fixture_id])))
            async with sessions() as db, db.begin():
                color = CatalogAttributeDefinition(user_id=ids["owner"], slug="color", type="color",
                                                   allow_custom=True, is_variant_axis=True, sort_order=0)
                size = CatalogAttributeDefinition(user_id=ids["owner"], slug="size", type="enum",
                                                  is_variant_axis=True, sort_order=10)
                unused = CatalogAttributeDefinition(user_id=ids["owner"], slug="material", type="enum",
                                                    is_variant_axis=True)
                db.add_all([color, size, unused])
                await db.flush()
                db.add_all([
                    CatalogProductVariantAxis(user_id=ids["owner"], product_id=variable_id,
                                              attribute_id=color.id, position=1),
                    CatalogProductVariantAxis(user_id=ids["owner"], product_id=variable_id,
                                              attribute_id=size.id, position=0),
                ])
                size_id, color_id = str(size.id), str(color.id)
            assert (await client.get(axis_url)).status_code == 401
            assert (await client.get(axis_url, headers=headers("none"))).status_code == 403
            assert (await client.get(axis_url, headers=headers("reader"))).status_code == 403
            foreign_axes = await client.get(axis_url, headers=headers("other"))
            missing_axes = await client.get(f"{endpoint}/{uuid4()}/variant-axes", headers=headers("other"))
            assert foreign_axes.status_code == missing_axes.status_code == 404
            assert foreign_axes.json()["error"] == missing_axes.json()["error"]
            assert (await client.get(f"{endpoint}/{created[0]['id']}/variant-axes", headers=headers("owner"))).status_code == 404
            assert (await client.get(axis_url, headers=headers("owner"), params={"limit": 101})).status_code == 422
            axis_first = await client.get(axis_url, headers=headers("owner"), params={"limit": 1})
            assert axis_first.status_code == 200 and axis_first.headers["cache-control"] == "private, no-store"
            assert axis_first.json() == {
                "items": [{"attribute_id": size_id, "position": 0, "slug": "size", "type": "enum",
                           "unit": None, "allow_custom": False}], "limit": 1, "offset": 0, "has_more": True,
            }
            axis_next = await client.get(axis_url, headers=headers("owner"), params={"limit": 2, "offset": 1})
            assert axis_next.json() == {
                "items": [{"attribute_id": color_id, "position": 1, "slug": "color", "type": "color",
                           "unit": None, "allow_custom": True}], "limit": 2, "offset": 1, "has_more": False,
            }
            assert (await client.get(axis_url, headers=headers("owner"), params={"offset": 2})).json() == {
                "items": [], "limit": 30, "offset": 2, "has_more": False,
            }
            async with sessions() as db, db.begin():
                selected = (await db.scalars(select(CatalogProductVariantAxis.attribute_id).where(
                    CatalogProductVariantAxis.user_id == ids["owner"],
                    CatalogProductVariantAxis.product_id == variable_id,
                ).order_by(CatalogProductVariantAxis.position))).all()
                assert [str(attribute_id) for attribute_id in selected] == [size_id, color_id]
                assert (await db.get(CatalogProduct, variable_id)).version == 1
                # Остальные сценарии используют эту группу как пример без выбранных осей.
                await db.execute(delete(CatalogProductVariantAxis).where(
                    CatalogProductVariantAxis.user_id == ids["owner"],
                    CatalogProductVariantAxis.product_id == variable_id,
                ))

            summaries = first["items"] + second["items"]
            assert {row["id"] for row in summaries} == {row["id"] for row in created}
            assert all(set(row) == {"id", "kind", "status", "version", "title"} for row in summaries)
            assert first == (await client.get(endpoint, headers=headers("owner"), params={"limit": 2})).json()
            filtered = await client.get(endpoint, headers=headers("owner"), params={"q": " товар ", "kind": "fixed_bundle"})
            assert [row["id"] for row in filtered.json()["items"]] == [created[2]["id"]]
            assert (await client.get(endpoint, headers=headers("owner"), params={"q": "%_"})).json()["items"] == []
            assert (await client.get(endpoint, headers=headers("other"))).json()["items"] == []
            for query in ({"limit": 101}, {"offset": -1}, {"offset": 10_001}, {"kind": "invalid"},
                          {"q": "x" * 129}, {"user_id": str(ids["owner"])}, {"status": "invalid"}, {"status": "deleted"}):
                assert (await client.get(endpoint, headers=headers("owner"), params=query)).status_code == 422

            assert (await client.get(endpoint, headers=headers("reader"))).status_code == 403
            monkeypatch.setattr(config, "CATALOG_READ_ENABLED", True)
            result = await client.get(endpoint, headers=headers("reader"), params={"kind": "simple", "q": "просмотра"})
            assert result.status_code == 200
            assert result.headers["cache-control"] == "private, no-store"
            await assert_catalog_capabilities("reader", can_list=True)
            assert [row["id"] for row in result.json()["items"]] == [str(reader_product_id)]
            assert (await create(role="reader")).status_code == 403
            assert (await client.get(f"{endpoint}/{reader_product_id}", headers=headers("reader"))).status_code == 403
            assert (await client.get(endpoint, headers=headers("owner"))).status_code == 200

            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", False)
            assert (await client.get(endpoint, headers=headers("reader"))).json() == result.json()
            assert (await client.get(endpoint, headers=headers("owner"))).status_code == 403
            await assert_catalog_capabilities("owner")
            await assert_catalog_capabilities("reader", can_list=True)
            assert (await client.get(endpoint)).status_code == 401
            assert (await client.get(endpoint, headers={"Authorization": f"Bearer {demo_token}"})).status_code in {401, 403}
            assert (await create(role="reader")).status_code == 404
            async with sessions() as db, db.begin():
                grant = await db.get(TariffLimit, (read_grant_id, "catalog_read"))
                grant.limit_value = 0
            await assert_catalog_capabilities("reader")
            assert (await client.get(endpoint, headers=headers("reader"))).status_code == 403
            monkeypatch.setattr(config, "CATALOG_READ_ENABLED", False)
            monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)

            pid = created[0]["id"]
            update_url = f"{endpoint}/{pid}"
            draft_card = await client.get(update_url, headers=headers("owner"))
            assert draft_card.status_code == 200 and draft_card.json() == created[0]
            assert draft_card.headers["cache-control"] == "private, no-store"
            assert (await client.get(update_url)).status_code == 401
            assert (await client.get(update_url, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await client.get(update_url, headers=headers(denied_role))).status_code == 403
            foreign = await client.get(update_url, headers=headers("other"))
            missing = await client.get(f"{endpoint}/{uuid4()}", headers=headers("other"))
            assert foreign.status_code == missing.status_code == 404
            assert foreign.json()["error"] == missing.json()["error"]
            async with sessions() as db, db.begin():
                hidden_product = await db.get(CatalogProduct, UUID(pid))
                hidden_product.deleted_at = now
            assert (await client.get(update_url, headers=headers("owner"))).status_code == 404
            assert pid not in {row["id"] for row in (await client.get(endpoint, headers=headers("owner"))).json()["items"]}
            async with sessions() as db, db.begin():
                hidden_product = await db.get(CatalogProduct, UUID(pid))
                hidden_product.deleted_at = None

            for victim in (pid, str(uuid4())):
                hidden = await client.patch(f"{endpoint}/{victim}", json={"expected_version": 1}, headers=headers("other"))
                assert hidden.status_code == 404
                assert hidden.json()["error"]["code"] == "PRODUCT_NOT_FOUND"
                assert hidden.json()["error"]["details"] == {}
            for payload in (
                {"expected_version": True}, {"expected_version": "1"}, {"expected_version": 0},
                {"expected_version": 1, "kind": "variable"}, {"expected_version": 1, "title": None},
            ):
                assert (await client.patch(update_url, json=payload, headers=headers("owner"))).status_code == 422

            offer_url = f"{update_url}/offers"
            offer_body = {"sku": "  QA-Test-01  "}
            assert (await client.post(offer_url, json=offer_body)).status_code == 401
            assert (await client.post(
                offer_url, json=offer_body, headers={"Authorization": f"Bearer {demo_token}"},
            )).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await client.post(offer_url, json=offer_body, headers=headers(denied_role))).status_code == 403
            foreign_offer = await client.post(offer_url, json=offer_body, headers=headers("other"))
            missing_offer = await client.post(
                f"{endpoint}/{uuid4()}/offers", json=offer_body, headers=headers("other"),
            )
            assert foreign_offer.status_code == missing_offer.status_code == 404
            assert foreign_offer.json()["error"] == missing_offer.json()["error"]
            for payload in (
                {}, {"sku": 123}, {"sku": " "}, {"sku": "x" * 129},
                *({"sku": "QA-Test-01", field: "foreign"} for field in
                  ("user_id", "product_id", "status", "version", "marketplace_account_id")),
            ):
                assert (await client.post(offer_url, json=payload, headers=headers("owner"))).status_code == 422
            offer_created = await client.post(offer_url, json=offer_body, headers=headers("owner"))
            assert offer_created.status_code == 201, offer_created.text
            offer_id = UUID(offer_created.json()["id"])
            assert offer_created.json() == {
                "id": str(offer_id), "product_id": pid, "sku": "QA-Test-01", "status": "draft", "version": 1,
            }
            sku_conflict = await client.post(
                f"{endpoint}/{created[1]['id']}/offers", json={"sku": " qa-test-01 "}, headers=headers("owner"),
            )
            assert sku_conflict.status_code == 409 and sku_conflict.json()["error"]["code"] == "SKU_CONFLICT"
            assert (await client.get(update_url, headers=headers("owner"))).json() == created[0]

            offer_edit = f"{offer_url}/{offer_id}"
            change = {"sku": "QA-Test-02", "expected_version": 1}
            for invalid in (
                {"sku": "NEW"}, {"sku": "NEW", "expected_version": True},
                {**change, "version": 1}, {**change, "user_id": str(ids["other"])},
            ):
                assert (await client.patch(offer_edit, json=invalid, headers=headers("owner"))).status_code == 422
            for inaccessible, role in (
                (offer_edit, "other"),
                (f"{endpoint}/{created[1]['id']}/offers/{offer_id}", "owner"),
                (f"{offer_url}/{uuid4()}", "owner"),
            ):
                assert (await client.patch(inaccessible, json=change, headers=headers(role))).status_code == 404
            rival = await asyncio.wait_for(asyncio.gather(
                client.patch(offer_edit, json=change, headers=headers("owner")),
                client.patch(offer_edit, json=change, headers=headers("owner")),
            ), timeout=10)
            assert sorted(reply.status_code for reply in rival) == [200, 409]
            changed = next(reply.json() for reply in rival if reply.status_code == 200)
            stale_offer = next(reply.json() for reply in rival if reply.status_code == 409)
            assert changed == {**offer_created.json(), "sku": "QA-Test-02", "version": 2}
            assert stale_offer["error"]["code"] == "VERSION_CONFLICT"
            assert stale_offer["error"]["details"] == {"current_version": 2}
            noop = await client.patch(offer_edit, json={"sku": " QA-Test-02 ", "expected_version": 2},
                                      headers=headers("owner"))
            assert noop.status_code == 200 and noop.json() == changed

            offer_history_url = f"{offer_edit}/revisions"

            async def offer_history(url=offer_history_url, role="owner", params=None):
                return await client.get(url, headers=headers(role), params=params)

            assert (await client.get(offer_history_url)).status_code == 401
            assert (await client.get(offer_history_url, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await offer_history(role=denied_role)).status_code == 403
            missing_offer_history = await offer_history(f"{offer_url}/{uuid4()}/revisions")
            assert missing_offer_history.status_code == 404
            assert missing_offer_history.json()["error"]["code"] == "OFFER_NOT_FOUND"
            for inaccessible, role in (
                (offer_history_url, "other"),
                (f"{endpoint}/{created[1]['id']}/offers/{offer_id}/revisions", "owner"),
                (f"{endpoint}/{uuid4()}/offers/{offer_id}/revisions", "owner"),
            ):
                hidden_history = await offer_history(inaccessible, role=role)
                assert hidden_history.status_code == 404
                assert hidden_history.json()["error"] == missing_offer_history.json()["error"]
            for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 10_001},
                           {"user_id": str(ids["other"])}, {"offer_id": str(uuid4())}):
                assert (await offer_history(params=params)).status_code == 422
            offer_first_reply = await offer_history(params={"limit": 1})
            assert offer_first_reply.status_code == 200
            assert offer_first_reply.headers["cache-control"] == "private, no-store"
            offer_first_history = offer_first_reply.json()
            offer_second_history = (await offer_history(params={"limit": 1, "offset": 1})).json()
            assert offer_first_history["has_more"] is True and offer_second_history["has_more"] is False
            assert (offer_first_history["limit"], offer_first_history["offset"], offer_second_history["offset"]) == (1, 0, 1)
            saved_offer_history = offer_first_history["items"] + offer_second_history["items"]
            assert [(item["version"], item["action"]) for item in saved_offer_history] == [(2, "edit"), (1, "create")]
            assert [item["snapshot"] for item in saved_offer_history] == [
                {"sku": "QA-Test-02", "sku_normalized": "qa-test-02", "status": "draft"},
                {"sku": "QA-Test-01", "sku_normalized": "qa-test-01", "status": "draft"},
            ]
            assert all(item["actor_id"] == str(ids["owner"]) and set(item) == {
                "version", "actor_id", "request_id", "action", "created_at", "snapshot",
            } for item in saved_offer_history)
            assert saved_offer_history[0]["request_id"] != saved_offer_history[1]["request_id"]
            assert (await offer_history(params={"offset": 10_000})).json() == {
                "items": [], "limit": 30, "offset": 10_000, "has_more": False,
            }
            assert (await offer_history()).json()["items"] == saved_offer_history
            async with sessions() as db, db.begin():
                hidden_offer = await db.get(CatalogOffer, offer_id)
                hidden_offer.deleted_at = now
            assert (await offer_history()).json()["error"] == missing_offer_history.json()["error"]
            async with sessions() as db, db.begin():
                hidden_offer = await db.get(CatalogOffer, offer_id)
                hidden_offer.deleted_at = None
                hidden_parent = await db.get(CatalogProduct, UUID(pid))
                hidden_parent.deleted_at = now
            assert (await offer_history()).json()["error"] == missing_offer_history.json()["error"]
            async with sessions() as db, db.begin():
                hidden_parent = await db.get(CatalogProduct, UUID(pid))
                hidden_parent.deleted_at = None

            async def offer_page(url=offer_url, role="owner", params=None):
                return await client.get(url, headers=headers(role), params=params)

            assert (await client.get(offer_url)).status_code == 401
            assert (await client.get(offer_url, headers={"Authorization": f"Bearer {demo_token}"})).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await offer_page(role=denied_role)).status_code == 403
            foreign_page = await offer_page(role="other")
            missing_page = await offer_page(f"{endpoint}/{uuid4()}/offers", role="other")
            assert foreign_page.status_code == missing_page.status_code == 404
            assert foreign_page.json()["error"] == missing_page.json()["error"]
            for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 10_001},
                           {"user_id": str(ids["other"])}, {"status": "active"}):
                assert (await offer_page(params=params)).status_code == 422
            other_product_url = f"{endpoint}/{created[1]['id']}/offers"
            assert (await offer_page(other_product_url)).json() == {
                "items": [], "limit": 30, "offset": 0, "has_more": False,
            }

            # Одинаковые локальные коды у разных владельцев не связывают товары.
            # Временные предложения без истории нужны только для проверки поиска.
            foreign_product_id = uuid4()
            search_fixtures = [
                (ids["owner"], UUID(pid), "QA-Test-03", "draft", None),
                (ids["owner"], UUID(created[1]["id"]), "QA-Test-04", "draft", None),
                (ids["other"], foreign_product_id, "QA-Test-02", "draft", None),
                (ids["other"], foreign_product_id, "FOREIGN-ONLY", "draft", None),
                (ids["owner"], UUID(pid), "000123%_", "draft", None),
                (ids["owner"], UUID(pid), "ARCHIVED-ONLY", "archived", None),
                (ids["owner"], UUID(pid), "DELETED-ONLY", "draft", now),
                (ids["owner"], UUID(pid), "ACTIVE-ONLY", "active", None),
                (ids["owner"], UUID(created[1]["id"]), "X" * 128, "draft", None),
            ]
            search_fixture_ids = [uuid4() for _ in search_fixtures]
            async with sessions() as db, db.begin():
                db.add(CatalogProduct(
                    id=foreign_product_id, user_id=ids["other"], kind="simple", title="Чужой товар",
                ))
                await db.flush()
                for fixture_id, (owner, parent, sku, state, deleted_at) in zip(search_fixture_ids, search_fixtures):
                    db.add(CatalogOffer(
                        id=fixture_id, user_id=owner, product_id=parent, sku=sku,
                        status=state, deleted_at=deleted_at,
                    ))

            async def search_products(q, role="owner", **params):
                reply = await client.get(endpoint, headers=headers(role), params={"q": q, **params})
                assert reply.status_code == 200, reply.text
                return reply.json()

            async def search_ids(q, role="owner", **params):
                return [item["id"] for item in (await search_products(q, role, **params))["items"]]

            assert await search_ids(" QA-test-02 ") == [pid]
            assert await search_ids("qa-test-02", "other") == [str(foreign_product_id)]
            assert await search_ids("FOREIGN-ONLY") == []
            assert await search_ids("FOREIGN-ONLY", "other") == [str(foreign_product_id)]
            assert await search_ids("QA-Test-01") == []  # Старый SKU из истории не участвует.
            assert await search_ids("000123%_") == [pid]
            assert await search_ids("%_") == [pid]
            assert await search_ids("123_") == []
            assert await search_ids("X" * 128) == [created[1]["id"]]
            for hidden_sku in ("ARCHIVED-ONLY", "DELETED-ONLY", "ACTIVE-ONLY"):
                assert await search_ids(hidden_sku) == []
            assert set(await search_ids("qa-test")) == {pid, created[1]["id"]}
            assert await search_ids("qa-test", kind="simple") == [pid]
            assert await search_ids("qa-test", kind="fixed_bundle") == []
            sku_page1 = await search_products("qa-test", limit=1)
            sku_page2 = await search_products("qa-test", limit=1, offset=1)
            assert sku_page1["has_more"] is True and sku_page2["has_more"] is False
            assert len(sku_page1["items"]) == len(sku_page2["items"]) == 1
            assert {item["id"] for item in sku_page1["items"] + sku_page2["items"]} == {pid, created[1]["id"]}
            assert sku_page1 == await search_products("qa-test", limit=1)
            assert set(await search_ids("новый товар")) == {item["id"] for item in created}
            assert await search_ids("новый товар", "other") == []
            assert await search_products("qa-test", status="draft") == await search_products("qa-test")
            assert await search_ids("qa-test", status="archived") == []
            assert await search_ids("qa-test", status="active") == []

            # Проверяем чтение существующих состояний, не добавляя команду активации.
            async with sessions() as db, db.begin():
                for product_id, state in (
                    (UUID(pid), "archived"), (UUID(created[1]["id"]), "active"),
                    (UUID(created[2]["id"]), "archived"), (foreign_product_id, "archived"),
                ):
                    product = await db.get(CatalogProduct, product_id)
                    product.status = state
            assert await search_ids("qa-test") == []
            assert await search_ids("qa-test", status="archived") == [pid]
            assert await search_ids("qa-test", status="active") == [created[1]["id"]]
            assert await search_ids("qa-test", "other", status="archived") == [str(foreign_product_id)]
            assert await search_ids("FOREIGN-ONLY", status="archived") == []
            assert await search_ids("ARCHIVED-ONLY", status="archived") == [pid]
            assert await search_ids("ACTIVE-ONLY", status="archived") == [pid]
            assert await search_ids("DELETED-ONLY", status="archived") == []
            assert await search_ids("qa-test", status="archived", kind="simple") == [pid]
            assert await search_ids("qa-test", status="archived", kind="variable") == []
            archived_page1 = await search_products("новый товар", status="archived", limit=1)
            archived_page2 = await search_products("новый товар", status="archived", limit=1, offset=1)
            assert archived_page1["has_more"] is True and archived_page2["has_more"] is False
            archived_items = archived_page1["items"] + archived_page2["items"]
            assert len(archived_items) == 2 and {item["id"] for item in archived_items} == {pid, created[2]["id"]}
            assert all(item["status"] == "archived" for item in archived_items)
            assert (await search_products("qa-test", status="active"))["items"][0]["status"] == "active"
            async with sessions() as db, db.begin():
                hidden_parent = await db.get(CatalogProduct, UUID(pid))
                hidden_parent.deleted_at = now
            assert await search_ids("qa-test", status="archived") == []
            async with sessions() as db, db.begin():
                for item in created[:3]:
                    product = await db.get(CatalogProduct, UUID(item["id"]))
                    product.status = "draft"
                    product.deleted_at = None
                await db.execute(delete(CatalogOffer).where(CatalogOffer.id.in_(search_fixture_ids)))
                await db.execute(delete(CatalogProduct).where(CatalogProduct.id == foreign_product_id))

            activation_url = f"{endpoint}/{pid}/activation-preview"

            async def activation_preview(product_id=pid, role="owner"):
                return await client.get(f"{endpoint}/{product_id}/activation-preview", headers=headers(role))

            assert (await client.get(activation_url)).status_code == 401
            assert (await client.get(activation_url, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await activation_preview(role=denied_role)).status_code == 403
            foreign_activation = await activation_preview(role="other")
            missing_activation = await activation_preview(uuid4(), role="other")
            assert foreign_activation.status_code == missing_activation.status_code == 404
            assert foreign_activation.json()["error"] == missing_activation.json()["error"]
            ready_activation = await activation_preview()
            assert ready_activation.status_code == 200 and ready_activation.headers["cache-control"] == "private, no-store"
            assert ready_activation.json() == {
                "product_id": pid, "product_version": 1, "kind": "simple",
                "offers_by_status": dict(draft=1, active=0, archived=0, deleted=0),
                "offers_snapshot": [{"id": str(offer_id), "version": 2}],
                "issues": [], "ready_for_local_activation": True, "marketplace_operation_performed": False,
            }
            assert ready_activation.json() == (await activation_preview()).json()
            for item, expected in zip(created[1:], (
                ["OFFER_COUNT_INVALID", "VARIANT_COMBINATIONS_UNVERIFIED"],
                ["OFFER_COUNT_INVALID", "BUNDLE_RECIPE_UNVERIFIED"],
                ["OFFER_COUNT_INVALID", "VARIANT_COMBINATIONS_UNVERIFIED", "BUNDLE_RECIPE_UNVERIFIED"],
            )):
                result = await activation_preview(item["id"])
                assert result.status_code == 200
                assert result.json()["ready_for_local_activation"] is False
                assert [issue["code"] for issue in result.json()["issues"]] == expected
                assert all(issue["message"] for issue in result.json()["issues"])

            # Только проверка чтения: временные данные не создают ревизии и затем удаляются.
            activation_fixtures = [uuid4() for _ in created[1:]]
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.title = "  "
                for item, fixture_id in zip(created[1:], activation_fixtures):
                    db.add(CatalogOffer(
                        id=fixture_id, user_id=ids["owner"], product_id=UUID(item["id"]), sku=f"ACT-{fixture_id}",
                    ))
            assert [issue["code"] for issue in (await activation_preview()).json()["issues"]] == ["TITLE_REQUIRED"]
            for item, expected in zip(created[1:], (
                ["VARIANT_COMBINATIONS_UNVERIFIED", "INVALID_VARIANT_AXES"], ["BUNDLE_RECIPE_UNVERIFIED"],
                ["VARIANT_COMBINATIONS_UNVERIFIED", "BUNDLE_RECIPE_UNVERIFIED", "INVALID_VARIANT_AXES"],
            )):
                result = (await activation_preview(item["id"])).json()
                assert result["offers_by_status"]["draft"] == 1
                assert result["ready_for_local_activation"] is False
                assert [issue["code"] for issue in result["issues"]] == expected
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.title = created[0]["title"]
                await db.execute(delete(CatalogOffer).where(CatalogOffer.id.in_(activation_fixtures)))
            assert (await activation_preview()).json() == ready_activation.json()

            preview_url = f"{endpoint}/{pid}/archive-preview"

            async def archive_preview(url=preview_url, role="owner"):
                return await client.get(url, headers=headers(role))

            assert (await client.get(preview_url)).status_code == 401
            assert (await client.get(preview_url, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await archive_preview(role=denied_role)).status_code == 403
            foreign_preview = await archive_preview(role="other")
            missing_preview = await archive_preview(f"{endpoint}/{uuid4()}/archive-preview", role="other")
            assert foreign_preview.status_code == missing_preview.status_code == 404
            assert foreign_preview.json()["error"] == missing_preview.json()["error"]
            empty_preview = await archive_preview(f"{endpoint}/{created[1]['id']}/archive-preview")
            assert empty_preview.status_code == 200
            assert empty_preview.json()["offers_by_status"] == dict(draft=0, active=0, archived=0, deleted=0)

            revisions_url = f"{endpoint}/{pid}/revisions"

            async def revision_page(url=revisions_url, role="owner", params=None):
                return await client.get(url, headers=headers(role), params=params)

            assert (await client.get(revisions_url)).status_code == 401
            assert (await client.get(revisions_url, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await revision_page(role=denied_role)).status_code == 403
            foreign_history = await revision_page(role="other")
            missing_history = await revision_page(f"{endpoint}/{uuid4()}/revisions", role="other")
            assert foreign_history.status_code == missing_history.status_code == 404
            assert foreign_history.json()["error"] == missing_history.json()["error"]
            for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 10_001},
                           {"user_id": str(ids["other"])}):
                assert (await revision_page(params=params)).status_code == 422
            initial_history = await revision_page()
            assert initial_history.status_code == 200 and initial_history.headers["cache-control"] == "private, no-store"
            initial_revision = initial_history.json()["items"][0]
            assert initial_history.json() == {
                "items": [initial_revision], "limit": 30, "offset": 0, "has_more": False,
            }
            assert initial_revision["version"] == 1 and initial_revision["action"] == "create"
            assert initial_revision["actor_id"] == str(ids["owner"])
            assert set(initial_revision) == {"version", "actor_id", "request_id", "action", "created_at", "snapshot"}
            assert initial_revision["snapshot"] == {
                key: created[0][key] for key in ("kind", "status", "title", "description", "brand", "manufacturer")
            }
            assert (await revision_page(params={"offset": 10_000})).json() == {
                "items": [], "limit": 30, "offset": 10_000, "has_more": False,
            }
            async with sessions() as db, db.begin():
                hidden_product = await db.get(CatalogProduct, UUID(pid))
                hidden_product.deleted_at = now
            assert (await revision_page()).status_code == 404
            async with sessions() as db, db.begin():
                hidden_product = await db.get(CatalogProduct, UUID(pid))
                hidden_product.deleted_at = None

            delete_preview_url = f"{endpoint}/{pid}/preview-delete"

            async def delete_preview(url=delete_preview_url, role="owner"):
                return await client.get(url, headers=headers(role))

            assert (await client.get(delete_preview_url)).status_code == 401
            assert (await client.get(delete_preview_url, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await delete_preview(role=denied_role)).status_code == 403
            foreign_delete = await delete_preview(role="other")
            missing_delete = await delete_preview(f"{endpoint}/{uuid4()}/preview-delete", role="other")
            assert foreign_delete.status_code == missing_delete.status_code == 404
            assert foreign_delete.json()["error"] == missing_delete.json()["error"]
            empty_delete = await delete_preview(f"{endpoint}/{created[1]['id']}/preview-delete")
            assert empty_delete.status_code == 200 and empty_delete.json() == {
                **empty_preview.json(),
                "soft_delete_allowed": True,
                "soft_delete_effect": "LOCAL_ONLY",
                "hard_delete_allowed": False,
                "blockers": ["DEPENDENCIES_UNVERIFIED"],
            }

            soft_delete_product_id = created[1]["id"]
            soft_delete_url = f"{endpoint}/{soft_delete_product_id}/soft-delete"

            def soft_delete(version, *, url=soft_delete_url, role="owner"):
                return client.post(url, json={"expected_version": version}, headers=headers(role))

            assert (await client.post(soft_delete_url, json={"expected_version": 1})).status_code == 401
            assert (await soft_delete(1, role="none")).status_code == 403
            assert (await soft_delete(1, role="expired")).status_code == 403
            assert (await soft_delete(1, role="future")).status_code == 403
            assert (await soft_delete(1, role="other")).status_code == 404
            assert (await soft_delete(1, url=f"{endpoint}/{uuid4()}/soft-delete", role="other")).status_code == 404
            for payload in (
                {"expected_version": True},
                {"expected_version": "1"},
                {"expected_version": 0},
                {"expected_version": 1, "user_id": str(ids["other"])},
            ):
                assert (await client.post(soft_delete_url, json=payload, headers=headers("owner"))).status_code == 422

            soft_deleted = await soft_delete(1)
            assert soft_deleted.status_code == 200, soft_deleted.text
            assert (await client.get(axis_url, headers=headers("owner"))).status_code == 404
            assert (await client.get(attrs_url, headers=headers("owner"))).status_code == 404
            async with sessions() as db, db.begin():
                await db.execute(delete(CatalogProductAttributeValue).where(
                    CatalogProductAttributeValue.product_id == variable_id,
                ))
                await db.execute(delete(CatalogAttributeOption).where(
                    CatalogAttributeOption.attribute_id.in_(definitions_fixture_ids),
                ))
                await db.execute(delete(CatalogAttributeDefinition).where(
                    CatalogAttributeDefinition.id.in_(definitions_fixture_ids),
                ))
            assert soft_deleted.json() == {
                "id": soft_delete_product_id,
                "status": "draft",
                "version": 2,
                "deleted_at": soft_deleted.json()["deleted_at"],
                "physical_delete_performed": False,
                "marketplace_operation_performed": False,
                "history_preserved": True,
            }
            assert (await client.get(f"{endpoint}/{soft_delete_product_id}", headers=headers("owner"))).status_code == 404
            visible_ids = {
                row["id"] for row in (await client.get(endpoint, headers=headers("owner"))).json()["items"]
            }
            assert soft_delete_product_id not in visible_ids
            stale_tombstone_restore = await client.post(
                f"{endpoint}/{soft_delete_product_id}/restore",
                json={"expected_version": 1}, headers=headers("owner"),
            )
            assert stale_tombstone_restore.status_code == 409
            assert stale_tombstone_restore.json()["error"]["code"] == "VERSION_CONFLICT"
            tombstone_restore = await client.post(
                f"{endpoint}/{soft_delete_product_id}/restore",
                json={"expected_version": 2}, headers=headers("owner"),
            )
            assert tombstone_restore.status_code == 200
            assert tombstone_restore.json()["version"] == 3 and tombstone_restore.json()["status"] == "draft"
            assert (await client.get(f"{endpoint}/{soft_delete_product_id}", headers=headers("owner"))).status_code == 200
            tombstone_history = await client.get(
                f"{endpoint}/{soft_delete_product_id}/revisions", headers=headers("owner"),
            )
            assert tombstone_history.status_code == 200
            tombstone_items = tombstone_history.json()["items"]
            assert [(item["version"], item["action"]) for item in tombstone_items] == [
                (3, "restore_soft_delete"), (2, "soft_delete"), (1, "create"),
            ]
            assert tombstone_items[1]["snapshot"]["deleted_at"] == soft_deleted.json()["deleted_at"]

            # Ровно одна общая отметка времени — проверяем устойчивую сортировку по id.
            fixtures = [
                (uuid4(), UUID(pid), "draft"),
                (uuid4(), UUID(pid), "draft"),
                (uuid4(), UUID(pid), "archived"),
                (uuid4(), UUID(pid), "active"),
                (uuid4(), UUID(pid), "active"),
                (uuid4(), UUID(created[1]["id"]), "draft"),
            ]
            async with sessions() as db, db.begin():
                for fixture_id, parent, offer_status in fixtures:
                    db.add(CatalogOffer(
                        id=fixture_id, user_id=ids["owner"], product_id=parent, sku=f"QA-{fixture_id}",
                        status=offer_status, created_at=now, deleted_at=now if fixture_id == fixtures[-2][0] else None,
                    ))
                first_offer = await db.get(CatalogOffer, offer_id)
                first_offer.created_at = now
            expected_ids = sorted([str(offer_id), str(fixtures[0][0]), str(fixtures[1][0])], reverse=True)
            page1 = (await offer_page(params={"limit": 2})).json()
            page2 = (await offer_page(params={"limit": 2, "offset": 2})).json()
            assert [item["id"] for item in page1["items"] + page2["items"]] == expected_ids
            assert (page1["offset"], page1["limit"], page1["has_more"], page2["offset"], page2["has_more"]) == (
                0, 2, True, 2, False,
            )
            assert next(item for item in page1["items"] + page2["items"] if item["id"] == str(offer_id)) == changed
            assert all(set(item) == {"id", "product_id", "sku", "status", "version"}
                       and item["status"] == "draft" and item["product_id"] == pid
                       for item in page1["items"] + page2["items"])
            assert page1 == (await offer_page(params={"limit": 2})).json()

            # Для активного и архивного родителя показываем все неудалённые ТП с фактическими статусами.
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.status = "active"
            active_parent_page = await offer_page(params={"limit": 10})
            assert active_parent_page.status_code == 200
            assert active_parent_page.headers["cache-control"] == "private, no-store"
            active_parent_items = active_parent_page.json()["items"]
            expected_all_ids = sorted(
                [str(offer_id), str(fixtures[0][0]), str(fixtures[1][0]),
                 str(fixtures[2][0]), str(fixtures[3][0])],
                reverse=True,
            )
            assert [item["id"] for item in active_parent_items] == expected_all_ids
            assert {item["status"] for item in active_parent_items} == {"draft", "active", "archived"}
            assert all(item["product_id"] == pid for item in active_parent_items)
            assert active_parent_page.json()["has_more"] is False
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.status = "archived"
            archived_parent_page = await offer_page(params={"limit": 10})
            assert archived_parent_page.json() == active_parent_page.json()
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.status = "draft"
            assert (await offer_page(params={"limit": 10})).json()["items"] == [
                item for item in active_parent_items if item["status"] == "draft"
            ]
            empty_offer_history = await offer_history(f"{offer_url}/{fixtures[0][0]}/revisions")
            assert empty_offer_history.status_code == 200 and empty_offer_history.json() == {
                "items": [], "limit": 30, "offset": 0, "has_more": False,
            }
            assert (await offer_page(params={"offset": 10_000})).json()["items"] == []
            assert [item["id"] for item in (await offer_page(other_product_url)).json()["items"]] == [
                str(fixtures[-1][0]),
            ]

            expected_preview = {
                "product_id": pid, "product_version": 1,
                "offers_by_status": dict(draft=3, active=1, archived=1, deleted=1),
                "product_revisions": 1, "offer_revisions": 2,
                "unchecked_dependencies": ["marketplace_bindings", "bundles", "collections", "costs", "facts"],
                "marketplace_sales_checked": False,
            }
            preview = await archive_preview()
            assert preview.status_code == 200, preview.text
            assert preview.headers["cache-control"] == "private, no-store"
            assert preview.json() == expected_preview == (await archive_preview()).json()

            invalid_activation = (await activation_preview()).json()
            assert invalid_activation["ready_for_local_activation"] is False
            assert invalid_activation["offers_by_status"] == expected_preview["offers_by_status"]
            assert [issue["code"] for issue in invalid_activation["issues"]] == [
                "OFFER_COUNT_INVALID", "ACTIVE_OFFER_PRESENT",
            ]

            preview_delete_result = await delete_preview()
            assert preview_delete_result.status_code == 200
            assert preview_delete_result.headers["cache-control"] == "private, no-store"
            assert preview_delete_result.json() == (await delete_preview()).json() == {
                **expected_preview,
                "soft_delete_allowed": True,
                "soft_delete_effect": "LOCAL_ONLY",
                "hard_delete_allowed": False,
                "blockers": ["LOCAL_OFFER_DEPENDENCIES", "DEPENDENCIES_UNVERIFIED"],
            }
            assert (await client.delete(update_url, headers=headers("owner"))).status_code == 405

            archive_url = f"{update_url}/archive"
            restore_url = f"{update_url}/restore"

            async def restore(version, *, url=restore_url, role="owner"):
                return await client.post(url, json={"expected_version": version}, headers=headers(role))

            async def archive(version, *, url=archive_url, role="owner"):
                return await client.post(url, json={"expected_version": version}, headers=headers(role))

            assert (await client.post(archive_url, json={"expected_version": 1})).status_code == 401
            assert (await client.post(
                archive_url, json={"expected_version": 1}, headers={"Authorization": f"Bearer {demo_token}"},
            )).status_code in {401, 403}
            for value in (True, "1", 0):
                assert (await archive(value)).status_code == 422
            assert (await client.post(archive_url, json={
                "expected_version": 1, "user_id": str(ids["other"]),
            }, headers=headers("owner"))).status_code == 422
            for role in ("none", "expired", "future"):
                assert (await archive(1, role=role)).status_code == 403
            forbidden = await archive(1, role="other")
            absent = await archive(1, url=f"{endpoint}/{uuid4()}/archive", role="other")
            assert forbidden.status_code == absent.status_code == 404
            assert forbidden.json()["error"] == absent.json()["error"]

            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.deleted_at = now
            assert (await archive(1)).status_code == 404
            unproven_tombstone_restore = await restore(1)
            assert unproven_tombstone_restore.status_code == 409
            assert unproven_tombstone_restore.json()["error"]["code"] == "PRODUCT_NOT_RESTORABLE"
            assert (await offer_page()).status_code == 404
            assert (await archive_preview()).status_code == 404
            assert (await delete_preview()).status_code == 404
            assert await search_ids("QA-Test-02") == []
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.deleted_at = None
                parent.status = "archived"
            unproven = await restore(1)
            assert unproven.status_code == 409 and unproven.json()["error"]["code"] == "PRODUCT_NOT_RESTORABLE"
            assert await search_ids("QA-Test-02") == []
            archived_offers = await offer_page()
            assert archived_offers.status_code == 200
            assert archived_offers.headers["cache-control"] == "private, no-store"
            assert archived_offers.json()["items"] == active_parent_items
            assert (await archive_preview()).status_code == 404
            assert (await delete_preview()).status_code == 404
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.status = "active"
            active_archive = await archive(1)
            assert active_archive.status_code == 409 and active_archive.json()["error"]["code"] == "PRODUCT_NOT_DRAFT"
            assert (await restore(1)).status_code == 409
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.status = "draft"
                for fixture_id, _, _ in fixtures:
                    await db.delete(await db.get(CatalogOffer, fixture_id))

            # Сбой записи снимка после изменения ORM не должен оставить архив без истории.
            async def fail_archive_revision(*args, **kwargs):
                raise RuntimeError("fixture revision failure")

            with monkeypatch.context() as m:
                m.setattr(drafts, "_append_revision", fail_archive_revision)
                async with sessions() as db, db.begin():
                    with pytest.raises(RuntimeError, match="fixture revision failure"):
                        await drafts.archive_catalog_draft(
                            db, owner_id=ids["owner"], product_id=UUID(pid), expected_version=1,
                            request_id=uuid4(),
                        )
            assert (await archive_preview()).json()["product_version"] == 1

            amended = await client.patch(update_url, json={"expected_version": 1, "brand": None}, headers=headers("owner"))
            assert amended.status_code == 200 and amended.json()["version"] == 2 and amended.json()["brand"] is None
            assert amended.json()["title"] == "Новый товар"
            duplicate = await client.patch(update_url, json={"expected_version": 2, "brand": None}, headers=headers("owner"))
            assert duplicate.status_code == 200 and duplicate.json() == amended.json()
            stale = await client.patch(update_url, json={"expected_version": 1, "title": "Старая вкладка"}, headers=headers("owner"))
            assert stale.status_code == 409
            assert stale.json()["error"]["code"] == "VERSION_CONFLICT"
            assert stale.json()["error"]["details"] == {"current_version": 2}
            assert [(item["version"], item["action"]) for item in (await revision_page()).json()["items"]] == [(2, "edit"), (1, "create")]

            async with sessions() as db, db.begin():
                grant = await db.get(TariffLimit, (tariff_id, "catalog_write"))
                grant.limit_value = 0
            denied = await client.patch(update_url, json={"expected_version": 2, "title": "Без права"}, headers=headers("owner"))
            assert denied.status_code == 403
            assert (await client.get(update_url, headers=headers("owner"))).status_code == 403
            assert (await client.post(offer_url, json={"sku": "NO-LONGER-GRANTED"}, headers=headers("owner"))).status_code == 403
            assert (await client.patch(offer_edit, json=change, headers=headers("owner"))).status_code == 403
            assert (await offer_page()).status_code == 403
            assert (await archive_preview()).status_code == 403
            assert (await activation_preview()).status_code == 403
            assert (await revision_page()).status_code == 403
            assert (await offer_history()).status_code == 403
            assert (await client.get(endpoint, headers=headers("owner"), params={"q": "QA-Test-02"})).status_code == 403
            for state in ("active", "archived"):
                assert (await client.get(endpoint, headers=headers("owner"), params={"status": state})).status_code == 403
            assert (await archive(2)).status_code == 403
            async with sessions() as db, db.begin():
                grant = await db.get(TariffLimit, (tariff_id, "catalog_write"))
                grant.limit_value = 1

            stale_archive = await archive(1)
            assert stale_archive.status_code == 409
            assert stale_archive.json()["error"]["details"] == {"current_version": 2}
            outcomes = await asyncio.wait_for(asyncio.gather(archive(2), archive(2)), timeout=10)
            assert sorted(res.status_code for res in outcomes) == [200, 409]
            accepted = next(res for res in outcomes if res.status_code == 200)
            assert accepted.json() == {
                "id": pid, "status": "archived", "version": 3, "marketplace_operation_performed": False,
            }
            conflict = next(res for res in outcomes if res.status_code == 409)
            assert conflict.json()["error"]["details"] == {"current_version": 3}
            repeated = await archive(3)
            assert repeated.status_code == 409 and repeated.json()["error"]["code"] == "PRODUCT_NOT_DRAFT"
            archived_history = await revision_page()
            assert archived_history.status_code == 200
            assert [(item["version"], item["action"]) for item in archived_history.json()["items"]] == [(3, "archive"), (2, "edit"), (1, "create")]
            assert archived_history.json()["items"][0]["snapshot"]["status"] == "archived"
            assert (await activation_preview()).status_code == 404
            assert (await offer_history()).json()["items"] == saved_offer_history
            archived_card = await client.get(update_url, headers=headers("owner"))
            assert archived_card.status_code == 200
            assert archived_card.json() == {**amended.json(), "status": "archived", "version": 3}
            assert archived_card.headers["cache-control"] == "private, no-store"
            assert (await client.get(update_url, headers=headers("other"))).status_code == 404
            assert (await client.patch(update_url, json={"expected_version": 3, "title": "Изменение архива"},
                                       headers=headers("owner"))).status_code == 409
            archived_offers = await offer_page()
            assert archived_offers.status_code == 200
            assert archived_offers.headers["cache-control"] == "private, no-store"
            assert archived_offers.json()["items"] == [changed]
            assert (await archive_preview()).status_code == 404
            assert (await delete_preview()).status_code == 404
            assert (await client.post(offer_url, json={"sku": "ARCHIVED-PARENT"}, headers=headers("owner"))).status_code == 404
            assert (await client.patch(offer_edit, json=change, headers=headers("owner"))).status_code == 404
            listing = await client.get(endpoint, headers=headers("owner"))
            assert listing.status_code == 200 and pid not in [row["id"] for row in listing.json()["items"]]
            archived_listing = await search_products("QA-Test-02", status="archived")
            assert archived_listing["items"] == [{
                "id": pid, "kind": "simple", "status": "archived", "version": 3, "title": "Новый товар",
            }]
            assert await search_ids("QA-Test-02", "other", status="archived") == []
            assert (await client.post(restore_url, json={"expected_version": 3})).status_code == 401
            assert (await client.post(
                restore_url, json={"expected_version": 3}, headers={"Authorization": f"Bearer {demo_token}"},
            )).status_code in {401, 403}
            assert (await restore("3")).status_code == 422
            assert (await client.post(restore_url, json={
                "expected_version": 3, "status": "active",
            }, headers=headers("owner"))).status_code == 422
            for role in ("none", "expired", "future"):
                assert (await restore(3, role=role)).status_code == 403
            forbidden = await restore(3, role="other")
            absent = await restore(3, url=f"{endpoint}/{uuid4()}/restore", role="other")
            assert forbidden.status_code == absent.status_code == 404
            assert forbidden.json()["error"] == absent.json()["error"]
            stale_restore = await restore(2)
            assert stale_restore.status_code == 409
            assert stale_restore.json()["error"]["details"] == {"current_version": 3}
            duplicate = await client.post(other_product_url, json={"sku": "qa-test-02"}, headers=headers("owner"))
            assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "SKU_CONFLICT"

            with monkeypatch.context() as m:
                m.setattr(drafts, "_append_revision", fail_archive_revision)
                async with sessions() as db, db.begin():
                    with pytest.raises(RuntimeError, match="fixture revision failure"):
                        await drafts.restore_catalog_draft(
                            db, owner_id=ids["owner"], product_id=UUID(pid), expected_version=3,
                            request_id=uuid4(),
                        )
            assert (await client.get(update_url, headers=headers("owner"))).json() == archived_card.json()

            outcomes = await asyncio.wait_for(asyncio.gather(restore(3), restore(3)), timeout=10)
            assert sorted(res.status_code for res in outcomes) == [200, 409]
            accepted = next(res for res in outcomes if res.status_code == 200)
            assert accepted.json() == {**amended.json(), "version": 4}
            assert (await client.get(update_url, headers=headers("owner"))).json() == accepted.json()
            conflict = next(res for res in outcomes if res.status_code == 409)
            assert conflict.json()["error"]["details"] == {"current_version": 4}
            repeat = await restore(4)
            assert repeat.status_code == 409 and repeat.json()["error"]["code"] == "PRODUCT_NOT_RESTORABLE"
            history_first = (await revision_page(params={"limit": 2})).json()
            history_second = (await revision_page(params={"limit": 2, "offset": 2})).json()
            assert history_first["has_more"] is True and history_second["has_more"] is False
            history = history_first["items"] + history_second["items"]
            assert [(item["version"], item["action"]) for item in history] == [(4, "restore"), (3, "archive"), (2, "edit"), (1, "create")]
            assert history[-1] == initial_revision
            assert history[0]["snapshot"]["status"] == "draft" and history[0]["snapshot"]["brand"] is None
            assert history_first == (await revision_page(params={"limit": 2})).json()
            assert (await offer_history()).json()["items"] == saved_offer_history
            listing = await client.get(endpoint, headers=headers("owner"))
            assert listing.status_code == 200 and pid in [row["id"] for row in listing.json()["items"]]
            assert await search_ids("QA-Test-02", status="archived") == []
            assert await search_ids("QA-Test-02", status="draft") == [pid]
            restored_activation = (await activation_preview()).json()
            assert restored_activation["ready_for_local_activation"] is True
            assert restored_activation["product_version"] == 4
            assert restored_activation["offers_snapshot"] == [{"id": str(offer_id), "version": 2}]
            assert (await offer_page()).json()["items"] == [changed]
            activation_snapshot = restored_activation["offers_snapshot"]

            activate_url = f"{update_url}/activate"

            async def activate(version, *, offers_snapshot=None, url=activate_url, role="owner"):
                snapshot = activation_snapshot if offers_snapshot is None else offers_snapshot
                return await client.post(
                    url, json={"expected_version": version, "offers_snapshot": snapshot}, headers=headers(role),
                )

            assert (await client.post(activate_url, json={
                "expected_version": 4, "offers_snapshot": activation_snapshot,
            })).status_code == 401
            assert (await client.post(activate_url, json={
                "expected_version": 4, "offers_snapshot": activation_snapshot,
            }, headers={
                "Authorization": f"Bearer {demo_token}",
            })).status_code in {401, 403}
            for denied_role in ("none", "expired", "future"):
                assert (await activate(4, role=denied_role)).status_code == 403
            foreign = await activate(4, role="other")
            missing = await activate(4, url=f"{endpoint}/{uuid4()}/activate", role="other")
            assert foreign.status_code == 404, foreign.text
            assert missing.status_code == 404, missing.text
            assert foreign.json()["error"] == missing.json()["error"]
            for payload in (
                {"expected_version": True, "offers_snapshot": activation_snapshot},
                {"expected_version": "4", "offers_snapshot": activation_snapshot},
                {"expected_version": 0, "offers_snapshot": activation_snapshot},
                {"expected_version": 4},
                {"expected_version": 4, "offers_snapshot": [{"id": "не-uuid", "version": 2}]},
                {"expected_version": 4, "offers_snapshot": [{"id": str(offer_id), "version": "2"}]},
                {"expected_version": 4, "offers_snapshot": [{"id": str(offer_id), "version": True}]},
                {"expected_version": 4, "offers_snapshot": [*activation_snapshot, *activation_snapshot]},
                {"expected_version": 4, "offers_snapshot": activation_snapshot, "status": "active"},
                {"expected_version": 4, "offers_snapshot": activation_snapshot, "user_id": str(ids["other"])},
            ):
                assert (await client.post(activate_url, json=payload, headers=headers("owner"))).status_code == 422
            stale = await activate(3)
            assert stale.status_code == 409 and stale.json()["error"]["details"] == {"current_version": 4}
            for item in created[1:]:
                current = await client.get(f"{endpoint}/{item['id']}", headers=headers("owner"))
                assert current.status_code == 200, current.text
                snapshot = (await activation_preview(item["id"])).json()["offers_snapshot"]
                denied = await activate(current.json()["version"], offers_snapshot=snapshot, url=f"{endpoint}/{item['id']}/activate")
                assert denied.status_code == 409 and denied.json()["error"]["code"] == "PRODUCT_NOT_READY"

            # Повторная проверка не доверяет ранее полученному предпросмотру.
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.title = ""
            denied = await activate(4)
            assert denied.status_code == 409 and denied.json()["error"]["code"] == "PRODUCT_NOT_READY"
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.title = amended.json()["title"]
                current_offer = await db.get(CatalogOffer, offer_id)
                current_offer.deleted_at = now
            denied = await activate(4)
            assert denied.status_code == 409 and denied.json()["error"]["code"] == "OFFERS_CHANGED"
            async with sessions() as db, db.begin():
                current_offer = await db.get(CatalogOffer, offer_id)
                current_offer.deleted_at = None

            original_save_offer = drafts._save_offer_revision

            async def fail_activation_revision(*args, **kwargs):
                await original_save_offer(*args, **kwargs)
                raise RuntimeError("fixture activation revision failure")

            with monkeypatch.context() as m:
                m.setattr(drafts, "_save_offer_revision", fail_activation_revision)
                async with sessions() as db, db.begin():
                    with pytest.raises(RuntimeError, match="fixture activation revision failure"):
                        await drafts.activate_catalog_draft(
                            db, owner_id=ids["owner"], product_id=UUID(pid),
                            expected_version=4, offers_snapshot=[(offer_id, 2)], request_id=uuid4(),
                        )
                    parent = await db.get(CatalogProduct, UUID(pid))
                    current_offer = await db.get(CatalogOffer, offer_id)
                    assert (parent.status, parent.version, current_offer.status, current_offer.version) == ("draft", 4, "draft", 2)
                    assert await db.get(CatalogProductRevision, (ids["owner"], UUID(pid), 5)) is None
                    assert await db.get(CatalogOfferRevision, (ids["owner"], offer_id, 3)) is None

            outcomes = await asyncio.wait_for(asyncio.gather(activate(4), activate(4)), timeout=10)
            assert sorted(reply.status_code for reply in outcomes) == [200, 409]
            accepted_activation = next(reply.json() for reply in outcomes if reply.status_code == 200)
            assert accepted_activation == {
                "id": pid, "status": "active", "version": 5, "offer_id": str(offer_id),
                "offer_version": 3, "marketplace_operation_performed": False,
            }

            active_product_history = await revision_page()
            assert active_product_history.status_code == 200
            assert active_product_history.headers["cache-control"] == "private, no-store"
            assert [(item["version"], item["action"]) for item in active_product_history.json()["items"]] == [
                (5, "activate"), (4, "restore"), (3, "archive"), (2, "edit"), (1, "create"),
            ]
            assert active_product_history.json()["items"][0]["snapshot"]["status"] == "active"

            active_offer_history = await offer_history()
            assert active_offer_history.status_code == 200
            assert active_offer_history.headers["cache-control"] == "private, no-store"
            assert [(item["version"], item["action"]) for item in active_offer_history.json()["items"]] == [
                (3, "activate"), (2, "edit"), (1, "create"),
            ]
            assert active_offer_history.json()["items"][0]["snapshot"]["status"] == "active"

            stale_activation = next(reply.json() for reply in outcomes if reply.status_code == 409)
            assert stale_activation["error"]["code"] == "VERSION_CONFLICT"
            assert stale_activation["error"]["details"] == {"current_version": 5}
            repeated = await activate(5)
            assert repeated.status_code == 409 and repeated.json()["error"]["code"] == "PRODUCT_NOT_DRAFT"
            assert await search_ids("QA-Test-02", status="active") == [pid]
            assert await search_ids("QA-Test-02", status="draft") == []
            assert await search_ids("QA-Test-02", "other", status="active") == []
            active_card = await client.get(update_url, headers=headers("owner"))
            assert active_card.status_code == 200
            assert active_card.json() == {**amended.json(), "status": "active", "version": 5}
            assert active_card.headers["cache-control"] == "private, no-store"
            active_offers = await offer_page()
            assert active_offers.status_code == 200
            assert active_offers.headers["cache-control"] == "private, no-store"
            assert active_offers.json()["items"] == [{
                "id": str(offer_id), "product_id": pid, "sku": "QA-Test-02", "status": "active", "version": 3,
            }]
            foreign_card = await client.get(update_url, headers=headers("other"))
            missing_card = await client.get(f"{endpoint}/{uuid4()}", headers=headers("other"))
            assert foreign_card.status_code == missing_card.status_code == 404
            assert foreign_card.json()["error"] == missing_card.json()["error"]
            assert (await client.patch(update_url, json={"expected_version": 5, "title": "Изменение активного"},
                                       headers=headers("owner"))).status_code == 409
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.deleted_at = now
            assert (await client.get(update_url, headers=headers("owner"))).status_code == 404
            async with sessions() as db, db.begin():
                parent = await db.get(CatalogProduct, UUID(pid))
                parent.deleted_at = None
            assert (await client.get(update_url, headers=headers("owner"))).json() == active_card.json()
            assert (await activation_preview()).status_code == 404
            assert (await client.patch(offer_edit, json={"sku": "OTHER", "expected_version": 3},
                                       headers=headers("owner"))).status_code == 404

            async with sessions() as db, db.begin():
                tariff = await db.get(TariffPlan, tariff_id)
                tariff.is_active = False
            assert (await activate(5)).status_code == 403
            assert (await client.get(update_url, headers=headers("owner"))).status_code == 403
            assert (await create()).status_code == 403
            assert (await client.post(endpoint, json={"kind": "simple"}, headers=headers("owner", 2))).status_code == 401

        async with sessions() as db:
            rows = (await db.scalars(select(CatalogProduct).where(CatalogProduct.user_id.in_(ids.values())))).all()
            reader_rows = [row for row in rows if row.user_id == ids["reader"]]
            assert [(row.id, row.status, row.version) for row in reader_rows] == [(reader_product_id, "draft", 1)]
            rows = [row for row in rows if row.user_id != ids["reader"]]
            assert len(rows) == 4 and sum(row.status == "draft" for row in rows) == 3
            selected = next(row for row in rows if str(row.id) == pid)
            assert selected.status == "active" and selected.version == 5 and selected.title == "Новый товар" and selected.brand is None
            assert selected.deleted_at is None
            archived_revision = await db.get(CatalogProductRevision, (ids["owner"], UUID(pid), 3))
            assert archived_revision.action == "archive" and archived_revision.actor_id == ids["owner"]
            assert archived_revision.snapshot["status"] == "archived"
            restored_revision = await db.get(CatalogProductRevision, (ids["owner"], UUID(pid), 4))
            assert restored_revision.action == "restore" and restored_revision.actor_id == ids["owner"]
            assert restored_revision.snapshot == {**archived_revision.snapshot, "status": "draft"}
            revisions = (await db.scalars(select(CatalogProductRevision).where(
                CatalogProductRevision.user_id.in_(ids.values())
            ))).all()
            assert len(revisions) == 10
            assert sum(rev.action == "archive" for rev in revisions) == 1
            assert sum(rev.action == "soft_delete" for rev in revisions) == 1
            assert sum(rev.action == "restore_soft_delete" for rev in revisions) == 1
            tombstone_revisions = sorted(
                (rev for rev in revisions if rev.product_id == UUID(soft_delete_product_id)),
                key=lambda rev: rev.version,
            )
            assert [(rev.version, rev.action) for rev in tombstone_revisions] == [
                (1, "create"), (2, "soft_delete"), (3, "restore_soft_delete"),
            ]
            assert sum(rev.action == "restore" for rev in revisions) == 1
            assert all(rev.user_id == ids["owner"] and rev.actor_id == rev.user_id for rev in revisions)
            assert len({rev.request_id for rev in revisions}) == 10
            active_revision = await db.get(CatalogProductRevision, (ids["owner"], UUID(pid), 5))
            assert active_revision.action == "activate" and active_revision.snapshot == {**restored_revision.snapshot, "status": "active"}
            offers = (await db.scalars(select(CatalogOffer).where(CatalogOffer.user_id.in_(ids.values())))).all()
            assert [(offer.id, offer.user_id, offer.product_id, offer.sku_normalized, offer.status, offer.version)
                    for offer in offers] == [(offer_id, ids["owner"], UUID(pid), "qa-test-02", "active", 3)]
            revision = await db.get(CatalogOfferRevision, (ids["owner"], offer_id, 1))
            assert revision.actor_id == ids["owner"] and revision.snapshot == {
                "sku": "QA-Test-01", "sku_normalized": "qa-test-01", "status": "draft",
            }
            edit_revision = await db.get(CatalogOfferRevision, (ids["owner"], offer_id, 2))
            assert edit_revision.actor_id == ids["owner"] and edit_revision.action == "edit"
            assert edit_revision.snapshot == {"sku": "QA-Test-02", "sku_normalized": "qa-test-02", "status": "draft"}
            active_offer_revision = await db.get(CatalogOfferRevision, (ids["owner"], offer_id, 3))
            assert active_offer_revision.action == "activate"
            assert active_offer_revision.actor_id == ids["owner"]
            assert active_offer_revision.request_id == active_revision.request_id
            assert active_offer_revision.snapshot == {"sku": "QA-Test-02", "sku_normalized": "qa-test-02", "status": "active"}
            assert await db.get(CatalogOfferRevision, (ids["owner"], offer_id, 4)) is None
    finally:
        await engine.dispose()


async def test_offer_draft_sku_scope_history_and_atomicity():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other = _seller_fixture(), _seller_fixture()
                inactive = _seller_fixture(is_active=False)
                demo = _seller_fixture(account_kind="showcase_demo")
                session.add_all((owner, other, inactive, demo))
                await session.flush()
                products = [CatalogProduct(user_id=owner.id, kind=kind) for kind in
                            ("simple", "variable", "fixed_bundle", "variable_bundle")]
                active = CatalogProduct(user_id=owner.id, kind="simple", status="active")
                archived = CatalogProduct(user_id=owner.id, kind="simple", status="archived")
                other_product = CatalogProduct(user_id=other.id, kind="variable")
                session.add_all([*products, active, archived, other_product])
                await session.flush()
                request_id = uuid4()

                async def create(sku: str, **overrides):
                    args = dict(owner_id=owner.id, product_id=products[0].id, request_id=request_id, sku=sku)
                    return await drafts.create_catalog_offer_draft(session, **(args | overrides))

                async def rejects(code, sku, **overrides):
                    with pytest.raises(drafts.CatalogDraftError) as error:
                        await create(sku, **overrides)
                    assert error.value.code == code

                first = await create(" \t SKU-01 \r\n")
                assert (first.sku, first.sku_normalized, first.status, first.version) == ("SKU-01", "sku-01", "draft", 1)
                history = await session.get(CatalogOfferRevision, (owner.id, first.id, 1))
                assert (history.actor_id, history.request_id, history.action) == (owner.id, request_id, "create")
                assert history.snapshot == {"sku": "SKU-01", "sku_normalized": "sku-01", "status": "draft"}
                first_id = first.id
                first.status = "archived"
                await session.flush()
                await rejects("SKU_CONFLICT", "sku-01", product_id=products[1].id)
                same = await create("sku-01", owner_id=other.id, product_id=other_product.id)
                assert same.sku_normalized == "sku-01" and same.id != first_id
                for index, product in enumerate(products[1:], start=2):
                    offer = await create(f"SKU-{index:02}", product_id=product.id)
                    assert offer.product_id == product.id and offer.version == 1
                for target in (active.id, archived.id, other_product.id, uuid4()):
                    await rejects("PRODUCT_NOT_FOUND", "NEW", product_id=target)
                for denied in (inactive.id, demo.id):
                    await rejects("CATALOG_FORBIDDEN", "NEW", owner_id=denied)
                for sku in ("", " \t", "\u00a0", "a\0b", "a\nb", "\ud800", "X" * 129):
                    await rejects("INVALID_SKU", sku)

                with pytest.raises(IntegrityError, match="неизменяема"):
                    async with session.begin_nested():
                        await session.execute(update(CatalogOfferRevision).where(
                            CatalogOfferRevision.offer_id == first_id,
                        ).values(action="changed"))
                second_id = await session.scalar(select(CatalogOffer.id).where(
                    CatalogOffer.user_id == owner.id, CatalogOffer.sku_normalized == "sku-02",
                ))

                async def edit(offer_id, product_id, sku):
                    return await drafts.update_catalog_offer_draft(
                        session, owner_id=owner.id, product_id=product_id, offer_id=offer_id,
                        request_id=request_id, expected_version=1, sku=sku,
                    )

                with pytest.raises(drafts.CatalogDraftError) as error:
                    await edit(second_id, products[1].id, " sku-01 ")
                assert error.value.code == "SKU_CONFLICT"
                with pytest.raises(drafts.CatalogDraftError) as error:
                    await edit(first_id, products[0].id, "NEW")
                assert error.value.code == "OFFER_NOT_FOUND"
                second = await session.get(CatalogOffer, second_id)
                second.deleted_at = second.updated_at
                await session.flush()
                with pytest.raises(drafts.CatalogDraftError) as error:
                    await edit(second_id, products[1].id, "NEW")
                assert error.value.code == "OFFER_NOT_FOUND"
                second.deleted_at = None
                await session.flush()

                # Если запись истории не удалась, пара предложение/версия должна исчезнуть целиком.
                await session.execute(text("""
                    CREATE FUNCTION test_reject_offer_history() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN RAISE EXCEPTION 'fixture-history-failure' USING ERRCODE = '23514'; END; $$;
                """))
                await session.execute(text("""
                    CREATE TRIGGER test_reject_offer_history BEFORE INSERT ON catalog_offer_revisions
                    FOR EACH ROW EXECUTE FUNCTION test_reject_offer_history()
                """))
                with pytest.raises(IntegrityError, match="fixture-history-failure"):
                    await create("SHOULD-ROLL-BACK")
                with pytest.raises(IntegrityError, match="fixture-history-failure"):
                    await edit(second_id, products[1].id, "SHOULD-ROLL-BACK-EDIT")
                saved = await session.get(CatalogOffer, second_id)
                assert (saved.sku, saved.sku_normalized, saved.version) == ("SKU-02", "sku-02", 1)
                assert await session.scalar(select(CatalogOffer.id).where(
                    CatalogOffer.sku_normalized == "should-roll-back",
                )) is None
                assert await session.scalar(select(func.count()).select_from(CatalogOfferRevision).where(
                    CatalogOfferRevision.user_id.in_((owner.id, other.id)),
                )) == 5
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_offer_draft_concurrent_duplicate_on_different_products():
    engine = _draft_test_engine()
    owner = _seller_fixture()
    owner_id = owner.id
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
            session.add(owner)
            await session.flush()
            products = [CatalogProduct(user_id=owner_id, kind="variable") for _ in range(2)]
            session.add_all(products)
            await session.flush()
            ids = [p.id for p in products]

        async def create(product_id, sku):
            try:
                async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
                    await drafts.create_catalog_offer_draft(
                        session, owner_id=owner_id, product_id=product_id, request_id=uuid4(), sku=sku,
                    )
                return "created"
            except drafts.CatalogDraftError as exc:
                return exc.code

        results = await asyncio.wait_for(
            asyncio.gather(create(ids[0], "RACE"), create(ids[1], " race ")), timeout=10,
        )
        assert sorted(results) == ["SKU_CONFLICT", "created"]
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(func.count()).select_from(CatalogOffer).where(
                CatalogOffer.user_id == owner_id,
            )) == 1
            assert await session.scalar(select(func.count()).select_from(CatalogOfferRevision).where(
                CatalogOfferRevision.user_id == owner_id,
            )) == 1
    finally:
        await engine.dispose()



async def test_catalog_delete_preview_reports_prior_local_activation():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outside = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                from services.catalog_draft_service import preview_catalog_draft_delete

                owner = _seller_fixture()
                session.add(owner)
                await session.flush()
                current = CatalogProduct(user_id=owner.id, kind="simple", status="draft", version=2)
                session.add(current)
                await session.flush()
                session.add(CatalogProductRevision(
                    user_id=owner.id, product_id=current.id, version=1, actor_id=owner.id,
                    request_id=uuid4(), action="activate", snapshot={"status": "active"},
                ))
                await session.flush()
                preview = await preview_catalog_draft_delete(session, owner_id=owner.id, product_id=current.id)
                assert preview["product_version"] == 2
                assert preview["product_revisions"] == 1
                assert preview["soft_delete_allowed"] is True
                assert preview["soft_delete_effect"] == "LOCAL_ONLY"
                assert preview["hard_delete_allowed"] is False
                assert preview["blockers"] == ["PRIOR_LOCAL_ACTIVATION", "DEPENDENCIES_UNVERIFIED"]
            await outside.rollback()
    finally:
        await engine.dispose()



async def test_catalog_soft_delete_preserves_revisions_and_restores_tombstone(monkeypatch):
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outside = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()
                product = await drafts.create_catalog_draft(
                    session, owner_id=owner.id, request_id=uuid4(),
                    fields={"kind": "simple", "title": "Товар для скрытия"},
                )
                offer = await drafts.create_catalog_offer_draft(
                    session, owner_id=owner.id, product_id=product.id, request_id=uuid4(),
                    sku="TOMBSTONE-01",
                )
                owner_id = owner.id
                product_id = product.id
                offer_id = offer.id

                preview = await drafts.preview_catalog_draft_delete(
                    session, owner_id=owner_id, product_id=product_id,
                )
                assert preview["soft_delete_allowed"] is True
                assert preview["soft_delete_effect"] == "LOCAL_ONLY"
                assert preview["hard_delete_allowed"] is False
                assert preview["blockers"] == ["LOCAL_OFFER_DEPENDENCIES", "DEPENDENCIES_UNVERIFIED"]

                async def fail_revision(*args, **kwargs):
                    raise RuntimeError("Сбой записи ревизии")

                with monkeypatch.context() as patch:
                    patch.setattr(drafts, "_append_revision", fail_revision)
                    with pytest.raises(RuntimeError, match="Сбой записи ревизии"):
                        await drafts.soft_delete_catalog_draft(
                            session, owner_id=owner_id, product_id=product_id,
                            request_id=uuid4(), expected_version=1,
                        )
                unchanged = await session.scalar(
                    select(CatalogProduct).where(CatalogProduct.id == product_id)
                    .execution_options(populate_existing=True)
                )
                assert unchanged.deleted_at is None and unchanged.version == 1
                assert await session.scalar(
                    select(func.count()).select_from(CatalogProductRevision).where(
                        CatalogProductRevision.user_id == owner_id,
                        CatalogProductRevision.product_id == product_id,
                    )
                ) == 1

                hidden = await drafts.soft_delete_catalog_draft(
                    session, owner_id=owner_id, product_id=product_id,
                    request_id=uuid4(), expected_version=1,
                )
                assert hidden.version == 2 and hidden.deleted_at is not None
                saved_offer = await session.get(CatalogOffer, offer_id, populate_existing=True)
                assert (saved_offer.deleted_at, saved_offer.status, saved_offer.version) == (None, "draft", 1)

                product_history = (await session.scalars(
                    select(CatalogProductRevision).where(
                        CatalogProductRevision.user_id == owner_id,
                        CatalogProductRevision.product_id == product_id,
                    ).order_by(CatalogProductRevision.version)
                )).all()
                offer_history = (await session.scalars(
                    select(CatalogOfferRevision).where(
                        CatalogOfferRevision.user_id == owner_id,
                        CatalogOfferRevision.offer_id == offer_id,
                    ).order_by(CatalogOfferRevision.version)
                )).all()
                assert [(item.version, item.action) for item in product_history] == [
                    (1, "create"), (2, "soft_delete"),
                ]
                assert product_history[1].snapshot["deleted_at"] == hidden.deleted_at.isoformat()
                assert [(item.version, item.action) for item in offer_history] == [(1, "create")]

                with pytest.raises(drafts.CatalogDraftError) as hidden_read:
                    await drafts.read_catalog_product(session, owner_id=owner_id, product_id=product_id)
                assert hidden_read.value.code == "PRODUCT_NOT_FOUND"
                with pytest.raises(drafts.CatalogDraftError) as hidden_offers:
                    await drafts.list_catalog_offer_drafts(
                        session, owner_id=owner_id, product_id=product_id, limit=10, offset=0,
                    )
                assert hidden_offers.value.code == "PRODUCT_NOT_FOUND"
                with pytest.raises(drafts.CatalogDraftError) as stale_restore:
                    await drafts.restore_catalog_draft(
                        session, owner_id=owner_id, product_id=product_id,
                        request_id=uuid4(), expected_version=1,
                    )
                assert (stale_restore.value.code, stale_restore.value.current_version) == ("VERSION_CONFLICT", 2)

                restored = await drafts.restore_catalog_draft(
                    session, owner_id=owner_id, product_id=product_id,
                    request_id=uuid4(), expected_version=2,
                )
                assert restored.deleted_at is None and restored.version == 3
                product_history = (await session.scalars(
                    select(CatalogProductRevision).where(
                        CatalogProductRevision.user_id == owner_id,
                        CatalogProductRevision.product_id == product_id,
                    ).order_by(CatalogProductRevision.version)
                )).all()
                assert [(item.version, item.action) for item in product_history] == [
                    (1, "create"), (2, "soft_delete"), (3, "restore_soft_delete"),
                ]
                assert "deleted_at" not in product_history[2].snapshot
                offers, has_more = await drafts.list_catalog_offer_drafts(
                    session, owner_id=owner_id, product_id=product_id, limit=10, offset=0,
                )
                assert [item.id for item in offers] == [offer_id] and not has_more
                assert (await session.scalars(
                    select(CatalogOfferRevision).where(
                        CatalogOfferRevision.user_id == owner_id,
                        CatalogOfferRevision.offer_id == offer_id,
                    )
                )).all() == offer_history
            await outside.rollback()
    finally:
        await engine.dispose()


async def test_concurrent_catalog_soft_delete_uses_one_expected_version():
    engine = _draft_test_engine()
    owner = _seller_fixture()
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
            session.add(owner)
            product = await drafts.create_catalog_draft(
                session, owner_id=owner.id, request_id=uuid4(), fields={"kind": "simple"},
            )
            product_id = product.id

        async def hide():
            async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
                try:
                    result = await drafts.soft_delete_catalog_draft(
                        session, owner_id=owner.id, product_id=product_id,
                        request_id=uuid4(), expected_version=1,
                    )
                    return "deleted", result.version
                except drafts.CatalogDraftError as exc:
                    return exc.code, exc.current_version

        results = await asyncio.wait_for(asyncio.gather(hide(), hide()), timeout=15)
        assert sorted(result[0] for result in results) == ["VERSION_CONFLICT", "deleted"]
        async with AsyncSession(engine) as session:
            saved = await session.get(CatalogProduct, product_id)
            history = (await session.scalars(
                select(CatalogProductRevision).where(
                    CatalogProductRevision.user_id == owner.id,
                    CatalogProductRevision.product_id == product_id,
                ).order_by(CatalogProductRevision.version)
            )).all()
            assert saved.deleted_at is not None and saved.version == 2
            assert [(item.version, item.action) for item in history] == [(1, "create"), (2, "soft_delete")]
    finally:
        await engine.dispose()


async def test_catalog_attribute_dictionary_scopes_values_to_sellers_and_definitions():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other = _seller_fixture(), _seller_fixture()
                showcase = _seller_fixture(account_kind="showcase_demo")
                session.add_all([owner, other, showcase])
                await session.flush()

                types = ("string", "enum", "number", "boolean", "color", "date")
                definitions = {
                    kind: CatalogAttributeDefinition(
                        user_id=owner.id, slug=kind, type=kind, multiple=kind == "string",
                    )
                    for kind in types
                }
                color, size = definitions["color"], definitions["enum"]
                color.is_variant_axis = True
                foreign = CatalogAttributeDefinition(user_id=other.id, slug="color", type="color")
                session.add_all([*definitions.values(), foreign])
                await session.flush()
                assert {item.type for item in definitions.values()} == set(types)
                assert (size.required, size.multiple, size.allow_custom, size.is_variant_axis, size.unit, size.sort_order) == (
                    False, False, False, False, None, 0,
                )

                def option(user_id, attribute_id, **overrides):
                    values = {"user_id": user_id, "attribute_id": attribute_id, "code": "standard", "label": "Образец"}
                    return CatalogAttributeOption(**(values | overrides))

                entries = [
                    option(owner.id, color.id, color_hex="#519cFF"),
                    option(owner.id, size.id),
                    option(other.id, foreign.id),
                ]
                session.add_all(entries)
                await session.flush()

                async def must_reject(record, constraint):
                    with pytest.raises(IntegrityError, match=constraint):
                        async with session.begin_nested():
                            session.add(record)
                            await session.flush()

                await must_reject(
                    CatalogAttributeDefinition(user_id=owner.id, slug=color.slug, type="enum"),
                    "uq_catalog_attribute_definitions_owner_slug",
                )
                await must_reject(
                    CatalogAttributeDefinition(user_id=owner.id, slug="bad-type", type="integer"),
                    "ck_catalog_attribute_definitions_type",
                )
                await must_reject(
                    CatalogAttributeDefinition(user_id=owner.id, slug="axis", type="enum", multiple=True, is_variant_axis=True),
                    "ck_catalog_attribute_definitions_axis_single",
                )
                await must_reject(
                    CatalogAttributeDefinition(user_id=showcase.id, slug="size", type="enum"),
                    "fk_catalog_attribute_definitions_seller",
                )
                await must_reject(
                    option(owner.id, color.id), "uq_catalog_attribute_options_owner_attr_code",
                )
                await must_reject(
                    option(other.id, color.id), "fk_catalog_attribute_options_owner_attribute",
                )
                await must_reject(
                    option(owner.id, foreign.id), "fk_catalog_attribute_options_owner_attribute",
                )
                await must_reject(
                    option(owner.id, color.id, code="bad", color_hex="#0G1234"),
                    "ck_catalog_attribute_options_color_hex",
                )
                option_ids = await session.scalars(select(CatalogAttributeOption.id).where(
                    CatalogAttributeOption.user_id.in_((owner.id, other.id, showcase.id)),
                ))
                assert set(option_ids) == {item.id for item in entries}
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_catalog_attribute_creation_rolls_back_definition_if_option_insert_fails():
    from schemas.catalog import CatalogAttributeDefinitionCreate, CatalogAttributeOptionFields

    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()

                # Имитируем отказ БД после вставки определения, минуя проверку тела HTTP.
                invalid = CatalogAttributeDefinitionCreate.model_construct(
                    slug="fixture-rollback", type="color",
                    options=[
                        CatalogAttributeOptionFields(code="ok", label="Дуб"),
                        CatalogAttributeOptionFields.model_construct(code="bad", label="Ошибка", color_hex="#00GG00"),
                    ],
                )
                with pytest.raises(IntegrityError, match="ck_catalog_attribute_options_color_hex"):
                    await drafts.create_catalog_attribute_definition(session, owner_id=owner.id, payload=invalid)
                assert await session.scalar(select(func.count()).select_from(CatalogAttributeDefinition).where(
                    CatalogAttributeDefinition.user_id == owner.id,
                )) == 0
                assert await session.scalar(select(func.count()).select_from(CatalogAttributeOption).where(
                    CatalogAttributeOption.user_id == owner.id,
                )) == 0

                result = await drafts.create_catalog_attribute_definition(
                    session, owner_id=owner.id,
                    payload=CatalogAttributeDefinitionCreate(slug="fixture-rollback", type="color"),
                )
                assert result["slug"] == "fixture-rollback" and result["options"] == []
            await outer.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("target", ("product", "offer"))
async def test_catalog_values_enforce_type_position_and_owner(target):
    value_model = CatalogProductAttributeValue if target == "product" else CatalogOfferAttributeValue
    key_field = f"{target}_id"
    short = "pav" if target == "product" else "oav"
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other = _seller_fixture(), _seller_fixture()
                session.add_all([owner, other])
                await session.flush()
                card = CatalogProduct(user_id=owner.id, kind="simple")
                foreign_card = CatalogProduct(user_id=other.id, kind="simple")
                definitions = {kind: CatalogAttributeDefinition(
                    user_id=owner.id, slug=kind, type=kind, multiple=kind in ("string", "color"),
                ) for kind in ("string", "enum", "number", "boolean", "color", "date")}
                foreign_attr = CatalogAttributeDefinition(user_id=other.id, slug="size", type="enum")
                session.add_all([card, foreign_card, foreign_attr, *definitions.values()])
                await session.flush()
                entity, foreign_entity = card, foreign_card
                if target == "offer":
                    entity = CatalogOffer(user_id=owner.id, product_id=card.id, sku="QA-PIM-1")
                    foreign_entity = CatalogOffer(user_id=other.id, product_id=foreign_card.id, sku="QA-PIM-1")
                    session.add_all([entity, foreign_entity])
                    await session.flush()
                size = CatalogAttributeOption(
                    user_id=owner.id, attribute_id=definitions["enum"].id, code="s", label="S",
                )
                color = CatalogAttributeOption(
                    user_id=owner.id, attribute_id=definitions["color"].id, code="red", label="Красный",
                )
                session.add_all([size, color])
                await session.flush()
                def value(kind, **overrides):
                    d = definitions[kind]
                    return value_model(**({
                        "user_id": owner.id, key_field: entity.id, "attribute_id": d.id,
                        "value_type": kind, "multiple": d.multiple,
                    } | overrides))

                stored = [
                    value("string", value_text="Хлопок"),
                    value("string", position=1, value_text="Лён"),
                    value("enum", option_id=size.id),
                    value("number", value_number=Decimal("3.125")),
                    value("boolean", value_boolean=False),
                    value("color", value_text="#FF4400"),
                    value("color", position=1, option_id=color.id),
                    value("date", value_date=date(2026, 12, 18)),
                ]
                session.add_all(stored)
                await session.flush()

                async def must_reject(record, constraint):
                    with pytest.raises(IntegrityError, match=constraint):
                        async with session.begin_nested():
                            session.add(record)
                            await session.flush()

                for record, constraint in [
                    (value("string", position=2, value_text="Хлопок"), f"uq_catalog_{short}_value"),
                    (value("enum", position=1, option_id=size.id), f"ck_catalog_{short}_position"),
                    (value("date", position=2, multiple=True, value_date=date(2026, 1, 1)), f"fk_catalog_{short}_definition"),
                    (value("color", position=2, value_type="string", value_text="цвет"), f"fk_catalog_{short}_definition"),
                    (value("string", position=2, value_number=Decimal("1")), f"ck_catalog_{short}_typed_value"),
                    (value("color", position=2, value_number=Decimal("1")), f"ck_catalog_{short}_typed_value"),
                    (value("color", position=2, value_text="#GG4400"), f"ck_catalog_{short}_typed_value"),
                    (value("color", position=2, option_id=size.id), f"fk_catalog_{short}_option"),
                    (value("color", position=2, option_id=color.id, value_text="#FF0000"), f"ck_catalog_{short}_typed_value"),
                    (value("string", position=2, value_text="чужой", **{key_field: foreign_entity.id}), f"fk_catalog_{short}_owner_{target}"),
                    (value("enum", attribute_id=foreign_attr.id, option_id=size.id), f"fk_catalog_{short}_definition"),
                ]:
                    await must_reject(record, constraint)

                n = await session.scalar(select(func.count()).select_from(value_model).where(
                    getattr(value_model, key_field) == entity.id,
                ))
                assert n == len(stored)
                assert stored[3].value_number == Decimal("3.125")
                assert stored[4].value_boolean is False
                if target == "offer":
                    peer = CatalogOffer(user_id=owner.id, product_id=card.id, sku="QA-PIM-2")
                    session.add(peer)
                    await session.flush()
                    session.add_all([
                        value("enum", option_id=size.id, offer_id=peer.id),
                        CatalogProductAttributeValue(
                            user_id=owner.id, product_id=card.id, attribute_id=definitions["enum"].id,
                            value_type="enum", multiple=False, option_id=size.id,
                        ),
                    ])
                    await session.flush()
                    assert (entity.sku, entity.product_id, entity.version) == ("QA-PIM-1", card.id, 1)
                    assert (peer.sku, peer.product_id) == ("QA-PIM-2", card.id)

            await outer.rollback()
    finally:
        await engine.dispose()


async def test_product_variant_axes_are_explicit_ordered_and_seller_scoped():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other = _seller_fixture(), _seller_fixture()
                session.add_all([owner, other])
                await session.flush()
                card = CatalogProduct(user_id=owner.id, kind="variable")
                another = CatalogProduct(user_id=owner.id, kind="variable")
                foreign_card = CatalogProduct(user_id=other.id, kind="variable")
                color = CatalogAttributeDefinition(user_id=owner.id, slug="color", type="color", is_variant_axis=True)
                size = CatalogAttributeDefinition(user_id=owner.id, slug="size", type="enum", is_variant_axis=True)
                unused = CatalogAttributeDefinition(user_id=owner.id, slug="material", type="enum", is_variant_axis=True)
                multi = CatalogAttributeDefinition(user_id=owner.id, slug="tags", type="string", multiple=True)
                foreign = CatalogAttributeDefinition(user_id=other.id, slug="color", type="color", is_variant_axis=True)
                session.add_all([card, another, foreign_card, color, size, unused, multi, foreign])
                await session.flush()
                offer = CatalogOffer(user_id=owner.id, product_id=card.id, sku="QA-AXIS-001")
                session.add(offer)
                await session.flush()

                def axis(attribute, position, product=card, **kwargs):
                    return CatalogProductVariantAxis(
                        user_id=owner.id, product_id=product.id, attribute_id=attribute.id, position=position, **kwargs,
                    )

                session.add_all([axis(color, 1), axis(size, 0), axis(color, 0, another)])
                await session.flush()
                assert list(await session.scalars(
                    select(CatalogProductVariantAxis.attribute_id).where(
                        CatalogProductVariantAxis.user_id == owner.id,
                        CatalogProductVariantAxis.product_id == card.id,
                    ).order_by(CatalogProductVariantAxis.position),
                )) == [size.id, color.id]

                for invalid, constraint in (
                    (axis(size, 2), "catalog_product_variant_axes_pkey"),
                    (axis(unused, 1), "uq_catalog_pva_position"),
                    (axis(unused, -1), "ck_catalog_pva_position"),
                    (axis(multi, 2), "fk_catalog_pva_axis_definition"),
                    (axis(multi, 2, axis_enabled=False), "ck_catalog_pva_enabled"),
                    (axis(foreign, 2), "fk_catalog_pva_axis_definition"),
                    (axis(color, 0, foreign_card), "fk_catalog_pva_owner_product"),
                ):
                    with pytest.raises(IntegrityError, match=constraint):
                        async with session.begin_nested():
                            session.add(invalid)
                            await session.flush()

                with pytest.raises(IntegrityError, match="fk_catalog_pva_axis_definition"):
                    async with session.begin_nested():
                        await session.execute(
                            update(CatalogAttributeDefinition).where(CatalogAttributeDefinition.id == color.id)
                            .values(is_variant_axis=False)
                        )

                assert (offer.sku, offer.product_id, offer.version) == ("QA-AXIS-001", card.id, 1)
                assert card.version == 1
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_catalog_offer_variant_signature_is_stable_and_never_invents_combinations():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()
                product = CatalogProduct(user_id=owner.id, kind="variable")
                attrs = [CatalogAttributeDefinition(
                    user_id=owner.id, slug=slug, type="enum", is_variant_axis=True,
                ) for slug in ("color-choice", "size-choice")]
                session.add_all([product, *attrs])
                await session.flush()
                color, size = attrs
                colors = [CatalogAttributeOption(
                    user_id=owner.id, attribute_id=color.id, code=label, label=label,
                ) for label in ("red", "blue")]
                sizes = [CatalogAttributeOption(
                    user_id=owner.id, attribute_id=size.id, code=label, label=label,
                ) for label in ("S", "M", "L")]
                axes = [CatalogProductVariantAxis(
                    user_id=owner.id, product_id=product.id, attribute_id=attr.id, position=i,
                ) for i, attr in enumerate(attrs)]
                session.add_all([*colors, *sizes, *axes])
                pairs = [(i, j) for i in range(2) for j in range(3) if (i, j) != (1, 2)]
                offers = [CatalogOffer(user_id=owner.id, product_id=product.id, sku=f"SIG-{i}-{j}") for i, j in pairs]
                session.add_all(offers)
                await session.flush()
                for offer, (i, j) in zip(offers, pairs, strict=True):
                    session.add_all([CatalogOfferAttributeValue(
                        user_id=owner.id, offer_id=offer.id, attribute_id=attr.id,
                        value_type="enum", option_id=option.id,
                    ) for attr, option in ((color, colors[i]), (size, sizes[j]))])
                await session.flush()

                actual_axes = list(await session.scalars(select(CatalogProductVariantAxis).where(
                    CatalogProductVariantAxis.product_id == product.id,
                )))
                signatures = set()
                sign = drafts.catalog_offer_variant_signature
                for offer in offers:
                    rows = list(await session.scalars(select(CatalogOfferAttributeValue).where(
                        CatalogOfferAttributeValue.offer_id == offer.id,
                    )))
                    signature = sign(offer, actual_axes, rows)
                    assert len(signature) == 64
                    assert sign(offer, reversed(actual_axes), reversed(rows)) == signature
                    signatures.add(signature)
                assert len(signatures) == 5
                assert (await session.scalar(select(func.count()).select_from(CatalogOffer).where(
                    CatalogOffer.product_id == product.id,
                ))) == 5

                offer = offers[0]
                axis = axes[0]
                def row(kind, **values):
                    params = dict(user_id=owner.id, offer_id=offer.id, attribute_id=axis.attribute_id,
                                  value_type=kind, position=0, multiple=False)
                    return CatalogOfferAttributeValue(**(params | values))

                def value_signature(kind, **values):
                    return sign(offer, [axis], [row(kind, **values)])

                assert value_signature("number", value_number=Decimal("12.000")) == value_signature(
                    "number", value_number=Decimal("12"),
                )
                assert value_signature("number", value_number=Decimal("-0.000")) == value_signature(
                    "number", value_number=Decimal("0"),
                )
                assert value_signature("color", value_text="#aAbB00") == value_signature(
                    "color", value_text="#AABB00",
                )
                assert value_signature("color", option_id=colors[0].id) != value_signature(
                    "color", value_text="#AABB00",
                )
                assert len({
                    value_signature("boolean", value_boolean=False),
                    value_signature("string", value_text="false"),
                    value_signature("number", value_number=Decimal("0")),
                    value_signature("date", value_date=date(2026, 12, 18)),
                    value_signature("string", value_text="2026-12-18"),
                }) == 5
                assert value_signature("string", value_text="Текст") != value_signature(
                    "string", value_text="текст",
                )
                good = row("enum", option_id=colors[0].id)
                irrelevant = row("string", value_text="Описание", attribute_id=uuid4(), multiple=True)
                assert sign(offer, [axis], [good, irrelevant]) == sign(offer, [axis], [good])
                for picked_axes, picked_rows, code in (
                    ([], [good], "INVALID_VARIANT_AXES"),
                    ([axis, axis], [good], "INVALID_VARIANT_AXES"),
                    ([axis], [], "MISSING_AXIS_VALUE"),
                    ([axis], [good, good], "INVALID_AXIS_VALUE"),
                    ([axis], [row("enum", option_id=colors[0].id, multiple=True)], "INVALID_AXIS_VALUE"),
                    ([axis], [row("enum", option_id=colors[0].id, user_id=uuid4())], "INVALID_AXIS_VALUE"),
                    ([axis], [row("enum", option_id=colors[0].id, offer_id=uuid4())], "INVALID_AXIS_VALUE"),
                    ([axis], [row("enum", option_id=colors[0].id, value_text="extra")], "INVALID_AXIS_VALUE"),
                    ([axis], [row("number", value_number=Decimal("NaN"))], "INVALID_AXIS_VALUE"),
                ):
                    with pytest.raises(drafts.CatalogDraftError) as result:
                        sign(offer, picked_axes, picked_rows)
                    assert result.value.code == code
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_active_offer_variant_signature_is_unique_without_reserving_drafts():
    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other_owner = _seller_fixture(), _seller_fixture()
                session.add_all([owner, other_owner])
                await session.flush()
                product, sibling, foreign = (
                    CatalogProduct(user_id=seller.id, kind="variable")
                    for seller in (owner, owner, other_owner)
                )
                session.add_all([product, sibling, foreign])
                await session.flush()
                signature = "a" * 64

                def offer(parent, sku, status="active", digest=signature):
                    return CatalogOffer(
                        user_id=parent.user_id, product_id=parent.id, sku=sku,
                        status=status, variant_signature=digest,
                    )

                first = offer(product, "FIRST")
                draft = offer(product, "DRAFT", "draft")
                archived = offer(product, "ARCHIVED", "archived")
                deleted = offer(product, "DELETED")
                deleted.deleted_at = func.now()
                legacy = offer(product, "NO-SIGNATURE", digest=None)
                session.add_all([
                    first, draft, archived, deleted, legacy,
                    offer(product, "DISTINCT", digest="b" * 64),
                    offer(sibling, "SIBLING"), offer(foreign, "FIRST"),
                ])
                await session.flush()

                with pytest.raises(IntegrityError, match="ck_catalog_offers_variant_signature"):
                    async with session.begin_nested():
                        session.add(offer(product, "INVALID", "draft", "A" * 64))
                        await session.flush()

                for candidate in (draft, archived):
                    with pytest.raises(IntegrityError, match="uq_catalog_offers_active_variant_signature"):
                        async with session.begin_nested():
                            candidate.status = "active"
                            await session.flush()
                with pytest.raises(IntegrityError, match="uq_catalog_offers_active_variant_signature"):
                    async with session.begin_nested():
                        deleted.deleted_at = None
                        await session.flush()

                first.status = "archived"
                await session.flush()
                await session.refresh(draft)
                draft.status = "active"
                await session.flush()
                await session.refresh(draft)
                assert draft.variant_signature == signature
                assert draft.sku == "DRAFT"
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_parallel_active_offers_only_one_can_claim_signature():
    engine = _draft_test_engine()
    owner = _seller_fixture()
    owner_id = owner.id
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
            session.add(owner)
            await session.flush()
            product = CatalogProduct(user_id=owner_id, kind="variable")
            session.add(product)
            await session.flush()
            product_id = product.id

        ready = [asyncio.Event(), asyncio.Event()]

        async def claim(position):
            try:
                async with AsyncSession(engine) as session, session.begin():
                    await session.execute(text("SELECT 1"))
                    ready[position].set()
                    await ready[1 - position].wait()
                    session.add(CatalogOffer(
                        user_id=owner_id, product_id=product_id, sku=f"PARALLEL-{position}",
                        status="active", variant_signature="c" * 64,
                    ))
                    await session.flush()
                return "stored"
            except IntegrityError as exc:
                assert "uq_catalog_offers_active_variant_signature" in str(exc)
                return "duplicate"

        results = await asyncio.wait_for(asyncio.gather(claim(0), claim(1)), timeout=10)
        assert sorted(results) == ["duplicate", "stored"]
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(func.count()).select_from(CatalogOffer).where(
                CatalogOffer.product_id == product_id, CatalogOffer.status == "active",
            )) == 1
    finally:
        await engine.dispose()


@pytest.mark.parametrize("kind", ["variable", "variable_bundle"])
async def test_catalog_activation_preview_reports_explicit_variant_combination_issues(kind):
    from schemas.catalog import CatalogActivationPreview

    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()
                card = CatalogProduct(user_id=owner.id, kind=kind, title="Варианты")
                other_card = CatalogProduct(user_id=owner.id, kind=kind, title="Другая карточка")
                color, size, unused = [
                    CatalogAttributeDefinition(user_id=owner.id, slug=slug, type="enum", is_variant_axis=True)
                    for slug in ("preview-color", "preview-size", "preview-unused")
                ]
                session.add_all([card, other_card, color, size, unused])
                await session.flush()
                red, blue, small = [
                    CatalogAttributeOption(user_id=owner.id, attribute_id=attr.id, code=code, label=code)
                    for attr, code in ((color, "red"), (color, "blue"), (size, "small"))
                ]
                session.add_all([red, blue, small] + [
                    CatalogProductVariantAxis(
                        user_id=owner.id, product_id=card.id, attribute_id=attr.id, position=i,
                    ) for i, attr in enumerate((color, size))
                ])
                offers = {
                    sku: CatalogOffer(
                        user_id=owner.id, product_id=other_card.id if sku == "OTHER" else card.id, sku=sku,
                        status="archived" if sku == "ARCHIVED" else "draft",
                        deleted_at=datetime.now(timezone.utc) if sku == "DELETED" else None,
                    )
                    for sku in ("FIRST", "DUPLICATE", "MISSING", "DISTINCT", "ARCHIVED", "DELETED", "OTHER")
                }
                session.add_all(offers.values())
                await session.flush()
                for sku, offer in offers.items():
                    opts = [(color, blue if sku == "DISTINCT" else red)]
                    if sku != "MISSING":
                        opts.append((size, small))
                    session.add_all([
                        CatalogOfferAttributeValue(
                            user_id=owner.id, offer_id=offer.id, attribute_id=attr.id, value_type="enum",
                            option_id=option.id,
                        ) for attr, option in opts
                    ])
                await session.flush()

                async def preview():
                    return CatalogActivationPreview.model_validate(await drafts.preview_catalog_draft_activation(
                        session, owner_id=owner.id, product_id=card.id,
                    ))

                result = await preview()
                assert result == await preview()
                assert result.offers_by_status.model_dump() == dict(draft=4, active=0, archived=1, deleted=1)
                issues = [i for i in result.issues if not i.code.endswith("_UNVERIFIED")]
                assert [i.code for i in issues] == ["DUPLICATE_VARIANT_COMBINATION", "MISSING_AXIS_VALUE"]
                assert all(sku in issues[0].message for sku in ("FIRST", "DUPLICATE"))
                assert "MISSING" in issues[1].message
                assert result.ready_for_local_activation is False
                assert result.marketplace_operation_performed is False

                missing = offers["MISSING"]
                session.add(CatalogOfferAttributeValue(
                    user_id=owner.id, offer_id=missing.id, attribute_id=size.id, value_type="enum",
                    option_id=small.id,
                ))
                offers["DUPLICATE"].status = "archived"
                offers["FIRST"].deleted_at = datetime.now(timezone.utc)
                await session.flush()
                corrected = await preview()
                assert [i.code for i in corrected.issues] == (
                    ["VARIANT_COMBINATIONS_UNVERIFIED", "BUNDLE_RECIPE_UNVERIFIED"]
                    if kind == "variable_bundle" else ["VARIANT_COMBINATIONS_UNVERIFIED"]
                )
                assert corrected.ready_for_local_activation is False
                assert all(offer.variant_signature is None and offer.version == 1 for offer in offers.values())
                assert card.version == 1 and card.status == "draft"
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_catalog_http_replaces_one_explicit_product_attribute_with_current_version(monkeypatch):
    from datetime import timedelta

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import create_app
    from core.database import Database
    from models.subscription_model import Subscription, SubscriptionStatus
    from models.tariffs_model import TariffLimit, TariffPlan
    from utils.jwt import create_access_token

    engine = _draft_test_engine()
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(Database, "_async_session_maker", sessions)
    monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)
    owner, other, reader = [_seller_fixture() for _ in range(3)]
    def headers(user):
        return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id), 'sv': 1})}"}

    try:
        now = datetime.now(timezone.utc)
        async with sessions() as db, db.begin():
            db.add_all([owner, other, reader])
            tariffs = [TariffPlan(id=uuid4(), code=f"test-{uuid4()}", name="Тест", description="Тест",
                                  is_public=False) for _ in range(2)]
            db.add_all(tariffs)
            await db.flush()
            db.add_all([
                TariffLimit(tariff_id=tariffs[0].id, limit_type="catalog_write", limit_value=1),
                TariffLimit(tariff_id=tariffs[1].id, limit_type="catalog_read", limit_value=1),
                *(Subscription(user_id=u.id, tariff_id=tariffs[u is reader].id, status=SubscriptionStatus.ACTIVE,
                               current_period_start=now - timedelta(days=1), current_period_end=now + timedelta(days=1))
                  for u in (owner, other, reader))
            ])
            card = CatalogProduct(user_id=owner.id, kind="variable")
            gone = CatalogProduct(user_id=owner.id, kind="simple", deleted_at=now)
            active = CatalogProduct(user_id=owner.id, kind="simple", status="active")
            definitions = {
                kind: CatalogAttributeDefinition(user_id=owner.id, slug=kind, type=kind, multiple=kind=="string",
                                                 allow_custom=kind=="color", required=kind=="enum")
                for kind in ("string", "enum", "number", "boolean", "color", "date")
            }
            axis = CatalogAttributeDefinition(user_id=owner.id, slug="axis", type="enum", is_variant_axis=True)
            foreign = CatalogAttributeDefinition(user_id=other.id, slug="foreign", type="enum")
            db.add_all([card, gone, active, axis, foreign, *definitions.values()])
            await db.flush()
            own_option = CatalogAttributeOption(user_id=owner.id, attribute_id=definitions["enum"].id, code="s", label="S")
            wrong_option = CatalogAttributeOption(user_id=owner.id, attribute_id=definitions["color"].id, code="r", label="R")
            foreign_option = CatalogAttributeOption(user_id=other.id, attribute_id=foreign.id, code="f", label="F")
            offer = CatalogOffer(user_id=owner.id, product_id=card.id, sku="EXISTING-SKU")
            db.add_all([own_option, wrong_option, foreign_option, offer,
                        CatalogProductVariantAxis(user_id=owner.id, product_id=card.id, attribute_id=axis.id, position=0)])
            await db.flush()
            db.add(CatalogOfferAttributeValue(user_id=owner.id, offer_id=offer.id,
                                              attribute_id=definitions["boolean"].id, value_type="boolean", value_boolean=True))

        base = f"/catalog/products/{card.id}"
        def option(row):
            return {"option_id": str(row.id)}

        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            def save(kind, values, version, *, actor=owner, parent=card.id):
                attr = definitions[kind].id if kind in definitions else kind
                return client.put(f"/catalog/products/{parent}/attributes/{attr}",
                                  json={"expected_version": version, "values": values}, headers=headers(actor))

            put_url = f'{base}/attributes/{definitions["boolean"].id}'
            assert (await client.put(put_url, json={"expected_version": 1, "values": [False]})).status_code == 401
            assert (await save("boolean", [False], 1, actor=reader)).status_code == 403
            foreign_card = await save("boolean", [False], 1, actor=other)
            missing_card = await save("boolean", [False], 1, actor=other, parent=uuid4())
            assert foreign_card.status_code == missing_card.status_code == 404
            assert foreign_card.json()["error"] == missing_card.json()["error"]
            gone_card = await save("boolean", [False], 99, parent=gone.id)
            assert gone_card.status_code == 404 and gone_card.json()["error"] == missing_card.json()["error"]
            active_card = await save("boolean", [False], 1, parent=active.id)
            assert active_card.status_code == 409 and active_card.json()["error"]["code"] == "PRODUCT_NOT_DRAFT"
            for attr_id in (foreign.id, uuid4()):
                response = await save(attr_id, [False], 1)
                assert response.status_code == 404 and response.json()["error"]["code"] == "ATTRIBUTE_NOT_FOUND"
            for kind, values in (
                ("boolean", ["false"]), ("boolean", [False, True]), ("string", ["A", " A "]),
                ("number", [1.01]), ("number", ["1.000000001"]), ("date", ["2026-02-29"]),
                ("enum", []), ("enum", [option(wrong_option)]), ("enum", [option(foreign_option)]),
                ("color", ["#xx0000"]), (axis.id, [option(own_option)]),
            ):
                assert (await save(kind, values, 1)).status_code == 422, (kind, values)
            assert (await save("boolean", [False], True)).status_code == 422

            version = 1
            cases = [
                ("string", ["Хлопок", "Лён"]), ("boolean", [False]), ("enum", [option(own_option)]),
                ("number", ["123456789012345678901234.12500001"]), ("date", ["2028-02-29"]),
                ("color", ["#A1B2C3"]),
            ]
            for kind, values in cases:
                response = await save(kind, values, version)
                assert response.status_code == 200, response.text
                assert response.headers["cache-control"] == "private, no-store"
                version += 1
                assert (response.json()["id"], response.json()["version"]) == (str(card.id), version)

            async def explicit():
                response = await client.get(f"{base}/attributes", headers=headers(owner))
                assert response.status_code == 200, response.text
                values = {}
                for row in response.json()["items"]:
                    values.setdefault(row["type"], []).append(row["value"])
                return values

            values = await explicit()
            assert values == {"string": ["Хлопок", "Лён"], "boolean": [False],
                              "enum": [{"id": str(own_option.id), "label": "S"}],
                              "number": ["123456789012345678901234.12500001"], "date": ["2028-02-29"],
                              "color": ["#A1B2C3"]}
            assert (await save("color", ["#a1B2c3"], version)).json()["version"] == version
            stale = await save("boolean", [True], version - 1)
            assert stale.status_code == 409 and stale.json()["error"]["details"] == {"current_version": version}
            assert (await save("string", ["Новый", "Новый"], version)).status_code == 422
            assert await explicit() == values
            outcomes = await asyncio.gather(save("string", ["Лён", "Хлопок"], version), save("color", [], version))
            assert sorted(r.status_code for r in outcomes) == [200, 409]
            if outcomes[0].status_code == 409:
                assert (await save("string", ["Лён", "Хлопок"], version + 1)).status_code == 200
            else:
                assert (await save("color", [], version + 1)).status_code == 200
            version += 2
            assert await explicit() == {**{k: v for k, v in values.items() if k != "color"}, "string": ["Лён", "Хлопок"]}
            history = (await client.get(f"{base}/revisions", headers=headers(owner))).json()["items"]
            assert [r["version"] for r in history] == list(range(version, 1, -1))
            changes = [r["snapshot"]["attribute_change"] for r in history]
            assert {"attribute_id": str(definitions["boolean"].id), "before": [], "after": [False]} in changes
            assert {"attribute_id": str(definitions["string"].id), "before": ["Хлопок", "Лён"],
                    "after": ["Лён", "Хлопок"]} in changes
            assert {"attribute_id": str(definitions["color"].id), "before": ["#A1B2C3"], "after": []} in changes
            async with sessions() as db:
                stored = await db.get(CatalogOffer, offer.id)
                assert (stored.version, stored.status, stored.sku) == (1, "draft", "EXISTING-SKU")
                flag = await db.get(CatalogOfferAttributeValue, (owner.id, offer.id, definitions["boolean"].id, 0))
                assert flag.value_boolean is True
                axis_value = await db.get(CatalogProductVariantAxis, (owner.id, card.id, axis.id))
                assert axis_value.position == 0 and axis_value.axis_enabled is True
    finally:
        await engine.dispose()


async def test_catalog_attribute_replacement_rolls_back_if_revision_cannot_be_saved():
    from schemas.catalog import CatalogProductAttributeCommand

    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()
                card = CatalogProduct(user_id=owner.id, kind="simple")
                definition = CatalogAttributeDefinition(user_id=owner.id, slug="text", type="string")
                session.add_all([card, definition])
                await session.flush()
                ids = owner.id, card.id, definition.id
                session.add(CatalogProductAttributeValue(
                    user_id=ids[0], product_id=ids[1], attribute_id=ids[2],
                    value_type="string", value_text="Исходное значение",
                ))
                # Занимаем следующую версию в одноразовой БД, чтобы отказ возник после записи значения.
                session.add(CatalogProductRevision(
                    user_id=ids[0], product_id=ids[1], version=2, actor_id=ids[0],
                    request_id=uuid4(), action="edit", snapshot={"title": "Стендовый конфликт"},
                ))
                await session.flush()
                with pytest.raises(IntegrityError):
                    await drafts.set_catalog_draft_product_attribute(
                        session, owner_id=ids[0], product_id=ids[1], attribute_id=ids[2], request_id=uuid4(),
                        payload=CatalogProductAttributeCommand(expected_version=1, values=["Новое значение"]),
                    )
                assert (await session.get(CatalogProduct, ids[1], populate_existing=True)).version == 1
                row = await session.get(CatalogProductAttributeValue, (*ids, 0), populate_existing=True)
                assert row.value_text == "Исходное значение"
            await outer.rollback()
    finally:
        await engine.dispose()


async def test_catalog_http_offer_attribute_inheritance_and_versioned_overrides(monkeypatch):
    from datetime import timedelta

    import httpx
    import requests
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import create_app
    from core.database import Database
    from models.subscription_model import Subscription, SubscriptionStatus
    from models.tariffs_model import TariffLimit, TariffPlan
    from utils.jwt import create_access_token

    def unexpected_http(*args, **kwargs):
        pytest.fail("Локальная команда характеристик не должна вызывать внешнее API")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected_http)
    monkeypatch.setattr(requests.Session, "request", unexpected_http)
    engine = _draft_test_engine()
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(Database, "_async_session_maker", sessions)
    monkeypatch.setattr(config, "CATALOG_DRAFT_WRITE_ENABLED", True)
    owner, other, reader = [_seller_fixture() for _ in range(3)]

    def headers(user=owner):
        return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id), 'sv': 1})}"}

    try:
        now = datetime.now(timezone.utc)
        async with sessions() as db, db.begin():
            db.add_all([owner, other, reader])
            tariffs = [TariffPlan(id=uuid4(), code=f"test-{uuid4()}", name="Тест", description="Тест",
                                  is_public=False) for _ in range(2)]
            db.add_all(tariffs)
            await db.flush()
            db.add_all([
                TariffLimit(tariff_id=tariffs[0].id, limit_type="catalog_write", limit_value=1),
                TariffLimit(tariff_id=tariffs[1].id, limit_type="catalog_read", limit_value=1),
                *(Subscription(user_id=u.id, tariff_id=tariffs[u is reader].id, status=SubscriptionStatus.ACTIVE,
                               current_period_start=now - timedelta(days=1), current_period_end=now + timedelta(days=1))
                  for u in (owner, other, reader)),
            ])
            card, another, archived, gone = [
                CatalogProduct(user_id=owner.id, kind="variable", **fields)
                for fields in ({}, {}, {"status": "archived"}, {"deleted_at": now})
            ]
            definitions = {
                kind: CatalogAttributeDefinition(user_id=owner.id, slug=kind, type=kind, multiple=kind == "string",
                                                 allow_custom=kind == "color", required=kind in ("enum", "number"),
                                                 allow_offer_override=True)
                for kind in ("string", "enum", "number", "boolean", "color", "date")
            }
            legacy = CatalogAttributeDefinition(user_id=owner.id, slug="legacy", type="string")
            axis = CatalogAttributeDefinition(user_id=owner.id, slug="axis", type="enum",
                                              is_variant_axis=True, allow_offer_override=True)
            foreign = CatalogAttributeDefinition(user_id=other.id, slug="foreign", type="enum")
            db.add_all([card, another, archived, gone, legacy, axis, foreign, *definitions.values()])
            await db.flush()
            selected = CatalogAttributeOption(user_id=owner.id, attribute_id=definitions["enum"].id, code="a", label="А")
            axis_option = CatalogAttributeOption(user_id=owner.id, attribute_id=axis.id, code="b", label="Б")
            foreign_option = CatalogAttributeOption(user_id=other.id, attribute_id=foreign.id, code="c", label="В")
            main = CatalogOffer(user_id=owner.id, product_id=card.id, sku="MAIN", variant_signature="b" * 64)
            sibling = CatalogOffer(user_id=owner.id, product_id=card.id, sku="SIBLING")
            elsewhere = CatalogOffer(user_id=owner.id, product_id=another.id, sku="ELSEWHERE")
            archived_offer = CatalogOffer(user_id=owner.id, product_id=card.id, sku="ARCHIVED", status="archived")
            gone_offer = CatalogOffer(user_id=owner.id, product_id=card.id, sku="GONE", deleted_at=now)
            blocked = [
                CatalogOffer(user_id=owner.id, product_id=parent.id, sku=f"BLOCKED-{idx}")
                for idx, parent in enumerate((archived, gone))
            ]
            db.add_all([selected, axis_option, foreign_option, main, sibling, elsewhere, archived_offer, gone_offer,
                        *blocked, CatalogProductVariantAxis(
                            user_id=owner.id, product_id=card.id, attribute_id=axis.id, position=0)])
            await db.flush()
            db.add_all([
                CatalogProductAttributeValue(user_id=owner.id, product_id=card.id, attribute_id=attribute.id,
                                             value_type=attribute.type, **fields)
                for attribute, fields in (
                    (definitions["string"], {"value_text": "Хлопок", "multiple": True}),
                    (definitions["number"], {"value_number": Decimal("180.12345678")}),
                    (axis, {"option_id": axis_option.id}),
                )
            ])
            db.add(CatalogOfferAttributeValue(user_id=owner.id, offer_id=main.id, attribute_id=legacy.id,
                                              value_type="string", value_text="Старое значение"))
            db.add(CatalogOfferAttributeValue(user_id=owner.id, offer_id=main.id, attribute_id=axis.id,
                                              value_type="enum", option_id=axis_option.id))

        def ref(option):
            return {"option_id": str(option.id)}

        def offer_url(offer, parent=card.id):
            return f"/catalog/products/{parent}/offers/{offer}"

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as client:
            def save(attr, values, version, *, product_version=1, user=owner, parent=card.id, offer=main.id):
                attr = definitions.get(attr, attr)
                return client.put(f"{offer_url(offer, parent)}/attributes/{getattr(attr, 'id', attr)}",
                                  json={"expected_version": version, "expected_product_version": product_version,
                                        "values": values}, headers=headers(user))

            async def effective(offer, **params):
                response = await client.get(f"{offer_url(offer)}/effective-attributes",
                                            headers=headers(), params=params)
                assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store", response.text
                return response.json()

            before = {row["slug"]: row for row in (await effective(main.id))["items"]}
            assert before["string"]["source"] == "product" and before["string"]["value"] == "Хлопок"
            assert before["number"]["value"] == "180.12345678"
            assert before["legacy"]["source"] == "offer" and before["legacy"]["policy_conflict"] is True
            assert before["axis"]["source"] == "offer" and before["axis"]["allow_offer_override"] is False
            assert before["axis"]["policy_conflict"] is False
            sibling_before = (await effective(sibling.id))["items"]
            assert {row["slug"] for row in sibling_before} == {"string", "number"}
            explicit = await client.get(f"{offer_url(main.id)}/attributes", headers=headers())
            assert {row["slug"] for row in explicit.json()["items"]} == {"axis", "legacy"}
            assert all("source" not in row for row in explicit.json()["items"])
            assert (await effective(main.id, limit=1))["has_more"] is True
            assert (await effective(main.id, offset=50))["items"] == []

            forbidden = await save(legacy, ["Нельзя"], 1)
            assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "OFFER_OVERRIDE_FORBIDDEN"
            assert (await save("string", ["Другой продавец"], 1, user=other)).status_code == 404
            assert (await save("string", ["Нет прав записи"], 1, user=reader)).status_code == 403
            assert (await save("string", ["Чужая карточка"], 1, offer=elsewhere.id)).status_code == 404
            assert (await save(foreign, [ref(foreign_option)], 1)).status_code == 404
            for blocked_offer in [archived_offer, gone_offer, *blocked]:
                assert (await save("string", ["Нельзя"], 1, parent=blocked_offer.product_id,
                                   offer=blocked_offer.id)).status_code == 404
            for attr, values in ((axis, [ref(axis_option)]), ("enum", []), ("enum", [ref(axis_option)]),
                                 ("enum", [ref(foreign_option)]), ("number", [0]), ("string", ["Х", "Х"])):
                assert (await save(attr, values, 1)).status_code == 422

            version = 1
            cases = [("string", ["Лён", "Шёлк"]), ("number", ["0"]), ("boolean", [False]),
                     ("date", ["2028-02-29"]), ("color", ["#a1B2c3"]), ("enum", [ref(selected)])]
            for attr, value in cases:
                outcome = await save(attr, value, version)
                assert outcome.status_code == 200 and outcome.headers["cache-control"] == "private, no-store", outcome.text
                version += 1
                assert outcome.json()["version"] == version
            stale = await save("string", ["Не записать"], 1)
            assert stale.status_code == 409 and stale.json()["error"]["details"] == {"current_version": version}
            assert (await save("color", ["#A1B2C3"], version)).json()["version"] == version

            queries = []

            def count_sql(*args):
                queries.append(args[2])

            event.listen(engine.sync_engine, "before_cursor_execute", count_sql)
            try:
                first = await effective(main.id, limit=1)
                one_row_queries = len(queries)
                queries.clear()
                response = await effective(main.id)
                assert len(queries) == one_row_queries
                assert first["items"] == response["items"][:1]
            finally:
                event.remove(engine.sync_engine, "before_cursor_execute", count_sql)

            values = {}
            for row in response["items"]:
                values.setdefault(row["slug"], []).append(row["value"])
            assert values == {"string": ["Лён", "Шёлк"], "number": ["0"], "boolean": [False],
                              "date": ["2028-02-29"], "color": ["#A1B2C3"],
                              "enum": [{"id": str(selected.id), "label": "А"}], "legacy": ["Старое значение"],
                              "axis": [{"id": str(axis_option.id), "label": "Б"}]}
            assert (await effective(sibling.id))["items"] == sibling_before

            for attr, user, path in (("чужой", other, offer_url(main.id)),
                                     ("чужая карточка", owner, offer_url(elsewhere.id)),
                                     ("удалено", owner, offer_url(gone_offer.id))):
                assert (await client.get(f"{path}/effective-attributes", headers=headers(user))).status_code == 404, attr

            parent_change = await client.put(
                f'/catalog/products/{card.id}/attributes/{definitions["string"].id}',
                json={"expected_version": 1, "values": ["Конопля"]}, headers=headers())
            assert parent_change.status_code == 200
            assert (await save("string", [], version)).status_code == 409
            race = await asyncio.gather(save("string", [], version, product_version=2),
                                        save(legacy, [], version, product_version=2))
            assert sorted(result.status_code for result in race) == [200, 409]
            if race[0].status_code == 409:
                assert (await save("string", [], version + 1, product_version=2)).status_code == 200
            else:
                assert (await save(legacy, [], version + 1, product_version=2)).status_code == 200
            version += 2
            assert (await save("enum", [], version, product_version=2)).status_code == 422
            final = {row["slug"]: row for row in (await effective(main.id))["items"]}
            assert final["string"]["source"] == "product" and final["string"]["value"] == "Конопля"
            assert "legacy" not in final
            assert [row["value"] for row in (await effective(sibling.id))["items"] if row["slug"] == "string"] == ["Конопля"]

            history = (await client.get(f"{offer_url(main.id)}/revisions", headers=headers())).json()["items"]
            assert [row["version"] for row in history] == list(range(version, 1, -1))
            assert all(row["actor_id"] == str(owner.id) and row["request_id"] and row["created_at"] for row in history)
            assert len({row["request_id"] for row in history}) == len(history)
            assert {"attribute_id": str(legacy.id), "before": ["Старое значение"], "after": []} in [
                row["snapshot"]["attribute_change"] for row in history
            ]

        async with sessions() as db:
            stored = await db.get(CatalogOffer, main.id)
            assert (stored.sku, stored.variant_signature, stored.product_id) == ("MAIN", "b" * 64, card.id)
            assert (await db.get(CatalogOffer, sibling.id)).version == 1
            assert (await db.get(CatalogProduct, card.id)).version == 2
            assert await db.get(CatalogOfferAttributeValue, (owner.id, sibling.id, definitions["string"].id, 0)) is None
    finally:
        await engine.dispose()


async def test_catalog_offer_attribute_replacement_rolls_back_if_revision_cannot_be_saved():
    from schemas.catalog import CatalogOfferAttributeCommand

    engine = _draft_test_engine()
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner = _seller_fixture()
                session.add(owner)
                await session.flush()
                card = CatalogProduct(user_id=owner.id, kind="simple")
                definition = CatalogAttributeDefinition(user_id=owner.id, slug="text", type="string",
                                                        allow_offer_override=True)
                session.add_all([card, definition])
                await session.flush()
                offer = CatalogOffer(user_id=owner.id, product_id=card.id, sku="ROLLBACK-OFFER")
                session.add(offer)
                await session.flush()
                ids = owner.id, card.id, offer.id, definition.id
                session.add(CatalogOfferAttributeValue(
                    user_id=ids[0], offer_id=ids[2], attribute_id=ids[3], value_type="string", value_text="Старое",
                ))
                session.add(CatalogOfferRevision(
                    user_id=ids[0], offer_id=ids[2], version=2, actor_id=ids[0],
                    request_id=uuid4(), action="edit", snapshot={"sku": "Стендовый конфликт"},
                ))
                await session.flush()
                with pytest.raises(IntegrityError):
                    await drafts.set_catalog_draft_offer_attribute(
                        session, owner_id=ids[0], product_id=ids[1], offer_id=ids[2], attribute_id=ids[3],
                        request_id=uuid4(),
                        payload=CatalogOfferAttributeCommand(expected_version=1, expected_product_version=1,
                                                             values=["Не записать"]),
                    )
                assert (await session.get(CatalogOffer, ids[2], populate_existing=True)).version == 1
                row = await session.get(CatalogOfferAttributeValue, (ids[0], ids[2], ids[3], 0), populate_existing=True)
                assert row.value_text == "Старое"
            await outer.rollback()
    finally:
        await engine.dispose()
