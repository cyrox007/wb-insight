"""Проверки схемы каталога на отдельной мигрированной PostgreSQL."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from models.catalog import CatalogOffer, CatalogProduct
from models.users_model import User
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
