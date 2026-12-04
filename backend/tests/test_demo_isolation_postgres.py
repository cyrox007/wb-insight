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
    from datetime import date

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
