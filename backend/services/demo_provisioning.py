"""Prepare an isolated showcase account; no public or external service calls."""
import re
from datetime import date
from secrets import token_urlsafe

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
