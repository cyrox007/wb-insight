from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import false, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.demo_installation import DemoInstallation
from core.operation_context import get_operation_context
from services.marketplace_access_service import get_allowed_wb_tokens
from services.operation_log_service import persist_current_operation_event


class DashboardAccountUnavailableError(ValueError):
    """Выбранный кабинет маркетплейса недоступен текущему пользователю."""


@dataclass(frozen=True)
class DashboardAccountScope:
    token_ids: tuple[UUID, ...]
    selected_token_id: UUID | None = None
    synthetic_demo: bool = False

    def apply(self, query, token_column):
        if not self.token_ids:
            return query.where(false())
        return query.where(token_column.in_(self.token_ids))

    def contains(self, token_id: UUID) -> bool:
        return token_id in self.token_ids


async def _trace_scope(
    *,
    user_id: UUID,
    requested_token_id: UUID | None,
    allowed_ids: tuple[UUID, ...],
    allowed: bool,
) -> None:
    if get_operation_context() is None:
        return
    await persist_current_operation_event(
        domain="access",
        operation="dashboard_account_scope",
        step="account_scope_resolved" if allowed else "account_scope_denied",
        status="success" if allowed else "warning",
        severity="info" if allowed else "warning",
        event_kind="access_decision",
        component="dashboard_scope",
        direction="internal",
        user_id=user_id,
        subject_type="wb_credential" if requested_token_id else "user",
        subject_id=requested_token_id or user_id,
        error_code=None if allowed else "WB_ACCOUNT_UNAVAILABLE",
        message=(
            "Определён набор кабинетов Wildberries для расчёта"
            if allowed
            else "Запрошенный кабинет Wildberries не разрешён пользователю или тарифу"
        ),
        input_data={"requested_token_id": requested_token_id},
        output_data={
            "allowed_token_ids": list(allowed_ids),
            "selected_token_id": requested_token_id if allowed else None,
            "allowed": allowed,
        },
    )


async def resolve_dashboard_scope(
    session: AsyncSession,
    user_id: UUID,
    token_id: UUID | None,
) -> DashboardAccountScope:
    """Ограничивает данные дашборда кабинетами WB, разрешёнными текущим тарифом."""
    allowed_tokens = await get_allowed_wb_tokens(session, user_id)
    allowed_ids = tuple(token.id for token in allowed_tokens)

    if token_id is not None and token_id not in allowed_ids:
        await _trace_scope(
            user_id=user_id,
            requested_token_id=token_id,
            allowed_ids=allowed_ids,
            allowed=False,
        )
        raise DashboardAccountUnavailableError(
            "Кабинет Wildberries недоступен для текущего пользователя или тарифа"
        )

    await _trace_scope(
        user_id=user_id,
        requested_token_id=token_id,
        allowed_ids=allowed_ids,
        allowed=True,
    )
    return DashboardAccountScope(
        token_ids=(token_id,) if token_id is not None else allowed_ids,
        selected_token_id=token_id,
    )


async def resolve_confirmed_demo_scope(
    session: AsyncSession,
    confirmed_demo_user_id: UUID,
    token_id: UUID | None,
) -> DashboardAccountScope:
    """Internal only. Call after independently authenticating a demo-purpose identity.

    The installation constraints enforce account kind and token ownership.
    No existing seller endpoint calls this resolver.
    """
    result = await session.execute(
        select(DemoInstallation.token_id).where(
            DemoInstallation.user_id == confirmed_demo_user_id,
            DemoInstallation.state == "ready",
        )
    )
    return _checked_demo_scope(result.scalar_one_or_none(), token_id)


def _checked_demo_scope(
    demo_token_id: UUID | None, requested_token_id: UUID | None,
) -> DashboardAccountScope:
    if demo_token_id is None or (requested_token_id is not None and requested_token_id != demo_token_id):
        raise DashboardAccountUnavailableError("Демонстрационный кабинет недоступен")
    return DashboardAccountScope(
        token_ids=(demo_token_id,),
        selected_token_id=requested_token_id,
        synthetic_demo=True,
    )

async def resolve_dashboard_request_scope(
    request: Request,
    session: AsyncSession,
    user_id: UUID,
    token_id: UUID | None,
) -> DashboardAccountScope:
    """Решение об источнике demo принимает сервер, а не параметры клиента."""
    installation = getattr(request.state, "demo_installation", None)
    if installation is None:
        return await resolve_dashboard_scope(session, user_id, token_id)

    try:
        confirmed = installation.token_id if user_id == installation.user_id else None
        return _checked_demo_scope(confirmed, token_id or confirmed)
    except DashboardAccountUnavailableError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": "ACCOUNT_NOT_AVAILABLE", "message": "Кабинет недоступен."},
        ) from exc
