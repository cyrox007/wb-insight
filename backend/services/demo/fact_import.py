"""Одноразовый импорт операционного среза демо только в тестовую PostgreSQL."""

import re

from sqlalchemy import func, insert, select
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

# The CLI does not import web routers; register the mapped User relations explicitly.
from models import tariffs_model  # noqa: F401
from models.tokens_model import APIToken, Marketplace
from models.users_model import User
from models.wb_operational import WbOrder, WbSale
from models.wb_report import WbRealizationReport
from services.demo.fact_projection import DayFacts
from services.demo_provisioning import (
    SHOWCASE_EMAIL, SHOWCASE_FIXTURE_PERIOD, SHOWCASE_FIXTURE_SHA256, SHOWCASE_FIXTURE_VERSION,
    SHOWCASE_PHONE, provision_showcase,
)


# Stable transaction-wide lock for the one reserved showcase identity.
LOCK_KEY = 251_053_001
TABLES = (
    ("orders", WbOrder, "srid"),
    ("sales", WbSale, "sale_id"),
    ("reports", WbRealizationReport, "rrd_id"),
)


def require_test_target(url: URL, app_env: str) -> None:
    if (
        app_env != "test" or url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1"
        or not re.fullmatch(r"[a-z0-9_]+_test", url.database or "") or url.query
    ):
        raise ValueError("Разрешена только локальная PostgreSQL с тестовым именем БД и APP_ENV=test")


def _prepare(days: tuple[DayFacts, ...]) -> dict:
    projected = {}
    for kind, _, key in TABLES:
        rows = [row for day in days for row in getattr(day, kind)]
        by_key = {row[key]: row for row in rows}
        if len(by_key) != len(rows):
            raise ValueError("В проектируемых фактах есть повтор идентификатора")
        projected[kind] = by_key
    if len(days) != 720 or tuple(map(len, projected.values())) != (6089, 5743, 1214):
        raise ValueError("Неполный срез закреплённых демофактов")
    return projected


async def _write_table(session: AsyncSession, model, key, projected: dict, user_id, token_id) -> int:
    columns = sorted(set().union(*(row.keys() for row in projected.values())))
    selected = select(model.user_id, *(getattr(model, col) for col in columns)).where(model.token_id == token_id)
    defaults = dict.fromkeys(columns)

    def verify(existing):
        if len(existing) != len(projected):
            raise ValueError("Неполный импорт: существующие факты не перезаписываются")
        for actual in existing:
            expected = projected.get(actual[key])
            if actual["user_id"] != user_id or expected is None or any(
                actual[col] != expected.get(col) for col in columns
            ):
                raise ValueError("Существующие факты отличаются от проверенного набора")

    existing = (await session.execute(selected)).mappings().all()
    if existing:
        verify(existing)
        return 0
    await session.execute(insert(model), [
        {**defaults, **row, "user_id": user_id, "token_id": token_id}
        for row in projected.values()
    ])
    verify((await session.execute(selected)).mappings().all())
    return len(projected)


async def import_test_facts(url: URL, *, app_env: str, days: tuple[DayFacts, ...]) -> dict[str, int]:
    """Блокирует конкурирующий запуск, проверяет владельца и пишет всё либо ничего."""
    require_test_target(url, app_env)
    projected = _prepare(days)
    engine = create_async_engine(url, hide_parameters=True, connect_args={"timeout": 5, "command_timeout": 60})
    try:
        async with AsyncSession(engine) as session, session.begin():
            actual_db = await session.scalar(select(func.current_database()))
            if actual_db != url.database:
                raise ValueError("Подключена не та тестовая база")
            await session.execute(select(func.pg_advisory_xact_lock(LOCK_KEY)))
            installation = await provision_showcase(
                session, fixture_version=SHOWCASE_FIXTURE_VERSION, fixture_sha256=SHOWCASE_FIXTURE_SHA256,
                period_from=SHOWCASE_FIXTURE_PERIOD[0], period_to=SHOWCASE_FIXTURE_PERIOD[1],
            )
            account = await session.get(User, installation.user_id)
            token = await session.get(APIToken, installation.token_id)
            if (
                installation.state != "installing"
                or account is None or account.account_kind != "showcase_demo"
                or account.email != SHOWCASE_EMAIL or account.phone != SHOWCASE_PHONE
                or account.is_active or account.is_staff
                or token is None or token.user_id != account.id or token.marketplace != Marketplace.WILDBERRIES
                or token.data_origin != "synthetic_demo" or token.token_type != "demo_fixture"
                or token.is_active or not token.is_revoked or token.encrypted_token is not None
            ):
                raise ValueError("Изменения разрешены только для отключённой непубличной демоустановки")
            return {
                kind: await _write_table(session, model, key, projected[kind], account.id, token.id)
                for kind, model, key in TABLES
            }
    finally:
        await engine.dispose()
