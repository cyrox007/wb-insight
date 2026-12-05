import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.lifecycle_config import lifecycle_config as config
from integrations.mail.provider import MailProviderError
from models.mail_delivery import (
    CampaignStatus,
    MailCampaign,
    MailKind,
    MailMessage,
    MailStatus,
    MailSuppression,
)
from models.users_model import User
from services.account_lifecycle_service import issue_password_reset_token
from services.email_verification_service import issue_email_verification_token
from services.mail_transport_service import get_mail_transport_runtime, mail_provider_for_runtime
from services.mail_unsubscribe_service import unsubscribe_url
from utils.mail_html import render_mail_document


TRANSACTIONAL_TEMPLATES = {"email_verification": 1, "password_reset": 1}


@dataclass(frozen=True)
class TransactionalMailContent:
    subject: str
    text: str
    html: str
    preview_title: str
    recipient_name: str | None = None


def _provider_idempotency_key(message: MailMessage) -> str:
    """Привязывает секрет-содержащий payload к одной попытке отправки.

    Токены подтверждения и восстановления создаются внутри транзакции доставки.
    Если провайдер принял письмо, но ответ потерялся по таймауту, транзакция
    откатится и следующая попытка создаст новый токен. Поэтому для таких писем
    ключ идемпотентности должен быть уникален на каждую попытку.
    """
    if (
        message.kind == MailKind.TRANSACTIONAL.value
        and message.template_code in TRANSACTIONAL_TEMPLATES
    ):
        return f"tx:{message.id}:{int(message.attempt_count) + 1}"
    return message.idempotency_key


class PermanentMailDeliveryError(RuntimeError):
    """Безопасная постоянная ошибка доставки, которую нельзя повторять."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code[:96]


def _normalized_email(value: str | None) -> str:
    return str(value or "").strip().lower()


def _token_url(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}#token={quote(token, safe='')}"


def _password_reset_url(token: str) -> str:
    """Сохраняет секрет восстановления только во фрагменте URL."""
    return _token_url(config.PASSWORD_RESET_BASE_URL, token)


async def _transport_send(
    session: AsyncSession | None,
    recipient: str,
    subject: str,
    body: str,
    *,
    html_body: str | None = None,
    recipient_name: str | None = None,
    preview_title: str | None = None,
    headers: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> str:
    """Отправляет письмо через выбранный транспорт без раскрытия секретов."""
    runtime = await get_mail_transport_runtime(session)
    feature_enabled = (
        runtime.MAIL_DELIVERY_ENABLED
        or config.PASSWORD_RESET_ENABLED
        or config.EMAIL_VERIFICATION_ENABLED
    )
    if not feature_enabled:
        raise RuntimeError("mail_delivery_disabled")
    if not runtime.ready:
        raise RuntimeError("mail_transport_not_ready")

    provider = mail_provider_for_runtime(runtime)
    capabilities = provider.capabilities
    if (
        headers
        and not capabilities.rfc_headers
        and any(not str(name).lower().startswith("x-") for name in headers)
    ):
        raise PermanentMailDeliveryError("mail_transport_headers_unsupported")

    try:
        receipt = await provider.send(
            sender=runtime.SMTP_FROM_EMAIL,
            sender_name=runtime.SMTP_FROM_NAME,
            reply_to=runtime.SMTP_REPLY_TO_EMAIL,
            recipient=recipient,
            subject=subject,
            body=body,
            html_body=html_body,
            recipient_name=recipient_name,
            preview_title=preview_title,
            headers=headers,
            idempotency_key=idempotency_key,
        )
    except MailProviderError as exc:
        if not exc.retryable:
            raise PermanentMailDeliveryError(exc.safe_code) from exc
        raise
    return receipt.provider_message_id or ""


# Совместимое имя для старых вызовов и тестов. Реализация уже не зависит от SMTP.
_smtp_send = _transport_send


async def queue_transactional_email(
    session: AsyncSession,
    *,
    user: User,
    template_code: str,
    idempotency_key: str | None = None,
    recipient_email: str | None = None,
) -> MailMessage:
    if getattr(user, "account_kind", None) == "showcase_demo":
        raise ValueError("Демонстрационная учётная запись не получает почту.")
    if template_code not in TRANSACTIONAL_TEMPLATES:
        raise ValueError(f"Неизвестный транзакционный шаблон: {template_code}")
    recipient = _normalized_email(recipient_email or user.email)
    if not recipient:
        raise ValueError("Для транзакционного письма нужен адрес получателя")
    key = idempotency_key or f"{template_code}:{user.id}:{uuid.uuid4()}"
    existing = await session.execute(select(MailMessage).where(MailMessage.idempotency_key == key))
    found = existing.scalar_one_or_none()
    if found is not None:
        return found
    message = MailMessage(
        user_id=user.id,
        recipient_email=recipient,
        kind=MailKind.TRANSACTIONAL.value,
        template_code=template_code,
        template_version=TRANSACTIONAL_TEMPLATES[template_code],
        status=MailStatus.QUEUED.value,
        max_attempts=config.MAIL_MAX_ATTEMPTS,
        idempotency_key=key,
    )
    session.add(message)
    await session.flush()
    return message


async def queue_test_email(
    session: AsyncSession,
    *,
    recipient_email: str,
    subject: str,
    body: str,
    actor_id,
    html_body: str | None = None,
) -> MailMessage:
    message = MailMessage(
        user_id=actor_id,
        recipient_email=recipient_email.strip().lower(),
        kind=MailKind.TEST.value,
        subject=subject.strip()[:255],
        body=body,
        body_html=html_body,
        status=MailStatus.QUEUED.value,
        max_attempts=config.MAIL_MAX_ATTEMPTS,
        idempotency_key=f"test:{actor_id}:{uuid.uuid4()}",
    )
    session.add(message)
    await session.flush()
    return message


async def _render_transactional(
    session: AsyncSession,
    message: MailMessage,
) -> TransactionalMailContent:
    if message.user_id is None:
        raise PermanentMailDeliveryError("mail_user_missing")
    result = await session.execute(select(User).where(User.id == message.user_id).with_for_update())
    user = result.scalar_one_or_none()
    if user is None or not user.is_active or getattr(user, "account_kind", None) == "showcase_demo":
        raise PermanentMailDeliveryError("mail_user_unavailable")

    recipient = _normalized_email(message.recipient_email)
    recipient_name = str(getattr(user, "full_name", "") or "").strip()[:255] or None
    greeting = (
        f"Здравствуйте, {recipient_name}."
        if recipient_name
        else "Здравствуйте."
    )

    if message.template_code == "email_verification":
        try:
            raw_token = await issue_email_verification_token(session, user, email=recipient)
        except ValueError as exc:
            raise PermanentMailDeliveryError(str(exc) or "email_verification_target_stale") from exc
        verify_url = _token_url(config.EMAIL_VERIFICATION_BASE_URL, raw_token)
        is_change = recipient == _normalized_email(getattr(user, "pending_email", None))
        subject = "Подтвердите новый email в WB Insight" if is_change else "Подтвердите email в WB Insight"
        preview = (
            "Подтвердите новый адрес электронной почты для аккаунта WB Insight"
            if is_change
            else "Подтвердите email, чтобы завершить регистрацию в WB Insight"
        )
        action = "Подтвердить новый email" if is_change else "Подтвердить email"
        intro = (
            "Вы запросили изменение адреса электронной почты для аккаунта WB Insight."
            if is_change
            else "Подтвердите адрес электронной почты, чтобы завершить регистрацию."
        )
        text = (
            f"{greeting}\n\n"
            f"{intro}\n\n"
            f"{verify_url}\n\n"
            f"Ссылка действует {config.EMAIL_VERIFICATION_TOKEN_TTL_MINUTES} минут.\n"
            "Если вы не запрашивали это действие, просто проигнорируйте письмо."
        )
        html = render_mail_document(
            "<h2>" + escape(subject) + "</h2>"
            "<p>" + escape(greeting) + "</p>"
            "<p>" + escape(intro) + "</p>"
            '<p><a data-mail-button="1" href="' + escape(verify_url, quote=True) + '">'
            + escape(action)
            + "</a></p>"
            "<p>Ссылка действует "
            + escape(str(config.EMAIL_VERIFICATION_TOKEN_TTL_MINUTES))
            + " минут.</p>"
            "<p>Если вы не запрашивали это действие, просто проигнорируйте письмо.</p>"
        )
        return TransactionalMailContent(
            subject=subject,
            text=text,
            html=html,
            preview_title=preview,
            recipient_name=recipient_name,
        )

    if message.template_code == "password_reset":
        # Письмо восстановления из очереди нельзя отправлять на адрес,
        # который после постановки в очередь перестал принадлежать аккаунту.
        if recipient != _normalized_email(user.email):
            raise PermanentMailDeliveryError("password_reset_target_stale")
        raw_token = await issue_password_reset_token(session, user)
        reset_url = _password_reset_url(raw_token)
        subject = "Восстановление доступа к WB Insight"
        preview = "Ссылка для установки нового пароля в WB Insight"
        text = (
            f"{greeting}\n\n"
            "Для установки нового пароля откройте ссылку:\n\n"
            f"{reset_url}\n\n"
            f"Ссылка действует {config.PASSWORD_RESET_TOKEN_TTL_MINUTES} минут.\n"
            "Если вы не запрашивали восстановление, просто проигнорируйте письмо."
        )
        html = render_mail_document(
            "<h2>Восстановление доступа</h2>"
            "<p>" + escape(greeting) + "</p>"
            "<p>Мы получили запрос на установку нового пароля для вашего аккаунта WB Insight.</p>"
            '<p><a data-mail-button="1" href="' + escape(reset_url, quote=True) + '">'
            "Установить новый пароль</a></p>"
            "<p>Ссылка действует "
            + escape(str(config.PASSWORD_RESET_TOKEN_TTL_MINUTES))
            + " минут.</p>"
            "<p>Если вы не запрашивали восстановление, просто проигнорируйте письмо.</p>"
        )
        return TransactionalMailContent(
            subject=subject,
            text=text,
            html=html,
            preview_title=preview,
            recipient_name=recipient_name,
        )

    raise PermanentMailDeliveryError("mail_template_unknown")


async def _is_suppressed(
    session: AsyncSession,
    email: str,
    *,
    user_id=None,
) -> bool:
    predicates = [MailSuppression.email == _normalized_email(email)]
    if user_id is not None:
        # Пользовательский запрет рассылки сохраняется после подтверждённой смены email.
        predicates.append(MailSuppression.user_id == user_id)
    result = await session.execute(
        select(MailSuppression.id).where(
            MailSuppression.active.is_(True),
            or_(*predicates),
        )
    )
    return result.scalar_one_or_none() is not None


async def _campaign_target_is_current(session: AsyncSession, message: MailMessage) -> bool:
    """Не отправляет маркетинговое письмо на адрес, который больше не принадлежит пользователю."""
    if message.user_id is None:
        return False
    result = await session.execute(select(User).where(User.id == message.user_id))
    user = result.scalar_one_or_none()
    return bool(
        user is not None
        and getattr(user, "account_kind", None) != "showcase_demo"
        and user.is_active
        and user.email_verified_at is not None
        and _normalized_email(user.email) == _normalized_email(message.recipient_email)
    )


async def deliver_message(session: AsyncSession, message_id) -> str:
    """Доставляет одно письмо внутри транзакции вызывающего кода.

    Ошибки доставки намеренно выходят наружу. Celery-задача сначала откатывает
    транзакцию вместе со свежим токеном восстановления или подтверждения, а затем
    в новой транзакции сохраняет только безопасное состояние повторной попытки.
    """
    now = datetime.now(timezone.utc)
    result = await session.execute(select(MailMessage).where(MailMessage.id == message_id).with_for_update())
    message = result.scalar_one_or_none()
    if message is None:
        return "missing"
    if message.status in {MailStatus.SENT.value, MailStatus.CANCELLED.value, MailStatus.SUPPRESSED.value}:
        return message.status
    if message.next_attempt_at and message.next_attempt_at > now:
        return "not_due"

    if message.kind == MailKind.CAMPAIGN.value:
        # Пока кампания ждёт в очереди, пользователь может сменить email или
        # потерять право на рассылку. Такое письмо подавляется, а не уходит на старый адрес.
        if not await _campaign_target_is_current(session, message):
            message.status = MailStatus.SUPPRESSED.value
            message.safe_error_code = "campaign_target_stale"
            message.last_attempt_at = now
            await session.flush()
            return message.status
        if await _is_suppressed(
            session,
            message.recipient_email,
            user_id=message.user_id,
        ):
            message.status = MailStatus.SUPPRESSED.value
            message.safe_error_code = "suppressed"
            message.last_attempt_at = now
            await session.flush()
            return message.status

    message.status = MailStatus.SENDING.value
    message.last_attempt_at = now
    await session.flush()

    html_body = None
    recipient_name = None
    preview_title = None
    delivery_headers: dict[str, str] | None = None
    if message.kind == MailKind.TRANSACTIONAL.value:
        rendered = await _render_transactional(session, message)
        subject = rendered.subject
        body = rendered.text
        html_body = rendered.html
        recipient_name = rendered.recipient_name
        preview_title = rendered.preview_title
        delivery_headers = {
            "X-WB-Message-Type": "transactional",
            "X-WB-Template": str(message.template_code or "unknown")[:64],
            "X-WB-Message-ID": str(message.id),
        }
    else:
        subject = (message.subject or "WB Insight")[:255]
        body = message.body or ""
        if message.kind == MailKind.CAMPAIGN.value:
            unsubscribe = unsubscribe_url(
                email=message.recipient_email,
                user_id=message.user_id,
                list_id="marketing",
            )
            runtime = await get_mail_transport_runtime(session)
            from_domain = runtime.SMTP_FROM_EMAIL.rpartition("@")[2].strip().lower()
            list_id = f"marketing.{from_domain}" if from_domain else "marketing.wb-insight"
            delivery_headers = {
                "List-Unsubscribe": f"<{unsubscribe}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                "List-ID": f"WB Insight marketing <{list_id}>",
                "Precedence": "bulk",
            }
            body = (
                body.rstrip()
                + "\n\n---\n"
                + "Отписаться от маркетинговых писем WB Insight:\n"
                + unsubscribe
            )
            if message.body_html:
                html_body = render_mail_document(
                    message.body_html,
                    unsubscribe_url=unsubscribe,
                )
        elif message.body_html:
            html_body = render_mail_document(message.body_html)

    provider_id = await _transport_send(
        session,
        message.recipient_email,
        subject,
        body,
        html_body=html_body,
        recipient_name=recipient_name,
        preview_title=preview_title,
        headers=delivery_headers,
        idempotency_key=_provider_idempotency_key(message),
    )
    message.attempt_count += 1
    message.provider_message_id = provider_id
    message.status = MailStatus.SENT.value
    message.safe_error_code = None
    message.sent_at = datetime.now(timezone.utc)
    await session.flush()
    return message.status


async def mark_message_failure(
    session: AsyncSession,
    message_id,
    error_code: str,
    *,
    terminal: bool = False,
) -> str:
    result = await session.execute(select(MailMessage).where(MailMessage.id == message_id).with_for_update())
    message = result.scalar_one_or_none()
    if message is None:
        return "missing"
    if message.status in {MailStatus.SENT.value, MailStatus.CANCELLED.value, MailStatus.SUPPRESSED.value}:
        return message.status
    message.attempt_count += 1
    message.last_attempt_at = datetime.now(timezone.utc)
    message.safe_error_code = (error_code or "delivery_error")[:96]
    if terminal or message.attempt_count >= message.max_attempts:
        message.status = MailStatus.FAILED.value
        # Постоянная ошибка не должна снова попадать в выборку очереди для отправки.
        if terminal:
            message.attempt_count = message.max_attempts
    else:
        message.status = MailStatus.QUEUED.value
        delay = config.MAIL_RETRY_BASE_SECONDS * (2 ** max(message.attempt_count - 1, 0))
        message.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=min(delay, 3600))
    await session.flush()
    return message.status


async def due_message_ids(
    session: AsyncSession,
    limit: int | None = None,
    *,
    include_marketing: bool = True,
) -> list:
    """Возвращает готовые к отправке ID, не позволяя выключенным кампаниям блокировать системную почту."""
    now = datetime.now(timezone.utc)
    query = select(MailMessage.id).where(
        MailMessage.status.in_([MailStatus.QUEUED.value, MailStatus.FAILED.value]),
        MailMessage.next_attempt_at <= now,
        MailMessage.attempt_count < MailMessage.max_attempts,
    )
    if not include_marketing:
        query = query.where(MailMessage.kind == MailKind.TRANSACTIONAL.value)
    result = await session.execute(
        query.order_by(MailMessage.created_at.asc()).limit(limit or config.MAIL_BATCH_SIZE)
    )
    return list(result.scalars().all())


async def refresh_campaign_counters(session: AsyncSession, campaign_id) -> None:
    campaign_result = await session.execute(select(MailCampaign).where(MailCampaign.id == campaign_id).with_for_update())
    campaign = campaign_result.scalar_one_or_none()
    if campaign is None:
        return
    rows = await session.execute(
        select(MailMessage.status, func.count(MailMessage.id))
        .where(MailMessage.campaign_id == campaign_id)
        .group_by(MailMessage.status)
    )
    counts = {mail_status: int(count) for mail_status, count in rows.all()}
    campaign.queued_count = counts.get(MailStatus.QUEUED.value, 0) + counts.get(MailStatus.SENDING.value, 0)
    campaign.sent_count = counts.get(MailStatus.SENT.value, 0)
    campaign.failed_count = counts.get(MailStatus.FAILED.value, 0)
    campaign.suppressed_count = counts.get(MailStatus.SUPPRESSED.value, 0)
    if campaign.queued_count > 0:
        campaign.status = CampaignStatus.SENDING.value
    elif campaign.sent_count + campaign.failed_count + campaign.suppressed_count >= campaign.audience_count:
        campaign.status = CampaignStatus.COMPLETED.value if campaign.failed_count == 0 else CampaignStatus.FAILED.value
        campaign.completed_at = datetime.now(timezone.utc)
    await session.flush()


async def send_password_reset_email(email: str, token: str) -> None:
    """Совместимый помощник для старых вызовов и тестов; рабочий поток использует очередь."""
    reset_url = _password_reset_url(token)
    text = (
        "Здравствуйте.\n\n"
        "Для установки нового пароля откройте ссылку:\n\n"
        f"{reset_url}\n\n"
        f"Ссылка действует {config.PASSWORD_RESET_TOKEN_TTL_MINUTES} минут.\n"
        "Если вы не запрашивали восстановление, просто проигнорируйте письмо."
    )
    html = render_mail_document(
        "<h2>Восстановление доступа</h2>"
        "<p>Здравствуйте.</p>"
        "<p>Мы получили запрос на установку нового пароля для вашего аккаунта WB Insight.</p>"
        '<p><a data-mail-button="1" href="' + escape(reset_url, quote=True) + '">'
        "Установить новый пароль</a></p>"
        "<p>Ссылка действует "
        + escape(str(config.PASSWORD_RESET_TOKEN_TTL_MINUTES))
        + " минут.</p>"
        "<p>Если вы не запрашивали восстановление, просто проигнорируйте письмо.</p>"
    )
    await _transport_send(
        None,
        email,
        "Восстановление доступа к WB Insight",
        text,
        html_body=html,
        preview_title="Ссылка для установки нового пароля в WB Insight",
        headers={
            "X-WB-Message-Type": "transactional",
            "X-WB-Template": "password_reset",
        },
    )
