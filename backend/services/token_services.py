from datetime import datetime, timezone
from typing import Optional, Sequence
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from integrations.wildberries.token_metadata import (
    WBTokenValidationError,
    decode_wb_token,
    validate_analytics_permissions,
    validate_cloud_service_token,
)
from integrations.wildberries.token_validation import validate_wb_token_live
from models.tokens_model import APIToken, Marketplace, MarketplaceAccount
from models.users_model import User
from settings import config
from utils.token_crypto import (
    TokenDecryptionError,
    decrypt_token_with_legacy_status,
    encrypt_token,
)


async def get_user_token_count(session: AsyncSession, user_id: UUID) -> int:
    """Возвращает количество подключений маркетплейсов пользователя."""
    result = await session.execute(
        select(APIToken).where(APIToken.user_id == user_id, APIToken.data_origin == 'live')
    )
    return len(result.scalars().all())


async def insert_token(
    session: AsyncSession,
    user_id: UUID,
    raw_token: str,
    marketplace_code: str = "wb",
    label: str = "Токен для аналитики",
) -> APIToken:
    """Проверяет учётные данные Wildberries и сохраняет зашифрованный секрет кабинета."""
    normalized_marketplace = marketplace_code.strip().lower()
    if normalized_marketplace not in {"wb", "wildberries"}:
        raise WBTokenValidationError(
            "MARKETPLACE_NOT_SUPPORTED",
            "Подключение этого маркетплейса пока не поддерживается",
        )

    metadata = decode_wb_token(raw_token)
    validate_cloud_service_token(
        metadata,
        service_id=config.WB_SERVICE_ID,
        service_secret_configured=bool(config.WB_SERVICE_SECRET),
    )
    validate_analytics_permissions(metadata)
    await validate_wb_token_live(
        raw_token,
        metadata,
        service_secret=config.WB_SERVICE_SECRET,
    )

    token = APIToken(
        user_id=user_id,
        marketplace=Marketplace.WILDBERRIES,
        token_type=metadata.token_type,
        external_account_id=metadata.seller_id,
        encrypted_token=encrypt_token(raw_token, str(user_id)),
        label=label,
        issued_at=datetime.now(timezone.utc),
        expires_at=metadata.expires_at,
    )
    session.add(token)
    await session.flush()
    return token


async def check_stored_wb_token(
    session: AsyncSession,
    user_id: UUID,
    token: APIToken,
) -> dict:
    """Повторно проверяет сохранённое подключение Wildberries через API."""

    if getattr(token, "data_origin", "live") == "synthetic_demo" or token.encrypted_token is None:
        raise WBTokenValidationError(
            "TOKEN_NOT_FOUND", "Подключение Wildberries не найдено", status_code=404
        )

    if token.marketplace != Marketplace.WILDBERRIES:
        raise WBTokenValidationError(
            "MARKETPLACE_NOT_SUPPORTED",
            "Проверка этого маркетплейса пока не поддерживается",
        )

    try:
        raw_token, used_legacy_encryption = decrypt_token_with_legacy_status(
            token.encrypted_token,
            str(user_id),
        )
    except TokenDecryptionError as exc:
        raise WBTokenValidationError(
            "WB_TOKEN_STORAGE_UNREADABLE",
            (
                "Сохранённый токен нельзя прочитать. "
                "Удалите это подключение и добавьте новый токен Wildberries."
            ),
            status_code=409,
        ) from exc

    persistent_invalid_codes = {
        "WB_TOKEN_REJECTED",
        "WB_TOKEN_EXPIRED",
        "WB_TOKEN_PERMISSIONS_MISSING",
        "WB_TOKEN_MUST_BE_READ_ONLY",
        "WB_PERSONAL_TOKEN_NOT_ALLOWED",
        "WB_TEST_TOKEN_NOT_SUPPORTED",
        "WB_SERVICE_TOKEN_MISMATCH",
        "WB_TOKEN_UNSUPPORTED_TYPE",
        "WB_TOKEN_MALFORMED",
    }

    try:
        metadata = decode_wb_token(raw_token)
        validate_cloud_service_token(
            metadata,
            service_id=config.WB_SERVICE_ID,
            service_secret_configured=bool(config.WB_SERVICE_SECRET),
        )
        validate_analytics_permissions(metadata)
        await validate_wb_token_live(
            raw_token,
            metadata,
            service_secret=config.WB_SERVICE_SECRET,
        )
    except WBTokenValidationError as exc:
        if exc.code not in persistent_invalid_codes:
            raise

        token.is_active = False
        token.is_revoked = exc.code == "WB_TOKEN_REJECTED"
        if used_legacy_encryption:
            token.encrypted_token = encrypt_token(raw_token, str(user_id))
        await session.flush()
        connection_status = "inactive"
        if exc.code == "WB_TOKEN_REJECTED":
            connection_status = "revoked"
        if exc.code == "WB_TOKEN_EXPIRED":
            connection_status = "expired"

        result = {
            "valid": False,
            "connection_status": connection_status,
            "code": exc.code,
            "message": str(exc),
        }
        del raw_token
        return result

    token.token_type = metadata.token_type
    token.external_account_id = metadata.seller_id
    token.expires_at = metadata.expires_at
    token.is_active = True
    token.is_revoked = False
    if used_legacy_encryption:
        token.encrypted_token = encrypt_token(raw_token, str(user_id))
    await session.flush()

    result = {
        "valid": True,
        "connection_status": "active",
        "code": None,
        "message": "Подключение Wildberries активно и подтверждено через API.",
    }
    del raw_token
    return result


async def get_tokens_by_user_id(
    session: AsyncSession,
    user_id: UUID,
) -> Sequence[APIToken]:
    """Возвращает подключения маркетплейсов пользователя."""
    result = await session.execute(
        select(APIToken).where(APIToken.user_id == user_id, APIToken.data_origin == 'live')
    )
    return result.scalars().all()


async def get_token_by_id(
    session: AsyncSession,
    token_id: UUID,
) -> Optional[APIToken]:
    """Возвращает подключение маркетплейса по идентификатору."""
    result = await session.execute(
        select(APIToken).where(APIToken.id == token_id, APIToken.data_origin == 'live')
    )
    return result.scalar_one_or_none()


async def delete_token(session: AsyncSession, token: APIToken) -> None:
    """Удаляет подключение маркетплейса, не скрывая ошибки транзакции."""
    await session.delete(token)
    await session.flush()

DEMO_SYNC_FORBIDDEN = "DEMO_SYNC_FORBIDDEN"
SYNC_CREDENTIAL_UNAVAILABLE = "SYNC_CREDENTIAL_UNAVAILABLE"


class SyncCredentialRejected(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


async def sync_credential_rejection(
    session: AsyncSession, user_id: UUID, token_id: UUID,
    *, marketplace: Marketplace = Marketplace.WILDBERRIES,
) -> str | None:
    """Проверяет кабинет до доступа к секрету и постановки внешней задачи."""
    current = datetime.now(timezone.utc)
    candidate = await session.execute(
        select(
            User.account_kind,
            APIToken.data_origin,
            and_(
                User.is_active.is_(True),
                APIToken.user_id == User.id,
                APIToken.marketplace == marketplace,
                APIToken.is_active.is_(True),
                APIToken.is_revoked.is_(False),
                APIToken.encrypted_token.is_not(None),
                or_(APIToken.expires_at.is_(None), APIToken.expires_at > current),
            ).label("eligible"),
        )
        .select_from(User)
        .outerjoin(APIToken, APIToken.id == token_id)
        .where(User.id == user_id)
    )
    row = candidate.one_or_none()
    if row is None:
        return SYNC_CREDENTIAL_UNAVAILABLE
    account_kind, origin, eligible = row
    if account_kind == "showcase_demo" or origin == "synthetic_demo":
        return DEMO_SYNC_FORBIDDEN
    if account_kind != "seller" or origin != "live" or not eligible:
        return SYNC_CREDENTIAL_UNAVAILABLE
    return None


class MarketplaceAccountBindingError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


async def bind_verified_wb_account(
    session: AsyncSession, user_id: UUID, token_id: UUID, *,
    verified_seller_id: str, account_id: UUID | None = None,
) -> MarketplaceAccount:
    """Внутренний шаг: ID получен сервером от WB для именно этого ключа.

    Не вызывать из HTTP с данными формы, JWT или APIToken.external_account_id.
    Не вызывает WB, не переносит факты и не фиксирует транзакцию.
    Для повторного подключения нужен выбранный ID существующего кабинета.
    """
    try:
        if not isinstance(verified_seller_id, str):
            raise ValueError
        external_id = str(UUID(verified_seller_id))
        if UUID(external_id).int == 0:
            raise ValueError
    except ValueError:
        raise MarketplaceAccountBindingError(
            "ACCOUNT_ID_UNVERIFIED", "Идентификатор кабинета Wildberries не подтверждён"
        ) from None

    # Операции привязки одного владельца сериализуются, даже если его новый
    # кабинет ещё не существует. Затем блокируем только его собственный ключ.
    owner = await session.scalar(select(User.id).where(User.id == user_id).with_for_update())
    token = await session.scalar(
        select(APIToken).where(APIToken.id == token_id, APIToken.user_id == user_id)
        .with_for_update().execution_options(populate_existing=True)
    ) if owner is not None else None
    if token is None or await sync_credential_rejection(session, user_id, token_id):
        raise MarketplaceAccountBindingError(
            "CREDENTIAL_UNAVAILABLE", "Подключение Wildberries недоступно"
        )

    if token.marketplace_account_id is not None:
        if account_id is not None and token.marketplace_account_id != account_id:
            raise MarketplaceAccountBindingError(
                "CREDENTIAL_ALREADY_BOUND", "Подключение уже связано с другим кабинетом"
            )
        account_id = token.marketplace_account_id

    scope = (
        MarketplaceAccount.user_id == user_id,
        MarketplaceAccount.marketplace == Marketplace.WILDBERRIES,
    )
    if account_id is not None:
        account = await session.scalar(select(MarketplaceAccount).where(
            *scope, MarketplaceAccount.id == account_id,
        ).with_for_update())
        if account is None or account.external_account_id != external_id:
            raise MarketplaceAccountBindingError(
                "ACCOUNT_MISMATCH", "Подтверждённый идентификатор не совпадает с выбранным кабинетом"
            )
    else:
        existing_id = await session.scalar(select(MarketplaceAccount.id).where(
            *scope, MarketplaceAccount.external_account_id == external_id,
        ))
        if existing_id is not None:
            raise MarketplaceAccountBindingError(
                "ACCOUNT_SELECTION_REQUIRED", "Явно выберите существующий кабинет для привязки"
            )
        account = MarketplaceAccount(
            user_id=user_id, marketplace=Marketplace.WILDBERRIES,
            external_account_id=external_id,
        )
        session.add(account)
        await session.flush()

    token.marketplace_account_id = account.id
    await session.flush()
    return account
