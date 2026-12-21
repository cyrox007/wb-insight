"""Фикстура и контроль цен/остатков для сквозной проверки редактора ТП."""

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import models  # noqa: F401 — зарегистрировать существующие ORM-модели
from core.database import Database
from models.subscription_model import Subscription, SubscriptionStatus
from models.tariffs_model import TariffLimit, TariffPlan
from models.tokens_model import APIToken, Marketplace
from models.users_model import User, UserRoleAssociation
from models.wb_price import WbPriceCurrent
from models.wb_stock import WbStock
from settings import config
from sqlalchemy import select
from utils.hashed_password import hash_password


async def main():
    # Ни один режим этого скрипта не подключается к рабочей БД.
    if config.APP_ENV != "test" or config.DB_HOST != "127.0.0.1" or config.DB_NAME != "wb_demo_browser_test":
        raise RuntimeError("Требуется изолированная PostgreSQL для браузерных проверок")
    email = os.environ["WB_OFFER_QA_EMAIL"]
    if not email.endswith("@example.com"):
        raise RuntimeError("Требуется синтетическая учётная запись")
    now = datetime.now(timezone.utc)
    try:
        async with Database.sessionmaker()() as db, db.begin():
            if sys.argv[1:] == ["seed"]:
                user = User(email=email, phone="79123456789", entity_type="individual",
                            full_name="Синтетический продавец ТП",
                            hashed_password=hash_password(os.environ["WB_OFFER_QA_PASSWORD"]),
                            email_verified_at=now)
                tariff = TariffPlan(code="qa-offer-editor", name="Тест", description="Тест", is_public=False)
                db.add_all([user, tariff])
                await db.flush()
                # Реквизиты вымышлены, отозваны и никогда не передаются наружу.
                token = APIToken(user_id=user.id, marketplace=Marketplace.WILDBERRIES,
                                 encrypted_token="unused-synthetic-value", is_active=False, is_revoked=True)
                db.add_all([
                    token, UserRoleAssociation(user_id=user.id, role="user"),
                    TariffLimit(tariff_id=tariff.id, limit_type="catalog_write", limit_value=1),
                    Subscription(user_id=user.id, tariff_id=tariff.id, status=SubscriptionStatus.ACTIVE,
                                 current_period_start=now - timedelta(days=1),
                                 current_period_end=now + timedelta(days=1)),
                ])
                await db.flush()
                for item, sku in [(91101, "PIM11-A"), (91102, "PIM11-B")]:
                    db.add_all([
                        WbPriceCurrent(user_id=user.id, token_id=token.id, nm_id=item, size_id=item,
                                       vendor_code=sku, base_price=Decimal("1450.50"),
                                       discounted_price=Decimal("1380.25")),
                        WbStock(user_id=user.id, token_id=token.id, nm_id=item, chrt_id=item,
                                warehouse_id=1, quantity=17, price=Decimal("1380.25")),
                    ])
                return
            if sys.argv[1:] != ["snapshot"]:
                raise RuntimeError("Ожидается seed или snapshot")
            owner = select(User.id).where(User.email == email).scalar_subquery()
            rows = []
            for model in (WbPriceCurrent, WbStock):
                # Сравниваем все поля и строки продавца, включая даты и идентификаторы.
                query = select(*model.__table__.columns).where(model.user_id == owner).order_by(model.id)
                rows.append([dict(row) for row in (await db.execute(query)).mappings()])
            if [len(group) for group in rows] != [2, 2]:
                raise RuntimeError("У синтетического продавца должны быть две цены и два остатка")
            print(json.dumps(rows, default=str, sort_keys=True))
    finally:
        await Database.dispose()


if __name__ == "__main__":
    asyncio.run(main())
