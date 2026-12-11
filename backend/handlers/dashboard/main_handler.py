from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core.demo_access import with_demo_metadata
from core.dependencies import get_db_session
from core.logger import setup_logger
from core.middleware import auth_middle
from services.dashboard.account_scope import (
    DashboardAccountScope,
    DashboardAccountUnavailableError,
    resolve_dashboard_request_scope,
    resolve_dashboard_scope,
)
from services.dashboard.finance_metrics import (
    get_abc_analysis,
    get_category_data,
    get_chart_data,
    get_size_chart,
    get_warehouse_data,
)
from services.dashboard.monthly_plan_service import (
    calculate_monthly_plan_metrics,
    delete_monthly_revenue_plan,
    get_monthly_plan_summary,
    normalize_month,
    upsert_monthly_revenue_plan,
)
from services.dashboard.semantic_metrics import (
    MOSCOW_TZ,
    get_advertising_totals,
    get_order_totals,
    has_active_sync_jobs,
    is_auth_sync_error,
    previous_period,
)
from services.dashboard.unit_economy_scope import get_dashboard_unit_economy_scoped
from services.marketplace_access_service import get_wb_sync_frequency_hours
from services.user_sync_state_service import build_sync_status, get_user_sync_states
from utils.responce_helps import response_error, response_success


router = APIRouter(prefix="/dashboard", tags=["dashboard"])
logger = setup_logger(__name__)


def _calc_change(current: float, previous: float) -> tuple[float, float]:
    change_abs = current - previous
    change_percent = (
        change_abs / previous * 100
        if previous
        else (100.0 if current > 0 else 0.0)
    )
    return round(change_abs, 2), round(change_percent, 1)


def _moscow_today() -> date:
    return datetime.now(MOSCOW_TZ).date()


def _profit_metadata(unit_economy: dict) -> dict:
    complete = bool(unit_economy.get("profit_complete", True))
    coverage = float(unit_economy.get("cost_coverage_percent", 100) or 0)
    missing = int(unit_economy.get("cost_missing_operations", 0) or 0)
    return {
        "complete": complete,
        "cost_coverage_percent": round(coverage, 2),
        "missing_cost_operations": missing,
        "warning": (
            None
            if complete
            else (
                "Прибыль неполная: для части операций отсутствует себестоимость "
                "на дату операции."
            )
        ),
    }


async def _calculate_stats(
    session: AsyncSession,
    user_id: UUID,
    start_date: date,
    end_date: date,
    scope: DashboardAccountScope,
    *,
    today: date | None = None,
) -> dict:
    unit_economy = await get_dashboard_unit_economy_scoped(
        session, user_id, start_date, end_date, scope
    )
    orders = await get_order_totals(session, user_id, start_date, end_date, scope)
    advertising = await get_advertising_totals(
        session, user_id, start_date, end_date, scope
    )

    ordered_amount = orders.amount
    ordered_units = orders.count
    revenue = float(unit_economy.get("sales_with_spp", 0) or 0)
    sales_units = int(unit_economy.get("sales_quantity", 0) or 0)
    returns_amount = float(unit_economy.get("returns_amount", 0) or 0)
    to_pay = float(unit_economy.get("ppvz_for_pay", 0) or 0)
    profit = float(unit_economy.get("total_profit", 0) or 0)
    marginality = float(unit_economy.get("avg_margin_percent", 0) or 0)
    profitability = float(unit_economy.get("roi_percent", 0) or 0)
    drr = float(unit_economy.get("avg_drr_percent", 0) or 0)
    buyout_rate = sales_units / ordered_units * 100 if ordered_units else 0.0
    avg_price = ordered_amount / ordered_units if ordered_units else 0.0

    prev_start_date, prev_end_date = previous_period(start_date, end_date)
    prev_unit_economy = await get_dashboard_unit_economy_scoped(
        session, user_id, prev_start_date, prev_end_date, scope
    )
    prev_orders = await get_order_totals(
        session, user_id, prev_start_date, prev_end_date, scope
    )

    prev_ordered_amount = prev_orders.amount
    prev_ordered_units = prev_orders.count
    prev_sales_units = int(prev_unit_economy.get("sales_quantity", 0) or 0)
    prev_revenue = float(prev_unit_economy.get("sales_with_spp", 0) or 0)
    prev_to_pay = float(prev_unit_economy.get("ppvz_for_pay", 0) or 0)
    prev_profit = float(prev_unit_economy.get("total_profit", 0) or 0)
    prev_buyout_rate = (
        prev_sales_units / prev_ordered_units * 100 if prev_ordered_units else 0.0
    )
    prev_avg_price = (
        prev_ordered_amount / prev_ordered_units if prev_ordered_units else 0.0
    )

    ordered_amount_change_abs, ordered_amount_change_percent = _calc_change(
        ordered_amount, prev_ordered_amount
    )
    ordered_units_change_abs, ordered_units_change_percent = _calc_change(
        ordered_units, prev_ordered_units
    )
    revenue_change_abs, revenue_change_percent = _calc_change(revenue, prev_revenue)
    sales_units_change_abs, sales_units_change_percent = _calc_change(
        sales_units, prev_sales_units
    )
    to_pay_change_abs, to_pay_change_percent = _calc_change(to_pay, prev_to_pay)
    profit_change_abs, profit_change_percent = _calc_change(profit, prev_profit)
    buyout_rate_change_abs, buyout_rate_change_percent = _calc_change(
        buyout_rate, prev_buyout_rate
    )
    avg_price_change_abs, avg_price_change_percent = _calc_change(
        avg_price, prev_avg_price
    )

    click_rate = (
        advertising.clicks / advertising.views * 100 if advertising.views else 0.0
    )
    cart_rate = (
        advertising.added_to_cart / advertising.clicks * 100
        if advertising.clicks
        else 0.0
    )

    # Месячный план считается по фактическому московскому календарному месяцу
    # независимо от произвольного периода сравнения, выбранного в дашборде.
    today = today or _moscow_today()
    month_start = normalize_month(today)
    month_unit_economy = await get_dashboard_unit_economy_scoped(
        session, user_id, month_start, today, scope
    )
    month_orders = await get_order_totals(
        session, user_id, month_start, today, scope
    )
    plan_summary = await get_monthly_plan_summary(
        session, user_id, month_start, scope
    )
    fact_current_month = float(month_unit_economy.get("sales_with_spp", 0) or 0)
    plan_metrics = calculate_monthly_plan_metrics(
        fact_revenue=fact_current_month,
        revenue_target=plan_summary.revenue_target,
        ordered_amount=month_orders.amount,
        ordered_count=month_orders.count,
        today=today,
    )

    profit_metadata = _profit_metadata(unit_economy)
    return {
        "stats": {
            "ordered_amount": {
                "value": round(ordered_amount, 2),
                "change_percent": ordered_amount_change_percent,
                "change_abs": ordered_amount_change_abs,
            },
            "ordered_units": {
                "value": ordered_units,
                "change_percent": ordered_units_change_percent,
                "change_abs": ordered_units_change_abs,
            },
            "revenue": {
                "value": round(revenue, 2),
                "change_percent": revenue_change_percent,
                "change_abs": revenue_change_abs,
            },
            "sold_units": {
                "value": sales_units,
                "change_percent": sales_units_change_percent,
                "change_abs": sales_units_change_abs,
            },
            "to_pay": {
                "value": round(to_pay, 2),
                "change_percent": to_pay_change_percent,
                "change_abs": to_pay_change_abs,
            },
            "profit": {
                "value": round(profit, 2),
                "change_percent": profit_change_percent,
                "change_abs": profit_change_abs,
                **profit_metadata,
            },
            "buyout_rate": {
                "value": round(buyout_rate, 1),
                "change_percent": buyout_rate_change_percent,
                "change_abs": round(buyout_rate_change_abs, 1),
            },
            "avg_price": {
                "value": round(avg_price, 2),
                "change_percent": avg_price_change_percent,
                "change_abs": round(avg_price_change_abs, 2),
            },
            "marginality": {"value": round(marginality, 1)},
            "profitability": {"value": round(profitability, 1)},
            "ddr": {"value": round(drr, 2)},
            "fact_current_month": {"value": plan_metrics.fact_revenue},
            "plan_current_month": {
                "value": plan_metrics.revenue_target,
                "configured_accounts": plan_summary.configured_accounts,
                "total_accounts": plan_summary.total_accounts,
                "complete": plan_summary.complete,
            },
            "done": {"value": plan_metrics.done_percent},
            "forecast": {"value": plan_metrics.forecast_revenue},
            "required_revenue_per_day": {
                "value": plan_metrics.required_revenue_per_day
            },
            "required_orders_per_day": {
                "value": plan_metrics.required_orders_per_day
            },
        },
        "base_stats": {
            "adViews": None if scope.synthetic_demo else advertising.views,
            "clicks": None if scope.synthetic_demo else advertising.clicks,
            "clicksPercentage": None if scope.synthetic_demo else round(click_rate, 2),
            "addToCart": None if scope.synthetic_demo else advertising.added_to_cart,
            "addToCartPercentage": None if scope.synthetic_demo else round(cart_rate, 2),
            "orderedTotalCount": ordered_units,
            "orderedTotalAmount": round(ordered_amount, 2),
            "boughtTotalCount": sales_units,
            "boughtTotalAmount": round(revenue, 2),
            "returnsAmount": round(returns_amount, 2),
            "buyoutPercent": round(buyout_rate, 2),
            "avgOrderValue": round(avg_price, 2),
            "marginality": round(marginality, 1),
            "expenseRatio": round(drr, 1),
            "profit": round(profit, 2),
            "profitComplete": profit_metadata["complete"],
            "costCoveragePercent": profit_metadata["cost_coverage_percent"],
            "missingCostOperations": profit_metadata["missing_cost_operations"],
            "revenue": round(revenue, 2),
            "logistics": round(float(unit_economy.get("logistics", 0) or 0), 2),
            "storage": round(float(unit_economy.get("storage", 0) or 0), 2),
            "unallocatedWbExpenses": round(
                float(unit_economy.get("unallocated_wb_expenses", 0) or 0), 2
            ),
        },
    }


async def _resolve_scope_or_error(
    session: AsyncSession,
    user_id: UUID,
    token_id: UUID | None,
    *,
    request: Request | None = None,
):
    try:
        if request is not None:
            return await resolve_dashboard_request_scope(request, session, user_id, token_id), None
        return await resolve_dashboard_scope(session, user_id, token_id), None
    except DashboardAccountUnavailableError as exc:
        return None, response_error(code="ACCOUNT_NOT_AVAILABLE", message=str(exc))


def _parse_plan_month(raw_value: object) -> date:
    if raw_value in (None, ""):
        return normalize_month(_moscow_today())
    try:
        return normalize_month(date.fromisoformat(str(raw_value)))
    except ValueError as exc:
        raise ValueError("month должен быть датой в формате YYYY-MM-DD") from exc


def _parse_revenue_target(raw_value: object) -> Decimal:
    try:
        value = Decimal(str(raw_value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("revenue_target должен быть числом") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError("revenue_target должен быть больше нуля")
    return value.quantize(Decimal("0.01"))


@router.head("/", dependencies=[Depends(auth_middle)], include_in_schema=False)
@router.get("/", dependencies=[Depends(auth_middle)])
async def dashboard(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    token_id: Optional[UUID] = None,
):
    installation = getattr(request.state, "demo_installation", None)
    end_date = end_date or (installation.period_to if installation else datetime.now(timezone.utc).date())
    start_date = start_date or (installation.period_from if installation else end_date - timedelta(days=29))
    if end_date < start_date:
        return response_error(message="Некорректный период", code="INVALID_PERIOD")

    user_id = UUID(str(request.state.user["sub"]))
    scope_options = {"request": request} if installation is not None else {}
    scope, scope_error = await _resolve_scope_or_error(db_session, user_id, token_id, **scope_options)
    if scope_error is not None:
        return scope_error

    if installation is not None:
        stats_data = await _calculate_stats(
            db_session, user_id, start_date, end_date, scope, today=installation.period_to,
        )
        return with_demo_metadata(request, response_success(
            is_synced=True, is_syncing=False, initial_sync=False, message="",
            stats=stats_data["stats"], baseStats=stats_data["base_stats"],
            chartData=[], abcAnalysis=[], warehouseData=[], sizeChart=[], categoryData=[],
            sync_status=None, partial=True, selected_token_id=str(scope.selected_token_id),
        ))

    states = await get_user_sync_states(session=db_session, user_id=user_id)
    scoped_states = [state for state in states if scope.contains(state.token_id)]
    has_any_success = any(state.last_success_at is not None for state in scoped_states)
    sync_errors = [state.last_error for state in scoped_states if state.last_error]
    auth_errors = [error for error in sync_errors if is_auth_sync_error(error)]

    if not scope.token_ids:
        if auth_errors:
            return response_error(
                message=(
                    "Ошибка авторизации: подключение недействительно или истекло. "
                    "Обновите кабинет Wildberries в настройках."
                ),
                code="TOKEN_INVALID",
            )
        return response_error(
            message="Нет действительных кабинетов Wildberries, доступных на текущем тарифе.",
            code="NO_VALID_TOKENS",
        )

    active_sync = await has_active_sync_jobs(db_session, user_id, scope)
    freshness_interval_hours = await get_wb_sync_frequency_hours(
        db_session,
        user_id,
    )
    sync_status = build_sync_status(
        scoped_states,
        scope.token_ids,
        is_syncing=active_sync,
        freshness_interval_hours=freshness_interval_hours,
    )

    if not has_any_success and sync_errors and not active_sync:
        return response_error(
            message=f"Ошибка синхронизации: {sync_errors[0]}",
            code="SYNC_ERROR",
        )
    if not has_any_success and not active_sync:
        return response_error(
            message="Данные отсутствуют → синхронизация не запускалась",
            code="NOT_SYNCED",
        )
    if active_sync and not has_any_success:
        return response_success(
            is_synced=False,
            is_syncing=True,
            initial_sync=True,
            message="Выполняется первичная синхронизация данных",
            stats={},
            sync_status=sync_status,
            partial=True,
            selected_token_id=(
                str(scope.selected_token_id) if scope.selected_token_id else None
            ),
        )

    stats_data = await _calculate_stats(
        db_session, user_id, start_date, end_date, scope
    )
    return response_success(
        is_synced=True,
        is_syncing=active_sync,
        initial_sync=False,
        message=(
            "Обновляем данные Wildberries. Показаны уже сохранённые значения."
            if active_sync
            else ""
        ),
        stats=stats_data["stats"],
        chartData=[],
        baseStats=stats_data["base_stats"],
        abcAnalysis=[],
        warehouseData=[],
        sizeChart=[],
        categoryData=[],
        sync_status=sync_status,
        partial=True,
        selected_token_id=(
            str(scope.selected_token_id) if scope.selected_token_id else None
        ),
    )


@router.get("/sync-status", dependencies=[Depends(auth_middle)])
async def dashboard_sync_status(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    token_id: Optional[UUID] = None,
):
    user_id = UUID(str(request.state.user["sub"]))
    if getattr(request.state, "demo_installation", None) is not None:
        scope = await resolve_dashboard_request_scope(request, db_session, user_id, token_id)
        return with_demo_metadata(request, response_success(
            sync_status={"source": "synthetic_demo", "ready": True, "is_syncing": False},
            selected_token_id=str(scope.selected_token_id),
        ))

    scope, scope_error = await _resolve_scope_or_error(db_session, user_id, token_id)
    if scope_error is not None:
        return scope_error
    if not scope.token_ids:
        return response_error(
            message="Нет действительных кабинетов Wildberries, доступных на текущем тарифе.",
            code="NO_VALID_TOKENS",
        )

    states = await get_user_sync_states(session=db_session, user_id=user_id)
    scoped_states = [state for state in states if scope.contains(state.token_id)]
    active_sync = await has_active_sync_jobs(db_session, user_id, scope)
    freshness_interval_hours = await get_wb_sync_frequency_hours(
        db_session,
        user_id,
    )

    return response_success(
        sync_status=build_sync_status(
            scoped_states,
            scope.token_ids,
            is_syncing=active_sync,
            freshness_interval_hours=freshness_interval_hours,
        ),
        selected_token_id=(
            str(scope.selected_token_id) if scope.selected_token_id else None
        ),
    )


@router.put("/plan", dependencies=[Depends(auth_middle)])
async def set_monthly_plan(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    token_id: Optional[UUID] = None,
):
    user_id = UUID(str(request.state.user["sub"]))
    scope, scope_error = await _resolve_scope_or_error(db_session, user_id, token_id)
    if scope_error is not None:
        return scope_error
    if scope.selected_token_id is None:
        return response_error(
            code="ACCOUNT_REQUIRED",
            message="Для изменения плана выберите конкретный кабинет Wildberries",
        )

    payload = await request.json()
    try:
        month = _parse_plan_month(payload.get("month"))
        revenue_target = _parse_revenue_target(payload.get("revenue_target"))
    except ValueError as exc:
        return response_error(code="VALIDATION_ERROR", message=str(exc))

    await upsert_monthly_revenue_plan(
        db_session,
        user_id=user_id,
        token_id=scope.selected_token_id,
        month=month,
        revenue_target=revenue_target,
    )
    return response_success(
        plan={
            "token_id": str(scope.selected_token_id),
            "month": month.isoformat(),
            "revenue_target": float(revenue_target),
        }
    )


@router.delete("/plan", dependencies=[Depends(auth_middle)])
async def remove_monthly_plan(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    token_id: Optional[UUID] = None,
    month: Optional[date] = None,
):
    user_id = UUID(str(request.state.user["sub"]))
    scope, scope_error = await _resolve_scope_or_error(db_session, user_id, token_id)
    if scope_error is not None:
        return scope_error
    if scope.selected_token_id is None:
        return response_error(
            code="ACCOUNT_REQUIRED",
            message="Для удаления плана выберите конкретный кабинет Wildberries",
        )

    target_month = normalize_month(month or _moscow_today())
    deleted = await delete_monthly_revenue_plan(
        db_session,
        user_id=user_id,
        token_id=scope.selected_token_id,
        month=target_month,
    )
    return response_success(deleted=bool(deleted), month=target_month.isoformat())


@router.head("/charts", dependencies=[Depends(auth_middle)], include_in_schema=False)
@router.get("/charts", dependencies=[Depends(auth_middle)])
async def dashboard_charts(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    token_id: Optional[UUID] = None,
):
    installation = getattr(request.state, "demo_installation", None)
    end_date = end_date or (installation.period_to if installation else datetime.now(timezone.utc).date())
    start_date = start_date or (installation.period_from if installation else end_date - timedelta(days=29))
    if end_date < start_date:
        return response_error(message="Некорректный период", code="INVALID_PERIOD")

    user_id = UUID(str(request.state.user["sub"]))
    scope_options = {"request": request} if installation is not None else {}
    scope, scope_error = await _resolve_scope_or_error(db_session, user_id, token_id, **scope_options)
    if scope_error is not None:
        return scope_error
    if not scope.token_ids:
        return response_error(
            message="Нет действительных кабинетов Wildberries, доступных на текущем тарифе.",
            code="NO_VALID_TOKENS",
        )

    chart_data = await get_chart_data(
        db_session, user_id, start_date, end_date, scope
    )
    warehouse_data = await get_warehouse_data(db_session, user_id, scope)
    abc_analysis = await get_abc_analysis(
        db_session, user_id, start_date, end_date, scope
    )
    category_data = await get_category_data(
        db_session, user_id, start_date, end_date, scope
    )
    size_chart = await get_size_chart(
        db_session, user_id, start_date, end_date, scope
    )

    return with_demo_metadata(request, response_success(
        chartData=chart_data,
        warehouseData=warehouse_data,
        abcAnalysis=abc_analysis,
        categoryData=category_data,
        sizeChart=size_chart,
        selected_token_id=(
            str(scope.selected_token_id) if scope.selected_token_id else None
        ),
    ))
