"""DB integration for synthetic installations; run on a disposable, migrated PostgreSQL."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from integrations.wildberries.token_metadata import WBTokenValidationError
from models.demo_installation import DemoInstallation
from models.tokens_model import APIToken, Marketplace
from models.users_model import User
from services import marketplace_access_service, token_services
from services.dashboard.account_scope import (
    DashboardAccountUnavailableError, resolve_confirmed_demo_scope, resolve_dashboard_scope,
)
from settings import config


@pytest.mark.asyncio
async def test_demo_cannot_reach_stored_credential_decryption(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("synthetic credentials must not reach decryption")

    monkeypatch.setattr(token_services, "decrypt_token_with_legacy_status", unexpected)
    token = APIToken(marketplace=Marketplace.WILDBERRIES, data_origin="synthetic_demo",
                     encrypted_token=None, is_active=False, is_revoked=True)
    assert not token.is_valid
    with pytest.raises(WBTokenValidationError) as err:
        await token_services.check_stored_wb_token(None, uuid4(), token)
    assert err.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
async def test_demo_owner_scope_and_db_invariants(monkeypatch):
    from datetime import date, datetime, timezone
    from decimal import Decimal

    from models.wb_finance_summary import WbFinanceReportSummary
    from services.dashboard.finance_reconciliation import get_finance_reconciliation
    from services.wb_finance_summary_service import save_finance_report_summaries

    async def allow_test_quota(*args, **kwargs):
        return 10

    monkeypatch.setattr(marketplace_access_service, "get_wb_account_limit", allow_test_quota)
    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "disposable database required"
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                ids = [uuid4() for _ in range(3)]
                seller = User(id=ids[0], email=f"{ids[0]}@example.invalid", phone="00000000201",
                    hashed_password="synthetic", full_name="Seller fixture", entity_type="individual")
                demo = User(id=ids[1], email=f"{ids[1]}@example.invalid", phone="00000000202",
                    hashed_password="synthetic", full_name="Demo fixture", entity_type="individual",
                    account_kind="showcase_demo", is_active=False)
                other_demo = User(id=ids[2], email=f"{ids[2]}@example.invalid", phone="00000000203",
                    hashed_password="synthetic", full_name="Other demo", entity_type="individual",
                    account_kind="showcase_demo", is_active=False)
                session.add_all([seller, demo, other_demo])
                await session.flush()
                live_id, demo_id = uuid4(), uuid4()
                live = APIToken(id=live_id, user_id=ids[0], marketplace=Marketplace.WILDBERRIES,
                                encrypted_token="synthetic-ciphertext-placeholder")
                fixture = APIToken(id=demo_id, user_id=ids[1], marketplace=Marketplace.WILDBERRIES,
                                   data_origin="synthetic_demo", token_type="demo_fixture", encrypted_token=None,
                                   is_active=False, is_revoked=True)
                session.add_all([live, fixture])
                await session.flush()
                assert live.data_origin == "live" and live.is_valid and not fixture.is_valid

                def installation(user, token, state="ready"):
                    return DemoInstallation(user_id=user, token_id=token, fixture_version="1",
                        fixture_sha256="a"*64, period_from=date(2026,1,1), period_to=date(2026,1,2), state=state)

                for user, token in [(ids[0], live_id), (ids[2], demo_id), (ids[1], live_id)]:
                    with pytest.raises(IntegrityError):
                        async with session.begin_nested():
                            session.add(installation(user, token))
                            await session.flush()

                approved = installation(ids[1], demo_id, "installing")
                session.add(approved)
                await session.flush()
                with pytest.raises(DashboardAccountUnavailableError):
                    await resolve_confirmed_demo_scope(session, ids[1], demo_id)
                approved.state = "ready"
                await session.flush()
                assert not await token_services.get_tokens_by_user_id(session, ids[1])
                assert await token_services.get_token_by_id(session, demo_id) is None
                assert await token_services.get_user_token_count(session, ids[1]) == 0
                assert (await resolve_dashboard_scope(session, ids[0], live_id)).token_ids == (live_id,)
                with pytest.raises(DashboardAccountUnavailableError):
                    await resolve_dashboard_scope(session, ids[0], demo_id)
                with pytest.raises(DashboardAccountUnavailableError):
                    await resolve_dashboard_scope(session, ids[1], live_id)
                with pytest.raises(DashboardAccountUnavailableError):
                    await resolve_confirmed_demo_scope(session, ids[1], live_id)
                with pytest.raises(DashboardAccountUnavailableError):
                    await resolve_confirmed_demo_scope(session, ids[2], demo_id)
                scope = await resolve_confirmed_demo_scope(session, ids[1], demo_id)
                assert scope.token_ids == (demo_id,)
                assert scope.synthetic_demo
                observed_at = datetime(2026, 8, 24, tzinfo=timezone.utc)
                base_report = {"reportId": 752, "dateFrom": "2026-01-01", "dateTo": "2026-01-02",
                               "forPaySum": "100.25"}
                later = base_report | {"reportId": 753, "dateFrom": "2026-01-08", "dateTo": "2026-01-09",
                                       "bankPaymentSum": "0.00", "paymentSchedule": "0.00"}
                assert await save_finance_report_summaries(
                    session, user_id=ids[1], token_id=demo_id, items=[base_report, later],
                    observed_at=observed_at, preserve_unknown_settlement=True,
                ) == 2
                assert await save_finance_report_summaries(
                    session, user_id=ids[0], token_id=live_id,
                    items=[base_report | {"bankPaymentSum": "0.00", "paymentSchedule": "0.00"}],
                    observed_at=observed_at,
                ) == 1
                stored = (await session.execute(select(WbFinanceReportSummary).where(
                    WbFinanceReportSummary.token_id == demo_id, WbFinanceReportSummary.report_id == 752,
                ))).scalar_one()
                assert stored.bank_payment_sum is stored.payment_schedule is None
                assert stored.for_pay_sum == Decimal("100.25")
                demo_finance = await get_finance_reconciliation(
                    session, user_id=ids[1], scope=scope, start_date=date(2026, 1, 1), end_date=date(2026, 1, 9),
                )
                assert demo_finance["summary"]["bank_payment"] is None
                reports = {r["report_id"]: r for r in demo_finance["reports"]}
                assert len(reports) == 2 and reports[752]["for_pay"] == 100.25
                assert reports[752]["bank_payment"] is reports[752]["payment_schedule"] is None
                assert reports[752]["bank_minus_for_pay"] is None
                assert reports[753]["bank_payment"] == reports[753]["payment_schedule"] == 0
                assert reports[753]["bank_minus_for_pay"] == -100.25
                live_finance = await get_finance_reconciliation(
                    session, user_id=ids[0], scope=await resolve_dashboard_scope(session, ids[0], live_id),
                    start_date=date(2026, 1, 1), end_date=date(2026, 1, 9),
                )
                assert len(live_finance["reports"]) == 1 and live_finance["summary"]["bank_payment"] == 0
                assert live_finance["reports"][0]["bank_minus_for_pay"] == -100.25
                assert (await session.scalars(scope.apply(select(APIToken.id), APIToken.id))).all() == [demo_id]
                async with session.begin_nested() as nested:
                    for obj, field, value in [(fixture, "encrypted_token", "synthetic-placeholder"),
                                               (fixture, "is_active", True), (live, "encrypted_token", None)]:
                        with pytest.raises(IntegrityError):
                            async with session.begin_nested():
                                setattr(obj, field, value)
                                await session.flush()
                    await nested.rollback()
            await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
async def test_provision_showcase_without_network(monkeypatch):
    import socket
    from datetime import date

    from services.demo_provisioning import SHOWCASE_EMAIL, SHOWCASE_PHONE, provision_showcase

    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "disposable database required"
    engine = create_async_engine(url)
    args = dict(fixture_version="synthetic-v1", fixture_sha256="a" * 64,
                period_from=date(2026, 1, 1), period_to=date(2026, 1, 2))

    def deny(*args, **kwargs):
        pytest.fail("provisioning attempted a new network connection")

    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                with monkeypatch.context() as no_network:
                    no_network.setattr(socket.socket, "connect", deny)
                    no_network.setattr(socket.socket, "connect_ex", deny)
                    no_network.setattr(socket, "getaddrinfo", deny)
                    with pytest.raises(ValueError):
                        await provision_showcase(session, **(args | {"fixture_sha256": "invalid"}))
                    conflicting = User(
                        email=SHOWCASE_EMAIL, phone=SHOWCASE_PHONE, full_name="Seller fixture",
                        hashed_password="synthetic", entity_type="individual",
                    )
                    session.add(conflicting)
                    await session.flush()
                    with pytest.raises(ValueError, match="already in use"):
                        await provision_showcase(session, **args)
                    assert conflicting.account_kind == "seller" and conflicting.is_active
                    await session.delete(conflicting)
                    await session.flush()

                    installation = await provision_showcase(session, **args)
                    repeated = await provision_showcase(session, **args)
                    assert installation.id == repeated.id and installation.state == "installing"
                    assert installation.installed_at is None
                    with pytest.raises(ValueError, match="explicit replacement"):
                        await provision_showcase(session, **(args | {"fixture_sha256": "b" * 64}))
                    assert installation.fixture_sha256 == args["fixture_sha256"]
                    demo = await session.get(User, installation.user_id)
                    token = await session.get(APIToken, installation.token_id)
                    assert demo.account_kind == "showcase_demo" and not demo.is_active and not demo.is_staff
                    assert token.user_id == demo.id and token.data_origin == "synthetic_demo"
                    assert token.encrypted_token is None and token.external_account_id is None
                    assert token.is_revoked and not token.is_active and not token.is_valid
                    assert not await token_services.get_tokens_by_user_id(session, demo.id)
                    with pytest.raises(DashboardAccountUnavailableError):
                        await resolve_confirmed_demo_scope(session, demo.id, token.id)
            await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
async def test_showcase_http_reads_only_ready_synthetic_scope(monkeypatch):
    from datetime import date, datetime

    from httpx import ASGITransport, AsyncClient
    from jwt import api_jwt as jwt_api
    from sqlalchemy import text

    from app import create_app
    from core import demo_access
    from core.database import Database
    from handlers.dashboard import ads_handler, inventory_handler, main_handler, prices_handler
    from services.demo_provisioning import (
        SHOWCASE_FIXTURE_PERIOD, SHOWCASE_FIXTURE_SHA256, SHOWCASE_FIXTURE_VERSION,
        load_ready_showcase, provision_showcase,
    )
    from utils import jwt as token_utils

    async def check_limit(*args, **kwargs):
        return None

    monkeypatch.setattr(demo_access, "_check_limit", check_limit)
    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test")
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as setup:
            installation = await provision_showcase(
                setup, fixture_version=SHOWCASE_FIXTURE_VERSION,
                fixture_sha256=SHOWCASE_FIXTURE_SHA256,
                period_from=SHOWCASE_FIXTURE_PERIOD[0], period_to=SHOWCASE_FIXTURE_PERIOD[1],
            )
            await setup.commit()
            assert await load_ready_showcase(setup) is None
            demo_user_id = installation.user_id
            try:
                client_options = {"transport": ASGITransport(app=create_app()), "base_url": "http://test"}
                async with AsyncClient(**client_options) as client:
                    unavailable = await client.post("/demo/start")
                    assert unavailable.status_code == 503
                    assert "no-store" in unavailable.headers["cache-control"]

                    installation.state = "ready"
                    installation.fixture_sha256 = "b" * 64
                    await setup.commit()
                    assert await load_ready_showcase(setup) is None
                    assert (await client.post("/demo/start")).status_code == 503

                    installation.fixture_sha256 = SHOWCASE_FIXTURE_SHA256
                    await setup.commit()
                    assert (await load_ready_showcase(setup)).user_id == installation.user_id
                    assert await load_ready_showcase(setup, user_id=uuid4()) is None

                    start = await client.post("/demo/start")
                    assert start.status_code == 200
                    assert start.json()["expires_in"] == 1800
                    headers = {"Authorization": f'Bearer {start.json()["access_token"]}'}

                    async def no_live_sync(*args, **kwargs):
                        pytest.fail("Синтетическое демо не читает состояние живой синхронизации")

                    with monkeypatch.context() as no_live:
                        no_live.setattr(main_handler, "get_user_sync_states", no_live_sync)
                        no_live.setattr(main_handler, "has_active_sync_jobs", no_live_sync)
                        for params in ({}, {"token_id": str(installation.token_id)}):
                            status = await client.get("/dashboard/sync-status", params=params, headers=headers)
                            assert status.status_code == 200 and status.headers["cache-control"] == "no-store"
                            assert status.json()["sync_status"] == {
                                "source": "synthetic_demo", "ready": True, "is_syncing": False,
                            }
                            assert status.json()["meta"]["read_only"] is True
                            assert status.json()["selected_token_id"] == str(installation.token_id)
                        denied = await client.get(
                            "/dashboard/sync-status", params={"token_id": str(uuid4())}, headers=headers,
                        )
                        assert denied.status_code == 403
                        assert (await client.post("/dashboard/sync-status", headers=headers)).status_code == 403

                    route_calls = []

                    async def prices(session, *, user_id, scope, now, history_start):
                        assert user_id == installation.user_id
                        assert scope.token_ids == (installation.token_id,)
                        assert now.date() == date(2026, 11, 22)
                        assert history_start.date() == date(2026, 8, 25)
                        assert await session.scalar(text("SHOW transaction_read_only")) == "on"
                        route_calls.append("prices")
                        return {"products": []}

                    async def statistics(session, user_id, start_date, end_date, scope, *, today):
                        assert user_id == installation.user_id
                        assert scope.token_ids == (installation.token_id,)
                        assert (start_date, end_date) == SHOWCASE_FIXTURE_PERIOD
                        assert today == SHOWCASE_FIXTURE_PERIOD[1]
                        route_calls.append("overview")
                        return {"stats": {}, "base_stats": {}}

                    async def stocks(session, *, user_id, scope, today):
                        assert user_id == installation.user_id
                        assert scope.token_ids == (installation.token_id,)
                        assert scope.synthetic_demo
                        assert today == date(2026, 11, 23)
                        assert await session.scalar(text("SHOW transaction_read_only")) == "on"
                        route_calls.append("stocks")
                        return {"items": []}

                    monkeypatch.setattr(prices_handler, "get_price_monitoring", prices)
                    monkeypatch.setattr(inventory_handler, "get_inventory_replenishment", stocks)
                    monkeypatch.setattr(main_handler, "_calculate_stats", statistics)
                    assert (await client.get("/dashboard/", headers=headers)).json()["meta"]["demo"] is True
                    assert (await client.get("/dashboard/prices/", headers=headers)).json()["meta"]["demo"] is True
                    assert (await client.get(
                        "/dashboard/prices/", params={"token_id": str(uuid4())}, headers=headers,
                    )).status_code == 403
                    stock_result = await client.get("/dashboard/stocks/", headers=headers)
                    assert stock_result.status_code == 200 and stock_result.json()["meta"]["demo"] is True
                    assert stock_result.headers["cache-control"] == "no-store"
                    assert (await client.get(
                        "/dashboard/stocks/", params={"token_id": str(uuid4())}, headers=headers,
                    )).status_code == 403
                    assert route_calls == ["overview", "prices", "stocks"]
                    with monkeypatch.context() as no_live:
                        no_live.setattr(ads_handler, "get_user_sync_states", no_live_sync)
                        for path in ("/dashboard/finance/", "/dashboard/ads/"):
                            for params in ({}, {"token_id": str(installation.token_id)}):
                                result = await client.get(path, params=params, headers=headers)
                                assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
                                payload = result.json()
                                assert payload["status"] == "success" and payload["meta"]["demo"] is True
                                assert payload["meta"]["read_only"] is True
                                if path.endswith("finance/"):
                                    data = payload["data"]
                                    assert payload["selected_token_id"] == str(installation.token_id)
                                    assert data["period_basis"] == "overlapping_reports"
                                    assert (data["start_date"], data["end_date"]) == ("2026-08-25", "2026-11-22")
                                    assert data["summary"]["bank_payment"] is data["summary"]["balance_current"] is None
                                    assert data["summary"]["acceptance"] is None
                                else:
                                    data = payload["data"]
                                    assert data["selected_token_id"] == str(installation.token_id)
                                    assert data["period"] == {"start_date": "2026-08-25", "end_date": "2026-11-22"}
                                    assert data["spend_only"] and data["funnel"]["views"] is None
                            head = await client.head(path, headers=headers)
                            assert head.status_code == 200 and head.content == b""
                            assert head.headers["cache-control"] == "no-store"
                            assert (await client.get(path, params={"token_id": str(uuid4())}, headers=headers)).status_code == 403
                            assert (await client.post(path, headers=headers)).status_code == 403
                            invalid = await client.get(path, params={"start_date": "2026-08-24"}, headers=headers)
                            assert invalid.json()["error"]["code"] == "INVALID_PERIOD"
                    profile = (await client.get("/dashboard/profile/", headers=headers)).json()
                    assert profile["capabilities"] == {"catalog_list": False, "catalog_write": False}
                    assert profile["user"]["permissions"] == []
                    assert "email" not in profile["user"]
                    assert profile["tokens"][0]["id"] == str(installation.token_id)
                    assert (await client.post("/dashboard/expenses/", headers=headers)).status_code == 403

                    claims = token_utils.verify_demo_token(start.json()["access_token"])
                    assert claims is not None
                    assert claims["exp"] - claims["iat"] == 1800

                    class DemoClock(datetime):
                        seconds = claims["exp"] - 1

                        @classmethod
                        def now(cls, tz=None):
                            return datetime.fromtimestamp(cls.seconds, tz=tz)

                    # Change only token time; issue and verify actual signed session tokens.
                    with monkeypatch.context() as clock:
                        clock.setattr(jwt_api, "datetime", DemoClock)
                        clock.setattr(token_utils, "datetime", DemoClock)
                        assert (await client.get("/demo/meta", headers=headers)).status_code == 200
                        DemoClock.seconds += 1
                        expired = await client.get("/demo/meta", headers=headers)
                        assert expired.status_code == 401
                        assert expired.headers["cache-control"] == "no-store"
                        assert expired.json()["error"]["code"] == "DEMO_SESSION_REQUIRED"
                        assert (await client.get("/dashboard/", headers=headers)).status_code == 401
                        assert route_calls == ["overview", "prices", "stocks"]

                        restarted = await client.post("/demo/start")
                        assert restarted.status_code == 200
                        renewed_token = restarted.json()["access_token"]
                        assert renewed_token != start.json()["access_token"]
                        renewed_headers = {"Authorization": f"Bearer {renewed_token}"}
                        assert (await client.get("/demo/meta", headers=renewed_headers)).status_code == 200
                        assert (await client.get("/demo/meta", headers=headers)).status_code == 401

                    installation.state = "failed"
                    await setup.commit()
                    assert (await client.get("/demo/meta", headers=headers)).status_code == 503
                    assert (await client.get("/dashboard/sync-status", headers=headers)).status_code == 503
                    for path in ("/dashboard/finance/", "/dashboard/ads/"):
                        assert (await client.get(path, headers=headers)).status_code == 503
            finally:
                await setup.rollback()
                user = await setup.get(User, demo_user_id)
                if user is not None:
                    await setup.delete(user)
                    await setup.commit()
    finally:
        await engine.dispose()
        if Database._engine is not None:
            await Database._engine.dispose()
            Database._engine = Database._engine_loop = Database._async_session_maker = None


async def _check_parallel_showcase_reads(engine, foreign_token_id, monkeypatch):
    """Проверка 20 независимых сессий на уже импортированной тестовой базе."""
    import asyncio
    import re
    from decimal import Decimal

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import text

    from app import create_app
    from core.database import Database
    from services import auth_rate_limit_service
    from services.demo_provisioning import load_ready_showcase

    paths = (
        "/dashboard/", "/dashboard/unity/", "/dashboard/prices/",
        "/dashboard/stocks/", "/dashboard/finance/", "/dashboard/ads/",
    )
    async with AsyncSession(engine) as session:
        installation = await load_ready_showcase(session)
        assert installation is not None
        token_id = str(installation.token_id)

    async def snapshot():
        # Сравниваем содержимое, а не только число строк; исходные данные не выводятся.
        async with AsyncSession(engine) as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            tables = (await session.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
            ))).scalars().all()
            assert tables
            quote = engine.dialect.identifier_preparer.quote
            result = {}
            for table in tables:
                stmt = text(
                    "SELECT count(*), md5(coalesce(string_agg(md5(to_jsonb(t)::text), "
                    "'' ORDER BY md5(to_jsonb(t)::text)), '')) "
                    f"FROM public.{quote(table)} AS t"
                )
                result[table] = tuple((await session.execute(stmt)).one())
            return result

    app = create_app()
    methods = {"POST", "PUT", "PATCH", "DELETE"}
    mutations = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations if method.upper() in methods
    }
    mutations.update(
        (method, route.path)
        for route in app.routes if hasattr(route, "path")
        for method in (getattr(route, "methods", None) or ()) if method in methods
    )
    assert ("POST", "/demo/start") in mutations
    assert len(mutations) > 1

    def read_payload(response):
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
        payload = response.json()
        assert payload["status"] == "success"
        assert payload["meta"]["demo"] is True
        assert payload["meta"]["read_only"] is True
        assert (payload["meta"]["date_from"], payload["meta"]["date_to"]) == (
            "2026-08-25", "2026-11-22",
        )
        payload["meta"].pop("timestamp", None)
        payload["meta"].pop("request_id", None)
        return payload

    async def session_reads(index):
        # Два loopback-адреса по 10 входов; штатный лимит 12 не отключается.
        ip = "127.0.0.2" if index < 10 else "127.0.0.3"
        transport = ASGITransport(app=app, client=(ip, 10000 + index))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/demo/start")
            payload = read_payload(response)
            assert payload["expires_in"] == 1800
            token = payload["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            results = {}
            for path in paths:
                results[path] = read_payload(await client.get(path, headers=headers))
            denied = await client.get(
                paths[index % len(paths)], headers=headers,
                params={"token_id": str(foreign_token_id)},
            )
            assert denied.status_code == 403
            if index == 0:
                for method, template in sorted(mutations):
                    path = re.sub(r"\{[^}]+\}", str(foreign_token_id), template)
                    response = await client.request(method, path, headers=headers, json={})
                    assert response.status_code == 403, (method, template)
                    assert response.json()["error"]["code"] == "DEMO_READ_ONLY"
            assert not client.cookies
            return token, results

    before = await snapshot()
    # pytest-asyncio создаёт отдельный цикл для каждого теста. Не используем
    # глобальную фабрику сессий или Redis-клиент, оставшиеся от другого цикла.
    monkeypatch.setattr(Database, "_engine", None)
    monkeypatch.setattr(Database, "_engine_loop", None)
    monkeypatch.setattr(Database, "_async_session_maker", None)
    monkeypatch.setattr(auth_rate_limit_service, "_redis", None)
    redis = auth_rate_limit_service._get_redis()
    try:
        await redis.ping()
        # TaskGroup дожидается отмены всех запросов перед закрытием пула.
        async with asyncio.timeout(90):
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(session_reads(index)) for index in range(20)]
        sessions = [task.result() for task in tasks]
        if len({token for token, _ in sessions}) != 20:
            pytest.fail("Демонстрационные сеансы должны иметь разные токены")
        baseline = sessions[0][1]
        assert all(results == baseline for _, results in sessions)
        overview = baseline["/dashboard/"]["stats"]
        economy = baseline["/dashboard/unity/"]["data"]
        prices = baseline["/dashboard/prices/"]["data"]
        stocks = baseline["/dashboard/stocks/"]["data"]
        finance = baseline["/dashboard/finance/"]["data"]
        ads = baseline["/dashboard/ads/"]["data"]
        assert Decimal(str(overview["revenue"]["value"])) == Decimal("12594717.90")
        assert Decimal(str(overview["profit"]["value"])) == Decimal("3452289.08")
        assert Decimal(str(economy["summary"]["profit"])) == Decimal("3452289.08")
        assert len(economy["table"]) == len(prices["products"]) == len(stocks["items"]) == 8
        assert all(row["token_id"] == token_id for row in prices["products"])
        assert stocks["summary"]["stock_units"] == 910
        assert len(finance["reports"]) == finance["summary"]["partial_reports"] == 13
        assert Decimal(str(finance["summary"]["for_pay"])) == Decimal("10902769.52")
        assert finance["summary"]["bank_payment"] is None
        assert ads["spend_only"] and ads["funnel"]["ad_orders"] is None
        assert Decimal(str(ads["conversions"]["expenses"])) == Decimal("213963.57")
        assert len(ads["articles_table"]) == 8 and len(ads["dynamics_chart"]) == 90
        assert await snapshot() == before
    finally:
        try:
            await Database.dispose()
        finally:
            await redis.aclose()


async def _check_policy_periods(session, installation, fixture, monkeypatch):
    """Независимые эталоны из JSON, фактические значения из штатных сервисов БД."""
    import json
    from copy import deepcopy
    from datetime import date, datetime, time, timedelta
    from decimal import Decimal
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from services.dashboard.account_scope import DashboardAccountScope
    from services.dashboard.financial_semantics import calculate_financial_metrics_scoped
    from services.dashboard.inventory_replenishment import get_inventory_replenishment
    from services.dashboard.price_monitoring import get_price_monitoring
    from services.dashboard.semantic_metrics import get_order_totals

    root = Path(__file__).resolve().parents[2]
    with monkeypatch.context() as imports:
        imports.syspath_prepend(str(root / "ops"))
        from data_accuracy_acceptance import evaluate

    policy = json.loads((root / "ops/acceptance/wb_v1_metric_policy.json").read_text())
    assert len(policy["metrics"]) == 21
    assert policy["policy_version"] == "1.0"
    end = date(2026, 11, 22)
    scope = DashboardAccountScope((installation.token_id,), installation.token_id, synthetic_demo=True)
    sku = min(row["demo_nm_id"] for row in fixture["products"])
    snapshot = max((row for row in fixture["price_snapshots"]
                    if row["demo_nm_id"] == sku and row["changed_at"] <= end.isoformat()),
                   key=lambda row: row["changed_at"])
    price = (Decimal(snapshot["price"]) * (100 - Decimal(snapshot["discount_percent"])) / 100).quantize(Decimal("0.01"))
    stock = sum(row["stock_end"] for row in fixture["stock_snapshots"] if row["date"] == end.isoformat())
    rate = Decimal(fixture["demo_seller"]["tax_rate"])
    inventory = await get_inventory_replenishment(
        session, user_id=installation.user_id, scope=scope, today=end + timedelta(days=1),
    )
    tz = ZoneInfo("Europe/Moscow")
    prices = await get_price_monitoring(
        session, user_id=installation.user_id, scope=scope,
        now=datetime.combine(end, time.max, tz),
        history_start=datetime.combine(date(2026, 8, 25), time.min, tz),
    )
    observed_price = next(row["discounted_price"]["min"] for row in prices["products"] if row["nm_id"] == sku)
    periods = []
    # Общая дата окончания нужна для честного сравнения текущих остатков и цены;
    # периоды включают разные версии себестоимости и границы московских суток.
    for start in (date(2026, 8, 25), date(2026, 9, 1), date(2026, 10, 8)):
        rows = [row for row in fixture["daily_product_metrics"]
                if start.isoformat() <= row["date"] <= end.isoformat()]

        def total(key):
            return sum((Decimal(row[key]) for row in rows), Decimal(0))

        revenue = total("net_sales_with_spp")
        without_spp = total("net_sales_without_spp")
        refunds = sum(
            ((Decimal(row["net_sales_with_spp"]) * row["returned_units"] / row["sold_units_net"]).quantize(Decimal("0.01"))
             for row in rows if row["sold_units_net"]), Decimal(0),
        )
        expenses = sum((Decimal(row["amount"]) for row in fixture["seller_expenses"]
                        if start.isoformat() <= row["date"] <= end.isoformat()), Decimal(0))
        tax = revenue * rate
        costs = total("cogs") + total("wb_commission") + total("logistics") + total("storage") + total("advertising_spend") + expenses + tax
        profit = without_spp - costs
        shipped = total("shipped_units")
        expected = {
            "ordered_amount": total("ordered_amount"), "ordered_units": total("ordered_units"),
            "sales_amount": revenue + refunds, "sales_units": shipped, "returns_amount": refunds,
            "revenue": revenue, "wb_commission": total("wb_commission"), "logistics": total("logistics"),
            "paid_storage": total("storage"), "advertising_spend": total("advertising_spend"),
            "cogs": total("cogs"), "seller_expenses": expenses, "taxes": tax, "profit": profit,
            "to_pay": total("payout"), "stock_units": stock, "current_price": price,
            "buyout_rate": Decimal(100), "marginality": profit / without_spp * 100,
            "profitability": profit / costs * 100, "drr": total("advertising_spend") / revenue * 100,
        }
        # В синтетическом наборе каждая продажа имеет одну доставку, а выкуп
        # финансового отчёта — не когортная конверсия заказов.
        orders = await get_order_totals(session, installation.user_id, start, end, scope)
        financial = await calculate_financial_metrics_scoped(
            session, installation.user_id, start, end, scope,
        )
        assert financial.profit_complete
        aggregate = financial.metrics.iloc[0]
        actual = {
            "ordered_amount": orders.amount, "ordered_units": orders.count,
            "sales_amount": Decimal(str(aggregate["sales_with_spp"])) + Decimal(str(aggregate["returns_amount"])),
            "sales_units": aggregate["sales_quantity"], "returns_amount": aggregate["returns_amount"],
            "revenue": aggregate["sales_with_spp"], "wb_commission": aggregate["ppvz_sales_commission"],
            "logistics": aggregate["delivery_rub"], "paid_storage": aggregate["storage_fee"],
            "advertising_spend": aggregate["advertising_cost"], "cogs": aggregate["product_cost"],
            "seller_expenses": aggregate["other_expenses"], "taxes": aggregate["tax"],
            "profit": aggregate["profit"], "to_pay": aggregate["ppvz_for_pay"],
            "stock_units": inventory["summary"]["stock_units"], "current_price": observed_price,
            "buyout_rate": aggregate["buyout_percent"], "marginality": aggregate["margin"],
            "profitability": aggregate["roi"], "drr": aggregate["drr"],
        }
        assert expected.keys() == actual.keys() == policy["metrics"].keys()
        periods.append({
            "label": start.isoformat(), "start_date": start.isoformat(), "end_date": end.isoformat(),
            "metrics": [{"metric": key, "source": "Синтетический набор и штатный сервис",
                         "expected": str(value), "actual": str(actual[key])}
                        for key, value in expected.items()],
        })
    data = {"dataset_id": "synthetic-policy-v1", "seller_alias": "DEMO", "periods": periods}
    report = evaluate(data, policy)
    assert report["required_observation_count"] == 63
    assert report["counts"] == {"pass": 63, "fail": 0, "missing": 0, "skipped": 0}, report["results"]
    missing = deepcopy(data)
    missing["periods"][0]["metrics"].pop()
    assert evaluate(missing, policy)["counts"]["missing"] == 1
    wrong = deepcopy(data)
    wrong["periods"][0]["metrics"][0]["actual"] = str(Decimal(wrong["periods"][0]["metrics"][0]["expected"]) + 1)
    assert evaluate(wrong, policy)["counts"]["fail"] == 1


def _demo_broker_tasks(celery_app, tasks, inspect, tmp_path):
    """Run the same contracts through a real broker and independent test worker."""
    import subprocess
    import sys
    from time import monotonic, sleep
    from urllib.parse import urlsplit

    from redis import Redis

    broker = urlsplit(config.CELERY_BROKER_URL)
    queue = celery_app.conf.task_default_queue
    prefix = celery_app.conf.broker_transport_options["global_keyprefix"]
    assert broker.scheme == "redis" and broker.hostname == "127.0.0.1" and broker.port
    assert config.CELERY_RESULT_BACKEND == config.CELERY_BROKER_URL
    assert queue == "wb-insight.ci-demo" and prefix == "wb-insight:ci-demo:"
    assert not celery_app.conf.task_always_eager and not celery_app.conf.mail_delivery_enabled
    redis = Redis.from_url(config.CELERY_BROKER_URL)
    assert redis.ping() and redis.llen(prefix + queue) == 0

    # Restrict the isolated worker to its two fixture services. Business functions,
    # SQL sessions and broker transport are real; an external adapter call fails.
    program = r"""
import os
import sys
from urllib.parse import urlsplit

ports = {int(os.environ["DB_PORT"]), urlsplit(os.environ["REDIS_URL"]).port}

def audit(event, args):
    if event not in {"socket.connect", "socket.getaddrinfo"}:
        return
    address = args[1] if event == "socket.connect" else args[:2]
    if not isinstance(address, tuple) or len(address) < 2 or (
        address[0] != "127.0.0.1" or int(address[1]) not in ports
    ):
        print("DEMO_TEST_EGRESS", file=sys.stderr, flush=True)
        raise RuntimeError("only disposable PostgreSQL and Redis are available")

sys.addaudithook(audit)
from celery_app import celery_app
from sync import router

def forbidden_adapter(*args, **kwargs):
    print("DEMO_TEST_ADAPTER", file=sys.stderr, flush=True)
    raise RuntimeError("synthetic accounts must not reach a marketplace adapter")

router.get_marketplace_adapter = forbidden_adapter
celery_app.worker_main(["worker", "-P", "solo", "-c", "1",
                        "-n", "wb-demo-ci@local", "-l", "INFO",
                        "--without-gossip", "--without-mingle"])
"""
    log = tmp_path / "demo-redis-worker.log"
    sent = []
    with log.open("wb") as stream:
        worker = subprocess.Popen([sys.executable, "-c", program], stdout=stream, stderr=subprocess.STDOUT)
        try:
            until = monotonic() + 15
            while "wb-demo-ci@local ready" not in log.read_text(errors="replace"):
                if worker.poll() is not None or monotonic() >= until:
                    pytest.fail("the isolated Celery worker did not become ready")
                sleep(0.1)
            for _ in range(2):
                for task in tasks:
                    result = task.apply_async(queue=queue)
                    sent.append((task.name, result.id))
                    result.get(timeout=15, propagate=True)
                    assert result.successful()
                    result.forget()
                inspect()
        finally:
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()
    logs = log.read_text(errors="replace")
    assert "DEMO_TEST_EGRESS" not in logs and "DEMO_TEST_ADAPTER" not in logs
    assert len(sent) == 6 and redis.llen(prefix + queue) == 0
    for name, result_id in sent:
        marker = f"Task {name}[{result_id}]"
        assert logs.count(marker + " received") == 1
        assert logs.count(marker + " succeeded") == 1
        assert marker + " retry" not in logs


@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
def test_demo_only_stays_idle_through_registered_celery_tasks(monkeypatch, tmp_path):
    import asyncio
    from datetime import date

    from celery_app import celery_app
    from core.database_celery import SessionLocal, engine
    from models.sync_job_model import SyncJob
    from models.user_sync_state_model import UserSyncState
    from services.demo_provisioning import provision_showcase
    from services.sync_job_service import create_sync_job
    from sync import router
    from tasks.processors import job_processor
    from tasks.schedulers import create_state_scheduler, state_scheduler

    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "disposable database required"
    outbound = []

    def unexpected_adapter(*args, **kwargs):
        outbound.append("marketplace")
        pytest.fail("an isolated showcase must not reach an external marketplace adapter")

    monkeypatch.setattr(router, "get_marketplace_adapter", unexpected_adapter)

    async def seed():
        async with SessionLocal.begin() as session:
            installation = await provision_showcase(
                session, fixture_version="test-worker-entry", fixture_sha256="d" * 64,
                period_from=date(2026, 1, 1), period_to=date(2026, 1, 2),
            )
            # The ordinary explicit sync request with this showcase's own token is rejected.
            assert not await create_sync_job(session, installation.user_id, installation.token_id, "orders")
            return installation.user_id, installation.token_id

    async def inspect(user_id, token_id):
        async with SessionLocal() as session:
            assert await session.scalar(select(UserSyncState.id).where(UserSyncState.user_id == user_id)) is None
            assert await session.scalar(select(SyncJob.id).where(SyncJob.user_id == user_id)) is None
            token = await session.get(APIToken, token_id)
            assert token is not None and not token.is_valid

    async def cleanup(user_id):
        try:
            async with SessionLocal.begin() as session:
                await session.delete(await session.get(User, user_id))
        finally:
            await engine.dispose()

    user_id, token_id = asyncio.run(seed())
    try:
        tasks = (create_state_scheduler.schedule_sync, state_scheduler.schedule_sync, job_processor.run_worker)
        if os.getenv("WB_TEST_DEMO_BROKER") == "1":
            _demo_broker_tasks(celery_app, tasks, lambda: asyncio.run(inspect(user_id, token_id)), tmp_path)
        else:
            for _ in range(2):
                for task in tasks:
                    result = celery_app.tasks[task.name].apply(throw=True)
                    assert result.successful()
                asyncio.run(inspect(user_id, token_id))
        assert outbound == []
    finally:
        asyncio.run(cleanup(user_id))


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
async def test_demo_job_isolation_preserves_ordinary_seller_trial(monkeypatch):
    from datetime import date, datetime, timedelta, timezone
    from decimal import Decimal
    from types import SimpleNamespace

    from sqlalchemy import func

    from handlers.dashboard import biling_handler
    from models.payments_model import PaymentProvider
    from models.subscription_model import Subscription, SubscriptionStatus
    from models.sync_job_model import SyncJob
    from models.tariffs_model import TariffLimit, TariffPlan
    from models.user_sync_state_model import UserSyncState
    from services.demo_provisioning import provision_showcase
    from services.mail_campaign_service import campaign_audience
    from services.mail_service import queue_transactional_email
    from services.payment_service import create_or_get_payment, create_payment, is_payment_user_active
    from services.sync_job_service import create_sync_job
    from services.sync_onboarding_service import bootstrap_token_sync
    from services.token_services import DEMO_SYNC_FORBIDDEN, SyncCredentialRejected
    from sync import router
    from tasks.processors import job_processor
    from tasks.schedulers import create_state_scheduler, state_scheduler

    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "disposable database required"
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint") as session:
                now = datetime.now(timezone.utc)
                demo = await provision_showcase(
                    session, fixture_version="test-only", fixture_sha256="c" * 64,
                    period_from=date(2026, 1, 1), period_to=date(2026, 1, 2),
                )
                demo_account = await session.get(User, demo.user_id)
                demo_token = await session.get(APIToken, demo.token_id)
                seller = User(email=f"{uuid4()}@example.invalid", phone="00000000401",
                    hashed_password="synthetic", full_name="Seller fixture", entity_type="individual", is_active=True)
                tariff = TariffPlan(code="test-trial-250", name="Trial fixture", description="Synthetic")
                session.add_all([seller, tariff])
                await session.flush()
                seller_token = APIToken(user_id=seller.id, marketplace=Marketplace.WILDBERRIES,
                    data_origin="live", encrypted_token="synthetic-stand-placeholder",
                    expires_at=now + timedelta(days=6))
                session.add_all([
                    seller_token,
                    TariffLimit(tariff_id=tariff.id, limit_type="wb_accounts", limit_value=1),
                    TariffLimit(tariff_id=tariff.id, limit_type="sync_frequency_hours", limit_value=1),
                ])
                for account in [seller, demo_account]:
                    session.add(Subscription(user_id=account.id, tariff_id=tariff.id,
                        status=SubscriptionStatus.DEMO, current_period_start=now - timedelta(days=1),
                        current_period_end=now + timedelta(days=6)))
                await session.flush()

                assert await bootstrap_token_sync(session, demo.user_id, demo.token_id) == (0, 0)
                assert not await create_sync_job(session, seller.id, demo.token_id, "orders")
                assert not await create_sync_job(session, demo.user_id, seller_token.id, "orders")

                async def get_session():
                    # Run the actual bootstrap with the disposable transaction.
                    return AsyncSession(bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint")

                await session.commit()
                monkeypatch.setattr(create_state_scheduler, "get_session", get_session)
                await create_state_scheduler.ensure_states_exist()
                assert await state_scheduler.function_sheduler(session) > 0

                async def count(model, owner):
                    return await session.scalar(select(func.count()).select_from(model).where(model.user_id == owner))

                assert await count(UserSyncState, demo.user_id) == await count(SyncJob, demo.user_id) == 0
                assert await count(UserSyncState, seller.id) > 0
                assert await count(SyncJob, seller.id) > 0

                calls = []

                class AdapterSpy:
                    async def sync_entity(self, _session, job, token):
                        assert job.user_id == seller.id and token.id == seller_token.id
                        calls.append("ordinary_seller")

                monkeypatch.setattr(router, "get_marketplace_adapter", lambda *_: AdapterSpy())
                legacy = SyncJob(user_id=demo.user_id, token_id=demo.token_id, entity="sales",
                    payload={}, available_at=now - timedelta(minutes=10))
                stale = SyncJob(user_id=demo.user_id, token_id=demo.token_id, entity="orders",
                    status="processing", payload={}, attempt_count=1,
                    lease_expires_at=now - timedelta(minutes=10))
                session.add_all([legacy, stale])
                await session.flush()
                with pytest.raises(SyncCredentialRejected, match=DEMO_SYNC_FORBIDDEN):
                    await router.call_marketplace_api(session, legacy, demo_token)
                with pytest.raises(SyncCredentialRejected, match=DEMO_SYNC_FORBIDDEN):
                    await job_processor.process_job(session, legacy)
                assert calls == []

                await session.commit()
                await job_processor.worker_loop(session, limit=1)
                assert calls == ["ordinary_seller"]
                assert legacy.status == stale.status == "failed"
                assert legacy.error == stale.error == DEMO_SYNC_FORBIDDEN
                assert legacy.attempt_count == 0 and stale.attempt_count == 1
                assert await count(UserSyncState, demo.user_id) == 0

                audience = await campaign_audience(session, {"verified_only": False})
                assert demo.user_id not in {account.id for account in audience}
                with pytest.raises(ValueError, match="не получает почту"):
                    await queue_transactional_email(session, user=demo_account, template_code="verify_email")
                def unexpected_provider(*args, **kwargs):
                    pytest.fail("demo owner must not reach Sber adapter")

                monkeypatch.setattr(biling_handler, "_sber_client", unexpected_provider)
                stored_payment = SimpleNamespace(
                    provider=PaymentProvider.SBER, user_id=demo.user_id,
                    external_payment_id="synthetic-stand-order", mode="test",
                )
                with pytest.raises(ValueError, match="Платежи недоступны"):
                    await biling_handler._confirm_sber_payment(session, stored_payment, event_type="fixture")
                with pytest.raises(ValueError, match="Платежи недоступны"):
                    await create_payment(
                        session, user_id=demo.user_id, tariff_id=tariff.id,
                        amount=Decimal("1"), provider=PaymentProvider.FAKE,
                    )
                assert not await is_payment_user_active(session, demo.user_id)
                assert await is_payment_user_active(session, seller.id)

                # A normal seller can start a payment on the migrated schema,
                # before calling an acquiring provider.
                payment = await create_payment(
                    session, user_id=seller.id, tariff_id=tariff.id,
                    amount=Decimal("1"), provider=PaymentProvider.FAKE,
                )
                assert payment.updated_at is not None
                assert payment.updated_at == payment.created_at

                params = dict(user_id=seller.id, tariff_id=tariff.id, amount=Decimal("1"),
                              provider=PaymentProvider.SBER, idempotency_key="test-attempt")
                pending, created = await create_or_get_payment(session, **params)
                replayed, created_again = await create_or_get_payment(session, **params)
                assert created and not created_again and replayed.id == pending.id
                assert pending.updated_at is not None
                assert pending.updated_at == pending.created_at
            await transaction.rollback()
    finally:
        await engine.dispose()


def test_demo_import_refuses_every_nonlocal_or_production_target():
    from sqlalchemy.engine import URL
    from services.demo.fact_import import require_test_target

    local = URL.create("postgresql+asyncpg", host="127.0.0.1", database="wb_fixture_test")
    require_test_target(local, "test")
    for url, mode in (
        (local, "production"),
        (local.set(database="work"), "test"),
        (local.set(host="192.0.2.1"), "test"),
        (local.set(query={"host": "other.invalid"}), "test"),
    ):
        with pytest.raises(ValueError, match="локальная PostgreSQL"):
            require_test_target(url, mode)


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
async def test_fact_import_is_atomic_concurrent_and_idempotent(monkeypatch):
    import asyncio
    from datetime import date, datetime, timedelta, timezone
    from decimal import Decimal
    from hashlib import sha256
    import json
    from pathlib import Path
    import sys

    from sqlalchemy import delete, func, update

    from models.demo_installation import DemoStockDaily
    from models.manual_expense import ManualExpense
    from models.monthly_revenue_plan import MonthlyRevenuePlan
    from models.product_cost_price_model import ProductCostPrice
    from handlers.dashboard import ads_handler
    from models.wb_advertising_stats import WbAdvertisingStats
    from models.wb_finance_summary import WbFinanceReportSummary
    from models.wb_operational import WbOrder
    from models.wb_price import WbPriceChange, WbPriceCurrent
    from models.wb_product import WbProduct
    from models.wb_report import WbRealizationReport
    from models.wb_sales_funnel import WbSalesFunnelDaily
    from models.wb_stock import WbStock
    from services.cost_price_service import calculate_unit_economy, upsert_cost_prices
    from services.dashboard.account_scope import DashboardAccountScope
    from services.dashboard.finance_reconciliation import get_finance_reconciliation
    from services.dashboard.financial_semantics import calculate_financial_metrics_scoped
    from services.dashboard.inventory_replenishment import get_inventory_replenishment
    from services.dashboard.price_monitoring import get_price_monitoring
    from services.dashboard.monthly_plan_service import get_monthly_plan_summary
    from services.demo import fact_import
    from services.demo.fact_projection import project_catalog, project_fixture, project_prices, project_stock_history, project_monthly_plans, project_seller_expenses, project_weekly_summaries, project_advertising_spend, project_product_funnel, demo_financial_expectations
    from services.manual_expense_service import get_manual_expense_totals, list_manual_expenses
    from services.demo_provisioning import SHOWCASE_EMAIL, SHOWCASE_FIXTURE_SHA256, load_ready_showcase

    url = make_url(config.database_url(async_mode=True))
    fact_import.require_test_target(url, "test")
    path = Path(__file__).resolve().parents[2] / "fixtures/demo/wb_insight_demo_fixture_2026.json"
    raw = path.read_bytes()
    assert sha256(raw).hexdigest() == SHOWCASE_FIXTURE_SHA256
    fixture = json.loads(raw)
    days = project_fixture(fixture)
    catalog, costs = project_catalog(fixture)
    prices = project_prices(fixture)
    stock = project_stock_history(fixture)
    plans = project_monthly_plans(fixture)
    expenses = project_seller_expenses(fixture)
    weekly = project_weekly_summaries(fixture)
    advertising = project_advertising_spend(fixture)
    funnel = project_product_funnel(fixture)
    financial = demo_financial_expectations(fixture)
    window = datetime(2026, 10, 9, tzinfo=timezone.utc)
    old_at = datetime(2026, 8, 24, 21, tzinfo=timezone.utc)
    new_at = datetime(2026, 10, 7, 21, tzinfo=timezone.utc)
    result = {"orders": 6089, "sales": 5743, "reports": 1214,
              "products": 8, "cost_versions": 16, "current_costs": 8,
              "current_prices": 8, "price_changes": 8, "stock_history": 720, "current_stock": 8, "monthly_plans": 4, "seller_expenses": 9, "weekly_summaries": 13, "advertising_spend": 720, "product_funnel": 720}
    no_rows = dict.fromkeys(result, 0)
    live_user_id = uuid4()
    other_demo_id = uuid4()
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            seller = User(id=live_user_id, email=f"{live_user_id}@example.invalid", phone="00000000663",
                          hashed_password="synthetic", full_name="Тест продавца", entity_type="individual")
            session.add(seller)
            await session.flush()
            live_token = APIToken(user_id=live_user_id, marketplace=Marketplace.WILDBERRIES,
                                  encrypted_token="synthetic-ciphertext-placeholder")
            session.add(live_token)
            await session.flush()
            live_token_id = live_token.id
            first = days[0].orders[0]
            session.add(WbOrder(**first, user_id=live_user_id, token_id=live_token_id))
            session.add(WbSalesFunnelDaily(user_id=live_user_id, token_id=live_token_id,
                nm_id=funnel[0]["nm_id"], date=funnel[0]["date"], open_count=777,
                order_count=15, order_sum=Decimal("98.76"), buyout_count=3))
            session.add(WbAdvertisingStats(user_id=live_user_id, token_id=live_token_id,
                campaign_id=advertising[0]["campaign_id"], nm_id=advertising[0]["nm_id"],
                date=advertising[0]["date"], amount=Decimal("98.76"), views=19, orders_amount=Decimal("987.65")))
            first_report = next(r for day in days for r in day.reports)
            session.add(WbRealizationReport(**first_report, user_id=live_user_id, token_id=live_token_id,
                                            realization_report_id=407))
            sample = costs[0]
            session.add(WbProduct(nm_id=sample["nm_id"], title="Чужой товар",
                                  user_id=live_user_id, token_id=live_token_id))
            await upsert_cost_prices(session, live_user_id, [sample | {"cost_price": Decimal("99.50")}])

            await fact_import.save_price_snapshot(
                session, user_id=live_user_id, token_id=live_token_id,
                items=[prices[0][1][0] | {"vendorCode": "FOREIGN-SYNTHETIC"}], observed_at=old_at,
            )

            other = User(id=other_demo_id, email=f"{other_demo_id}@example.invalid", phone="00000000664",
                         hashed_password="synthetic", full_name="Другая демоустановка", entity_type="individual",
                         account_kind="showcase_demo", is_active=False)
            session.add(other)
            await session.flush()
            other_token = APIToken(user_id=other.id, marketplace=Marketplace.WILDBERRIES,
                                   data_origin="synthetic_demo", token_type="demo_fixture",
                                   is_active=False, is_revoked=True)
            session.add(other_token)
            await session.flush()
            installation = DemoInstallation(user_id=other.id, token_id=other_token.id,
                fixture_version="other", fixture_sha256="b" * 64, period_from=date(2026, 8, 25),
                period_to=date(2026, 11, 22), state="installing")
            session.add(installation)
            await session.flush()
            other_installation_id = installation.id
            sample_day = stock[0]
            other_key = (other_installation_id, sample_day["snapshot_date"], sample_day["nm_id"])
            session.add(DemoStockDaily(installation_id=other_installation_id, **(sample_day | {"stock_end": 999})))

            await fact_import.save_stocks(session, live_user_id, live_token_id, [{
                "nmId": sample_day["nm_id"], "chrtId": 1, "warehouseId": 1, "warehouseName": "Чужой склад",
                "quantity": 1001, "inWayToClient": 4,
            }])

            await fact_import.upsert_monthly_revenue_plan(
                session, user_id=live_user_id, token_id=live_token_id,
                month=date(2026, 8, 15), revenue_target=Decimal("101.17"), commit=False,
            )

            session.add(ManualExpense(
                user_id=live_user_id, token_id=live_token_id, **(expenses[0] | {"amount": Decimal("99.50")}),
            ))

        write_table = fact_import._write_table

        async def fail_after_orders(session, model, key, projected, user_id, token_id):
            if model is not WbOrder:
                raise RuntimeError("искусственный отказ после записи заказов")
            return await write_table(session, model, key, projected, user_id, token_id)

        args = {"app_env": "test", "days": days, "catalog": catalog, "costs": costs, "prices": prices, "stock": stock, "plans": plans, "expenses": expenses, "weekly": weekly, "advertising": advertising, "funnel": funnel, "financial": financial}
        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "_write_table", fail_after_orders)
            with pytest.raises(RuntimeError, match="искусственный отказ"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbOrder)
                                        .where(WbOrder.user_id != live_user_id)) == 0

        writer = fact_import.upsert_cost_prices

        async def fail_after_costs(session, user_id, rows):
            await writer(session, user_id, rows)
            raise RuntimeError("искусственный отказ после записи себестоимости")

        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "upsert_cost_prices", fail_after_costs)
            with pytest.raises(RuntimeError, match="после записи себестоимости"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbProduct)
                                        .where(WbProduct.user_id != live_user_id)) == 0
            assert await session.scalar(select(func.count()).select_from(ProductCostPrice)
                                        .where(ProductCostPrice.user_id != live_user_id)) == 0

        price_writer = fact_import.save_price_snapshot

        async def fail_after_prices(session, **kwargs):
            result = await price_writer(session, **kwargs)
            if kwargs["observed_at"] == new_at:
                raise RuntimeError("искусственный отказ после записи истории цен")
            return result

        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "save_price_snapshot", fail_after_prices)
            with pytest.raises(RuntimeError, match="после записи истории цен"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbPriceCurrent)) == 1
            assert await session.scalar(select(func.count()).select_from(WbPriceChange)) == 0

        stock_writer = fact_import._write_stock_history

        async def fail_after_stock(session, *args):
            assert await stock_writer(session, *args) == 720
            raise RuntimeError("искусственный отказ после записи остатков")

        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "_write_stock_history", fail_after_stock)
            with pytest.raises(RuntimeError, match="после записи остатков"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(DemoStockDaily)) == 1

        writer = fact_import.save_stocks

        async def fail_after_current_stock(session, *args, **kwargs):
            await writer(session, *args, **kwargs)
            raise RuntimeError("искусственный отказ после записи текущих остатков")

        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "save_stocks", fail_after_current_stock)
            with pytest.raises(RuntimeError, match="после записи текущих остатков"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(DemoStockDaily)) == 1
            assert await session.scalar(select(func.count()).select_from(WbStock)) == 1

        monthly_writer = fact_import.upsert_monthly_revenue_plan

        async def fail_after_monthly_plan(session, **kwargs):
            await monthly_writer(session, **kwargs)
            raise RuntimeError("искусственный отказ после записи месячного плана")

        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "upsert_monthly_revenue_plan", fail_after_monthly_plan)
            with pytest.raises(RuntimeError, match="после записи месячного плана"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(MonthlyRevenuePlan)) == 1
            assert await session.scalar(select(func.count()).select_from(WbStock)) == 1

        expense_writer = fact_import._write_seller_expenses

        async def fail_after_expenses(session, *args):
            assert await expense_writer(session, *args) == 9
            raise RuntimeError("искусственный отказ после записи расходов")

        with monkeypatch.context() as inject:
            inject.setattr(fact_import, "_write_seller_expenses", fail_after_expenses)
            with pytest.raises(RuntimeError, match="после записи расходов"):
                await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(ManualExpense)) == 1
            assert await session.scalar(select(func.count()).select_from(MonthlyRevenuePlan)) == 1

        bad_week = weekly[0] | {"for_pay_sum": weekly[0]["for_pay_sum"] + Decimal("0.01")}
        with pytest.raises(ValueError, match="Недельная сводка не сходится"):
            await fact_import.import_test_facts(url, **(args | {"weekly": (bad_week, *weekly[1:])}))
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbFinanceReportSummary)) == 0

        bad_ad = advertising[0] | {"amount": Decimal("-0.01")}
        with pytest.raises(ValueError, match="расходы демо-рекламы"):
            await fact_import.import_test_facts(url, **(args | {"advertising": (bad_ad, *advertising[1:])}))
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbAdvertisingStats)) == 1

        bad_funnel = funnel[0] | {"cart_count": -1}
        with pytest.raises(ValueError, match="воронка карточек демо"):
            await fact_import.import_test_facts(url, **(args | {"funnel": (bad_funnel, *funnel[1:])}))
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbSalesFunnelDaily)) == 1

        rate, expected = financial
        bad_financial = (rate, expected | {"profit": expected["profit"] + Decimal("0.01")})
        with pytest.raises(ValueError, match="Финансовая сверка демо не сошлась: profit"):
            await fact_import.import_test_facts(url, **(args | {"financial": bad_financial}))
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(User.id).where(User.email == SHOWCASE_EMAIL)) is None
            assert await session.scalar(select(func.count()).select_from(WbSalesFunnelDaily)) == 1

        outcomes = await asyncio.gather(
            fact_import.import_test_facts(url, **args),
            fact_import.import_test_facts(url, **args),
        )
        assert sorted(outcomes, key=lambda row: row["orders"]) == [no_rows, result]
        assert await fact_import.import_test_facts(url, **args) == no_rows

        # Exact old import shape: same IDs and monetary columns, old links absent.
        model = WbRealizationReport
        weekly_fields = {"net_sales_with_spp": model.retail_amount, "payout": model.ppvz_for_pay,
                         "logistics": model.delivery_rub, "storage": model.storage_fee,
                         "wb_commission": model.ppvz_sales_commission}
        async def read_demo_finance_rows(session, token_id):
            stmt = select(model.id, model.rrd_id, model.rr_dt, model.realization_report_id,
                          *weekly_fields.values()).where(model.token_id == token_id).order_by(model.rrd_id)
            return (await session.execute(stmt)).all()

        async with AsyncSession(engine) as session, session.begin():
            demo_id = await session.scalar(select(DemoInstallation.token_id).join(User, User.id == DemoInstallation.user_id).where(User.email == SHOWCASE_EMAIL))
            fresh = await read_demo_finance_rows(session, demo_id)
            assert len(fresh) == 1214
            by_period = {}
            for _, _, day, report_id, *money in fresh:
                year, week, _ = day.isocalendar()
                assert report_id == 2_010_000_000 + year * 100 + week
                totals = by_period.setdefault(f"{year}-W{week:02d}", dict.fromkeys(weekly_fields, Decimal(0)))
                for field, value in zip(weekly_fields, money, strict=True):
                    totals[field] += value
            assert by_period == {row["period"]: {k: Decimal(row[k]) for k in weekly_fields}
                                 for row in fixture["weekly_finance"]}
            finance_user = await session.scalar(select(DemoInstallation.user_id).where(DemoInstallation.token_id == demo_id))
            finance_args = dict(user_id=finance_user, scope=DashboardAccountScope((demo_id, live_token_id), synthetic_demo=True),
                                start_date=date(2026, 8, 24), end_date=date(2026, 11, 22))
            payload = await get_finance_reconciliation(session, **finance_args)
            assert payload["summary"]["partial_reports"] == 13
            assert payload["summary"]["matched_reports"] == payload["summary"]["mismatch_reports"] == 0
            assert payload["summary"]["not_synced_reports"] == 0
            assert payload["summary"]["bank_payment"] is payload["summary"]["for_withdraw"] is None
            assert payload["summary"]["acceptance"] is None
            assert Decimal(str(payload["summary"]["for_pay"])) == Decimal("10902769.52")
            assert sum(r["detail"]["row_count"] for r in payload["reports"]) == 1214
            assert all(r["reconciliation_status"] == "partial" and r["bank_payment"] is r["payment_schedule"] is None
                       and r["deduction"] is r["penalty"] is r["avg_sale_percent"] is None
                       and set(r["discrepancies"]) == {"retail_amount", "for_pay", "delivery", "storage", "commission"}
                       and all(delta == 0 for delta in r["discrepancies"].values()) for r in payload["reports"])
            assert (payload["reports"][-1]["date_from"], payload["reports"][-1]["date_to"]) == ("2026-08-25", "2026-08-30")
            report_keys = {w["report_id"]: w for w in weekly}
            stored_summaries = (await session.execute(select(WbFinanceReportSummary).where(
                WbFinanceReportSummary.token_id == demo_id
            ))).scalars().all()
            assert len(stored_summaries) == 13 and all(
                all(getattr(row, field) == value for field, value in report_keys[row.report_id].items())
                for row in stored_summaries
            )
            p = await session.begin_nested()
            try:
                stored_summaries[0].demo_wb_commission_sum += Decimal("0.10")
                await session.flush()
                disturbed = await get_finance_reconciliation(session, **finance_args)
                assert disturbed["summary"]["mismatch_reports"] == 1
                assert disturbed["summary"]["partial_reports"] == 12
            finally:
                await p.rollback()
            await session.execute(update(model).where(model.token_id == demo_id).values(realization_report_id=None))
            conflicting = fresh[-1].id
            await session.execute(update(model).where(model.id == conflicting).values(realization_report_id=123))

        with pytest.raises(ValueError, match="недельная связь демодетализации отличается"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            late = await read_demo_finance_rows(session, demo_id)
            assert sum(row.realization_report_id is None for row in late) == 1213
            assert late[-1].realization_report_id == 123
            await session.execute(update(model).where(model.id == conflicting).values(realization_report_id=None))
        assert await fact_import.import_test_facts(url, **args) == no_rows
        async with AsyncSession(engine) as session:
            assert await read_demo_finance_rows(session, demo_id) == fresh
            assert await session.scalar(select(model.realization_report_id).where(model.token_id == live_token_id)) == 407

        # Старый seed создавал профиль с 20%. CLI исправляет только закреплённый демопрофиль.
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(update(User).where(User.email == SHOWCASE_EMAIL).values(tax_rate=0.20))
            await session.execute(update(User).where(User.id == live_user_id).values(tax_rate=0.17))

        # Fresh process proves the offline tool does not depend on imports from web/tests.
        root = path.parents[2]
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "ops.seed_demo", "--apply-test", "--fixture", str(path),
            "--expected-sha", SHOWCASE_FIXTURE_SHA256, cwd=root,
            env={**os.environ, "PYTHONPATH": str(root / "backend"), "APP_ENV": "test", "ALLOW_DEMO_SEED": "true"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(child.communicate(), timeout=20)
        assert child.returncode == 0, stderr.decode()
        assert json.loads(stdout)["inserted_rows"] == no_rows
        assert json.loads(stdout)["financial_readback"] == "verified"

        # Готовность включается только в одноразовой базе, после штатного seed.
        async with AsyncSession(engine) as session, session.begin():
            installation = await session.scalar(select(DemoInstallation).join(
                User, User.id == DemoInstallation.user_id,
            ).where(User.email == SHOWCASE_EMAIL))
            assert installation.state == "installing"
            installation.state = "ready"
            installation_id = installation.id
        try:
            with monkeypatch.context() as isolated:
                await _check_parallel_showcase_reads(engine, live_token_id, isolated)
        finally:
            async with AsyncSession(engine) as session, session.begin():
                installation = await session.get(DemoInstallation, installation_id)
                installation.state = "installing"

        async with AsyncSession(engine) as session, session.begin():
            installation = await session.scalar(select(DemoInstallation).join(User, User.id == DemoInstallation.user_id).where(User.email == SHOWCASE_EMAIL))
            assert installation.state == "installing"
            assert (await session.get(User, installation.user_id)).tax_rate == 0.06
            assert (await session.get(User, live_user_id)).tax_rate == 0.17
            await _check_policy_periods(session, installation, fixture, monkeypatch)
            actual_history = (await session.execute(select(
                DemoStockDaily.snapshot_date, DemoStockDaily.nm_id, DemoStockDaily.stock_end,
            ).where(DemoStockDaily.installation_id == installation.id))).all()
            assert len(actual_history) == 720
            assert {(d, n): q for d, n, q in actual_history} == {
                (r["snapshot_date"], r["nm_id"]): r["stock_end"] for r in stock
            }
            assert sum(q for d, _, q in actual_history if d == date(2026, 11, 22)) == 910
            assert (await session.get(DemoStockDaily, other_key)).stock_end == 999
            current = (await session.execute(select(WbStock).where(
                WbStock.token_id == installation.token_id
            ))).scalars().all()
            assert len(current) == 8
            latest = {n: q for d, n, q in actual_history if d == date(2026, 11, 22)}
            assert {row.nm_id: row.quantity for row in current} == latest
            assert all(row.warehouse_name == "Демо — склад" and row.user_id == installation.user_id
                       and row.in_way_to_client is row.in_way_from_client is None for row in current)
            inventory = await get_inventory_replenishment(
                session, user_id=installation.user_id, today=date(2026, 11, 23),
                scope=DashboardAccountScope((installation.token_id, live_token_id), synthetic_demo=True),
            )
            assert inventory["summary"]["products"] == 8 and inventory["summary"]["stock_units"] == 910
            assert inventory["summary"]["in_way_to_client"] is inventory["summary"]["in_way_from_client"] is None
            assert {r["nm_id"]: r["stock_units"] for r in inventory["items"]} == latest
            assert all(r["in_way_to_client"] is r["in_way_from_client"] is None for r in inventory["items"])
            live = await get_inventory_replenishment(
                session, user_id=live_user_id, today=date(2026, 11, 23),
                scope=DashboardAccountScope((live_token_id,)),
            )
            assert live["summary"]["stock_units"] == 1001
            assert live["summary"]["in_way_to_client"] == 4 and live["summary"]["in_way_from_client"] == 0
            stock_key = (installation.id, sample_day["snapshot_date"], sample_day["nm_id"])
            async with session.begin_nested():
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(DemoStockDaily(installation_id=installation.id, **sample_day))
                        await session.flush()
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(DemoStockDaily(
                            installation_id=uuid4(), **sample_day,
                        ))
                        await session.flush()
            stock_row = await session.get(DemoStockDaily, stock_key)
            stock_row.stock_end += 1
            current_stock_id = current[0].id
            assert await load_ready_showcase(session) is None
            demo_token = await session.get(APIToken, installation.token_id)
            assert demo_token.encrypted_token is None and not demo_token.is_valid
            demo_token_id = demo_token.id
            funnel_rows = (await session.execute(select(WbSalesFunnelDaily).where(
                WbSalesFunnelDaily.token_id == demo_token_id
            ))).scalars().all()
            assert len(funnel_rows) == 720
            projected_funnel = {(r["date"], r["nm_id"]): r for r in funnel}
            assert all(all(getattr(row, field) == value for field, value in projected_funnel[(row.date, row.nm_id)].items())
                       for row in funnel_rows)
            assert sum(r.open_count for r in funnel_rows) == 1220688
            assert sum(r.cart_count for r in funnel_rows) == 15371
            assert sum(r.order_count for r in funnel_rows) == 6089
            assert sum(r.order_sum for r in funnel_rows) == Decimal(fixture["summary"]["ordered_amount"])
            live_funnel = await session.scalar(select(WbSalesFunnelDaily).where(WbSalesFunnelDaily.token_id == live_token_id))
            assert (live_funnel.open_count, live_funnel.order_count, live_funnel.order_sum, live_funnel.buyout_count) == (
                777, 15, Decimal("98.76"), 3)
            demo_plans = (await session.execute(select(MonthlyRevenuePlan).where(
                MonthlyRevenuePlan.token_id == demo_token_id
            ))).scalars().all()
            assert len(demo_plans) == 4
            assert {r.month: r.revenue_target for r in demo_plans} == {r["month"]: r["revenue_target"] for r in plans}
            for plan in plans:
                summary = await get_monthly_plan_summary(
                    session, installation.user_id, plan["month"].replace(day=15), DashboardAccountScope((demo_token_id,)),
                )
                assert summary.complete and Decimal(str(summary.revenue_target)) == plan["revenue_target"]
            foreign_plan = await get_monthly_plan_summary(
                session, live_user_id, date(2026, 8, 15), DashboardAccountScope((live_token_id,)),
            )
            assert foreign_plan.complete and Decimal(str(foreign_plan.revenue_target)) == Decimal("101.17")
            unconfigured = await get_monthly_plan_summary(
                session, installation.user_id, date(2026, 12, 1), DashboardAccountScope((demo_token_id,)),
            )
            assert not unconfigured.complete and unconfigured.revenue_target is None
            corrupted_plan = demo_plans[0]
            plan_id, plan_value = corrupted_plan.id, corrupted_plan.revenue_target
            corrupted_plan.revenue_target += Decimal("1.00")
            assert await session.scalar(select(func.count()).select_from(WbOrder)
                                        .where(WbOrder.token_id == live_token_id)) == 1
            live_order = await session.scalar(select(WbOrder).where(WbOrder.token_id == live_token_id))
            assert live_order.srid == first["srid"] and live_order.price_with_disc == first["price_with_disc"]
            assert await session.scalar(select(WbProduct.title).where(
                WbProduct.token_id == live_token_id, WbProduct.nm_id == sample["nm_id"]
            )) == "Чужой товар"
            assert await session.scalar(select(ProductCostPrice.cost_price).where(
                ProductCostPrice.user_id == live_user_id, ProductCostPrice.nm_id == sample["nm_id"]
            )) == Decimal("99.50")
            assert await session.scalar(select(func.count()).select_from(WbProduct)
                                        .where(WbProduct.token_id == demo_token_id)) == 8
            start = date.fromisoformat(fixture["manifest"]["date_from"])
            end = date.fromisoformat(fixture["manifest"]["date_to"])
            expense_scope = DashboardAccountScope((demo_token_id, live_token_id))
            expense_rows = await list_manual_expenses(session, installation.user_id, start, end, expense_scope)
            assert len(expense_rows) == 9 and all(
                row.token_id == demo_token_id and row.nm_id is row.description is None for row in expense_rows
            )
            assert {(row.date, row.category, row.amount, row.currency) for row in expense_rows} == {
                (r["date"], r["category"], r["amount"], r["currency"]) for r in expenses
            }
            total, by_sku = await get_manual_expense_totals(session, installation.user_id, start, end, expense_scope)
            assert Decimal(str(total)) == Decimal(fixture["summary"]["seller_expenses"]) == Decimal("56700.00")
            assert by_sku == {}
            other_total, _ = await get_manual_expense_totals(
                session, live_user_id, start, end, DashboardAccountScope((live_token_id,)),
            )
            assert Decimal(str(other_total)) == Decimal("99.50")
            demo_ads = (await session.execute(select(WbAdvertisingStats).where(
                WbAdvertisingStats.token_id == demo_token_id
            ))).scalars().all()
            assert len(demo_ads) == 720 and all(
                row.orders_amount is row.views is row.clicks is row.orders is None for row in demo_ads
            )
            assert {(r.campaign_id, r.nm_id, r.date): r.amount for r in demo_ads} == {
                (r["campaign_id"], r["nm_id"], r["date"]): r["amount"] for r in advertising
            }
            assert sum(r.amount for r in demo_ads) == Decimal("213963.57")

            from types import SimpleNamespace
            from handlers.dashboard import finance_handler
            from services.dashboard import account_scope

            async def stand_scope(session, user_id, token_id):
                assert user_id == live_user_id
                return DashboardAccountScope((live_token_id,))

            async def no_demo_sync(*args, **kwargs):
                pytest.fail("Демо не должно читать состояние живой синхронизации")

            demo_request = SimpleNamespace(state=SimpleNamespace(
                user={"sub": str(installation.user_id)}, demo_installation=installation,
            ))
            with monkeypatch.context() as inject:
                inject.setattr(account_scope, "resolve_dashboard_scope", stand_scope)
                finance_demo = await finance_handler.finance_reconciliation(demo_request, session, None, None, None)
                assert finance_demo["meta"]["demo"] and finance_demo["selected_token_id"] == str(demo_token_id)
                finance_data = finance_demo["data"]
                assert finance_data["period_basis"] == "overlapping_reports"
                assert finance_data["summary"]["partial_reports"] == 13
                assert finance_data["summary"]["for_pay"] == 10902769.52
                assert finance_data["summary"]["bank_payment"] is finance_data["summary"]["balance_current"] is None
                assert all(row["token_id"] == str(demo_token_id) for row in finance_data["reports"])
                first_week = (await finance_handler.finance_reconciliation(demo_request, session, start, start, None))["data"]
                assert len(first_week["reports"]) == 1
                assert first_week["reports"][0]["date_to"] == "2026-08-30"
                with inject.context() as demo_only:
                    demo_only.setattr(ads_handler, "get_user_sync_states", no_demo_sync)
                    ads_response = await ads_handler.get_advertising_stats(demo_request, session, None, None, None)
                assert ads_response["meta"]["demo"]
                ads_demo = ads_response["data"]
                assert ads_demo["selected_token_id"] == str(demo_token_id)
                assert ads_demo["period"] == {"start_date": start.isoformat(), "end_date": end.isoformat()}
                assert ads_demo["spend_only"] and ads_demo["conversions"]["expenses"] == 213963.57
                assert len(ads_demo["dynamics_chart"]) == 90
                assert all(r["views"] is r["clicks"] is r["orders_amount"] is None for r in ads_demo["dynamics_chart"])
                assert ads_demo["conversions"]["drr"] is ads_demo["funnel"]["ad_orders_amount"] is None
                assert all(r["views"] is r["ad_orders_amount"] is None for r in ads_demo["articles_table"])
                live_request = SimpleNamespace(state=SimpleNamespace(user={"sub": str(live_user_id)}))
                ads_live_response = await ads_handler.get_advertising_stats(live_request, session, start, end, None)
                assert "demo" not in ads_live_response["meta"]
                ads_live = ads_live_response["data"]
                assert "spend_only" not in ads_live and ads_live["funnel"]["views"] == 19
                assert ads_live["funnel"]["ad_orders_amount"] == 987.65 and ads_live["conversions"]["expenses"] == 98.76

            # Используем ставку, сохранённую реальным CLI, без ручной подстановки.
            ads_probe = await session.begin_nested()
            try:
                with_ads = await calculate_financial_metrics_scoped(session, installation.user_id, start, end, expense_scope)
                aggregate = with_ads.metrics.iloc[0]
                assert Decimal(str(aggregate["advertising_cost"])) == Decimal("213963.57")
                assert Decimal(str(aggregate["tax"])) == Decimal("755683.07")
                assert Decimal(str(aggregate["profit"])) == Decimal("3452289.08")
                assert Decimal(str(aggregate["profit"])) - Decimal(fixture["summary"]["profit_after_seller_expenses"]) == Decimal("0.06")
                assert Decimal(fixture["summary"]["tax"]) - Decimal(str(aggregate["tax"])) == Decimal("0.06")
                await session.execute(delete(WbAdvertisingStats).where(WbAdvertisingStats.token_id == demo_token_id))
                without_ads = await calculate_financial_metrics_scoped(session, installation.user_id, start, end, expense_scope)
                assert Decimal(str(without_ads.metrics.iloc[0]["profit"])) - Decimal(str(aggregate["profit"])) == Decimal("213963.57")
            finally:
                await ads_probe.rollback()
            pnl = await calculate_financial_metrics_scoped(session, installation.user_id, start, end, expense_scope)
            assert pnl.profit_complete and pnl.metrics.iloc[0]["other_expenses"] == 56700
            assert (pnl.metrics.iloc[1:]["other_expenses"] == 0).all()
            nested = await session.begin_nested()
            try:
                await session.execute(delete(ManualExpense).where(ManualExpense.token_id == demo_token_id))
                without_expenses = await calculate_financial_metrics_scoped(
                    session, installation.user_id, start, end, expense_scope,
                )
                delta = Decimal(str(without_expenses.metrics.iloc[0]["profit"])) - Decimal(str(pnl.metrics.iloc[0]["profit"]))
                assert delta == Decimal("56700.00")
            finally:
                await nested.rollback()
            affected_expense = expense_rows[0]
            expense_id, expense_amount = affected_expense.id, affected_expense.amount
            affected_expense.amount += Decimal("1.00")
            metrics = await calculate_unit_economy(session, installation.user_id, start, end)
            assert Decimal(str(metrics["total_cost"])) == Decimal(fixture["summary"]["cogs"])
            for cost in costs:
                d, nm_id = cost["effective_from"], cost["nm_id"]
                daily = next(row for row in fixture["daily_product_metrics"]
                             if row["date"] == d.isoformat() and row["demo_nm_id"] == nm_id)
                metrics = await calculate_unit_economy(session, installation.user_id, d, d, nm_id)
                assert Decimal(str((metrics or {}).get("total_cost", 0))) == Decimal(daily["cogs"])
            demo_user_id = installation.user_id
            foreign = await session.scalar(select(WbPriceCurrent).where(WbPriceCurrent.token_id == live_token_id))
            assert (foreign.vendor_code, foreign.observed_at, foreign.discount) == ("FOREIGN-SYNTHETIC", old_at, 15)
            scope = DashboardAccountScope((demo_token_id, live_token_id))
            report = await get_price_monitoring(session, user_id=demo_user_id, scope=scope, now=window)
            assert report["summary"]["products"] == report["summary"]["changes_30d"] == 8
            old_report = await get_price_monitoring(
                session, user_id=demo_user_id, scope=scope,
                now=datetime(2026, 11, 22, tzinfo=timezone.utc),
            )
            assert old_report["summary"]["products"] == 8 and old_report["recent_changes"] == []
            demo_period = await get_price_monitoring(
                session, user_id=demo_user_id, scope=scope,
                now=datetime(2026, 11, 22, 23, 59, tzinfo=prices[0][0].tzinfo), history_start=old_at,
            )
            assert demo_period["history_window_days"] == 90
            assert demo_period["summary"]["changes_30d"] == 0
            assert demo_period["recent_changes"] == report["recent_changes"]
            earlier = await get_price_monitoring(
                session, user_id=demo_user_id, scope=scope, now=new_at - timedelta(seconds=1),
                history_start=old_at,
            )
            assert earlier["products"] == earlier["recent_changes"] == []
            assert {r["token_id"] for r in report["products"]} == {str(demo_token_id)}
            expected_changes = {r["demo_nm_id"]: Decimal(r["price"]) for r in fixture["products"]}
            for item in report["recent_changes"]:
                base = expected_changes[item["nm_id"]]
                assert item["size_id"] == 1 and item["club_discounted_price"] is None
                assert (item["previous_discount"], item["discount"]) == (15, 18)
                assert Decimal(str(item["previous_discounted_price"])) == base * Decimal("0.85")
                assert Decimal(str(item["discounted_price"])) == base * Decimal("0.82")
                assert datetime.fromisoformat(item["changed_at"]) == new_at
            dated = (await session.execute(select(WbPriceChange).where(WbPriceChange.token_id == demo_token_id))).scalars().all()
            assert len(dated) == 8 and all(row.previous_observed_at == old_at for row in dated)
            damaged_price = dated[0].id
        with pytest.raises(ValueError, match="история демо-остатков отличается"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            damaged_stock = await session.get(DemoStockDaily, stock_key)
            assert damaged_stock.stock_end == sample_day["stock_end"] + 1
            damaged_stock.stock_end = sample_day["stock_end"]
        with pytest.raises(ValueError, match="месячные демо-планы отличаются"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            damaged_plan = await session.get(MonthlyRevenuePlan, plan_id)
            assert damaged_plan.revenue_target == plan_value + Decimal("1.00")
            damaged_plan.revenue_target = plan_value
        with pytest.raises(ValueError, match="Существующие факты отличаются"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            damaged_expense = await session.get(ManualExpense, expense_id)
            assert damaged_expense.amount == expense_amount + Decimal("1.00")
            damaged_expense.amount = expense_amount
            (await session.get(WbStock, current_stock_id)).in_way_from_client = 0
        with pytest.raises(ValueError, match="Текущие демо-остатки отличаются"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            damaged_current = await session.get(WbStock, current_stock_id)
            assert damaged_current.in_way_from_client == 0
            damaged_current.in_way_from_client = None
            (await session.get(WbPriceChange, damaged_price)).previous_observed_at = None
        with pytest.raises(ValueError, match="история демо-цен отличается"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            damaged = await session.get(WbPriceChange, damaged_price)
            assert damaged.previous_observed_at is None
            damaged.previous_observed_at = old_at
            await session.execute(update(ProductCostPrice).where(
                ProductCostPrice.user_id == demo_user_id, ProductCostPrice.nm_id == sample["nm_id"]
            ).values(cost_price=Decimal("0")))
        with pytest.raises(ValueError, match="себестоимость отличается"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session, session.begin():
            cost_row = await session.scalar(select(ProductCostPrice).where(
                ProductCostPrice.user_id == demo_user_id, ProductCostPrice.nm_id == sample["nm_id"]
            ))
            assert cost_row.cost_price == 0
            cost_row.cost_price = next(
                row["cost_price"] for row in costs
                if row["nm_id"] == cost_row.nm_id and row["effective_from"] == cost_row.effective_from
            )
            await session.execute(update(WbOrder).where(WbOrder.token_id == demo_token_id, WbOrder.srid == first["srid"])
                                  .values(price_with_disc=first["price_with_disc"] + 1))
        with pytest.raises(ValueError, match="отличаются"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            changed = await session.scalar(select(WbOrder.price_with_disc).where(
                WbOrder.token_id == demo_token_id, WbOrder.srid == first["srid"]
            ))
            assert changed == first["price_with_disc"] + 1
        async with AsyncSession(engine) as session, session.begin():
            order = await session.scalar(select(WbOrder).where(
                WbOrder.token_id == demo_token_id, WbOrder.srid == first["srid"],
            ))
            order.price_with_disc = first["price_with_disc"]
            await session.execute(delete(WbPriceChange).where(WbPriceChange.id == damaged_price))
        with pytest.raises(ValueError, match="история демо-цен отличается"):
            await fact_import.import_test_facts(url, **args)
        async with AsyncSession(engine) as session:
            assert await session.scalar(select(func.count()).select_from(WbPriceChange)) == 7
    finally:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(delete(User).where(
                (User.id.in_([live_user_id, other_demo_id])) | (User.email == SHOWCASE_EMAIL)
            ))
            assert await session.scalar(select(func.count()).select_from(DemoStockDaily)) == 0
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("WB_TEST_DEMO_POSTGRES") != "1", reason="isolated migrated PostgreSQL required")
async def test_marketplace_account_identity_preserves_facts_and_rejects_ambiguous_binding():
    from models.tokens_model import MarketplaceAccount
    from models.wb_product import WbProduct

    url = make_url(config.database_url(async_mode=True))
    assert url.host == "127.0.0.1" and url.database.endswith("_test"), "disposable database required"
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as session:
                owner, other, demo_user = uuid4(), uuid4(), uuid4()
                for n, user_id in enumerate((owner, other, demo_user), 1):
                    session.add(User(
                        id=user_id, email=f"{user_id}@example.invalid", phone=f"0000000080{n}",
                        hashed_password="synthetic", full_name="Fixture", entity_type="individual",
                        account_kind="showcase_demo" if user_id == demo_user else "seller",
                    ))
                await session.flush()

                sid = str(uuid4())
                old, new, foreign, ozon, demo_id = (uuid4() for _ in range(5))
                for token_id, user_id, marketplace in (
                    (old, owner, Marketplace.WILDBERRIES), (new, owner, Marketplace.WILDBERRIES),
                    (foreign, other, Marketplace.WILDBERRIES), (ozon, owner, Marketplace.OZON),
                ):
                    session.add(APIToken(
                        id=token_id, user_id=user_id, marketplace=marketplace,
                        external_account_id=sid, encrypted_token="synthetic",
                    ))
                session.add(APIToken(
                    id=demo_id, user_id=demo_user, marketplace=Marketplace.WILDBERRIES,
                    data_origin="synthetic_demo", token_type="demo_fixture",
                    is_active=False, is_revoked=True,
                ))
                await session.flush()
                session.add(WbProduct(token_id=old, user_id=owner, nm_id=99000123, title="История"))
                await session.flush()

                bind = token_services.bind_verified_wb_account
                err = token_services.MarketplaceAccountBindingError

                async def reject(user_id, token_id, proof, code, **kwargs):
                    with pytest.raises(err) as exc:
                        await bind(session, user_id, token_id, verified_seller_id=proof, **kwargs)
                    assert exc.value.code == code

                await reject(owner, old, "bad-proof", "ACCOUNT_ID_UNVERIFIED")
                account = await bind(session, owner, old, verified_seller_id=sid)
                account_id = account.id
                assert (await bind(session, owner, old, verified_seller_id=sid)).id == account_id
                await reject(owner, new, sid, "ACCOUNT_SELECTION_REQUIRED")
                await reject(owner, new, str(uuid4()), "ACCOUNT_MISMATCH", account_id=account_id)
                await reject(other, foreign, sid, "ACCOUNT_MISMATCH", account_id=account_id)
                await reject(owner, foreign, sid, "CREDENTIAL_UNAVAILABLE", account_id=account_id)
                await reject(owner, ozon, sid, "CREDENTIAL_UNAVAILABLE", account_id=account_id)
                await reject(demo_user, demo_id, sid, "CREDENTIAL_UNAVAILABLE", account_id=account_id)
                assert [await session.scalar(
                    select(APIToken.marketplace_account_id).where(APIToken.id == x)
                ) for x in (new, foreign, ozon, demo_id)] == [None] * 4

                for wrong_token in (foreign, ozon, demo_id):
                    candidate = await session.get(APIToken, wrong_token)
                    with pytest.raises(IntegrityError):
                        async with session.begin_nested():
                            candidate.marketplace_account_id = account_id
                            await session.flush()

                assert (await bind(session, owner, new, verified_seller_id=sid, account_id=account_id)).id == account_id
                prior = await session.get(APIToken, old)
                prior.is_active = False
                prior.is_revoked = True
                await session.flush()
                await reject(owner, old, sid, "CREDENTIAL_UNAVAILABLE", account_id=account_id)
                assert (await session.get(MarketplaceAccount, account_id)).external_account_id == sid
                assert (await session.scalar(select(WbProduct).where(WbProduct.token_id == old))).title == "История"
                assert (await session.get(APIToken, new)).marketplace_account_id == account_id

                # Удаление нового ключа без старых фактов не удаляет постоянный кабинет.
                await token_services.delete_token(session, await session.get(APIToken, new))
                assert (await session.scalar(select(MarketplaceAccount.id))) == account_id
            await transaction.rollback()
    finally:
        await engine.dispose()
