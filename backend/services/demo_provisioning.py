"""Prepare an isolated showcase account; no public or external service calls."""
import re
from datetime import date
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.demo_installation import DemoInstallation
from models.tokens_model import APIToken, Marketplace
from models.users_model import User
from services.user_service import get_user_by_email
from utils.hashed_password import hash_password

SHOWCASE_EMAIL = "showcase@wb-insight.invalid"
SHOWCASE_PHONE = "00000000000"


async def provision_showcase(
    session: AsyncSession, *, fixture_version: str, fixture_sha256: str,
    period_from: date, period_to: date,
) -> DemoInstallation:
    """Prepare the single inactive showcase; the caller owns the commit.

    Identical retries return the existing installation. A different fixture
    requires an explicit replacement flow and never rewrites an installation.
    """
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", fixture_version):
        raise ValueError("Invalid showcase fixture version")
    if not re.fullmatch(r"[a-f0-9]{64}", fixture_sha256) or period_from > period_to:
        raise ValueError("Invalid showcase fixture checksum or period")

    async with session.begin_nested():
        account = await get_user_by_email(session, SHOWCASE_EMAIL)
        if account is not None:
            if account.account_kind != "showcase_demo" or account.phone != SHOWCASE_PHONE:
                raise ValueError("Reserved showcase identity is already in use")
            existing = await session.scalar(
                select(DemoInstallation).where(DemoInstallation.user_id == account.id)
            )
            if existing is not None and (
                existing.fixture_version, existing.fixture_sha256, existing.period_from, existing.period_to
            ) == (fixture_version, fixture_sha256, period_from, period_to):
                return existing
            raise ValueError("Existing showcase requires an explicit replacement")

        account = User(
            email=SHOWCASE_EMAIL, phone=SHOWCASE_PHONE, full_name="Демо WB Insight",
            entity_type="individual", account_kind="showcase_demo",
            hashed_password=hash_password(token_urlsafe(32)), is_active=False, is_staff=False,
        )
        session.add(account)
        await session.flush()
        token = APIToken(
            user_id=account.id, marketplace=Marketplace.WILDBERRIES,
            data_origin="synthetic_demo", token_type="demo_fixture", label="Демонстрационные данные",
            is_active=False, is_revoked=True, encrypted_token=None,
        )
        session.add(token)
        await session.flush()
        installation = DemoInstallation(
            user_id=account.id, token_id=token.id, fixture_version=fixture_version,
            fixture_sha256=fixture_sha256, period_from=period_from, period_to=period_to, state="installing",
        )
        session.add(installation)
        await session.flush()
        return installation

# Канонический набор DATA-01 из плана #244. Импортёр #251 выставляет ready
# только после сверки фактов; маршруты чтения не запускают и не чинят импорт.
SHOWCASE_FIXTURE_VERSION = "1.0"
SHOWCASE_FIXTURE_SHA256 = "16e4a5464fccc13704431c511d579deef614fddee2ab6fc9c55f4bd8228a5958"
SHOWCASE_FIXTURE_PERIOD = (date(2026, 8, 25), date(2026, 11, 22))


async def load_ready_showcase(
    session: AsyncSession, *, user_id: UUID | None = None,
) -> DemoInstallation | None:
    """Находит только готовую, сверенную синтетическую витрину."""
    query = (
        select(DemoInstallation)
        .join(User, User.id == DemoInstallation.user_id)
        .join(APIToken, APIToken.id == DemoInstallation.token_id)
        .where(
            User.email == SHOWCASE_EMAIL,
            User.phone == SHOWCASE_PHONE,
            User.account_kind == "showcase_demo",
            User.is_active.is_(False),
            User.is_staff.is_(False),
            APIToken.user_id == User.id,
            APIToken.marketplace == Marketplace.WILDBERRIES,
            APIToken.data_origin == "synthetic_demo",
            APIToken.is_active.is_(False),
            APIToken.is_revoked.is_(True),
            APIToken.encrypted_token.is_(None),
            DemoInstallation.state == "ready",
            DemoInstallation.fixture_version == SHOWCASE_FIXTURE_VERSION,
            DemoInstallation.fixture_sha256 == SHOWCASE_FIXTURE_SHA256,
            DemoInstallation.period_from == SHOWCASE_FIXTURE_PERIOD[0],
            DemoInstallation.period_to == SHOWCASE_FIXTURE_PERIOD[1],
        )
    )
    if user_id is not None:
        query = query.where(User.id == user_id)
    return await session.scalar(query)
