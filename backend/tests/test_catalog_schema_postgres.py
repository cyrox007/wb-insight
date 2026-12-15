"""Проверки схемы каталога на отдельной мигрированной PostgreSQL."""

import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from models.catalog import CatalogOffer, CatalogProduct, CatalogProductRevision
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
