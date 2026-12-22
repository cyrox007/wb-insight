import os

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

import models
from core.audit import AuditMiddleware
from core.auth_security import PublicAuthSecurityMiddleware
from core.demo_access import DemoAccessMiddleware, router as demo_router
from core.http_metrics import HTTPMetricsMiddleware
from core.logger import setup_logger
from core.operation_trace import OperationTraceMiddleware
from core.session_security import SessionSecurityMiddleware
from core.version import APP_VERSION
from handlers.account_lifecycle_handler import account_router, auth_router as account_auth_router
from handlers.auth_handler import router as auth_router
from handlers.email_verification_handler import router as email_verification_router
from handlers.mail_preferences_handler import router as mail_preferences_router
from handlers.control_panel.audit import router as CP_audit_router
from handlers.control_panel.home import router as CP_home_router
from handlers.control_panel.mail import router as CP_mail_router
from handlers.control_panel.operations import router as CP_operations_router
from handlers.control_panel.payments import router as CP_payments_router
from handlers.control_panel.roles import router as CP_roles_router
from handlers.control_panel.tariffs import router as CP_tariffs_router
from handlers.control_panel.users import router as CP_users_router
from handlers.dashboard.ads_handler import router as D_ads_router
from handlers.dashboard.biling_handler import router as D_biling_handler_router
from handlers.dashboard.cost_price_handler import router as D_cost_price_router
from handlers.dashboard.expense_handler import router as D_expense_router
from handlers.dashboard.finance_handler import router as D_finance_router
from handlers.dashboard.inventory_handler import router as D_inventory_router
from handlers.dashboard.main_handler import router as D_main_router
from handlers.dashboard.prices_handler import router as D_prices_router
from handlers.dashboard.profile_handler import router as D_user_profile_router
from handlers.dashboard.subscription_handler import router as D_subscription_router
from handlers.dashboard.tariffs_handler import router as D_tariffs_router
from handlers.dashboard.token_handler import router as D_tokens_router
from handlers.dashboard.unit_economy_handler import router as D_unit_economy_router
from handlers.catalog_handler import (
    attribute_router as catalog_attribute_router, category_router as catalog_category_router, router as catalog_router,
)
from handlers.health_handler import router as health_router
from handlers.legal_handler import router as legal_router
from handlers.session_handler import router as session_router
from settings import config
from utils.responce_helps import response_error


ALLOWED_ORIGINS = config.get_allowed_origins
ALLOWED_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
TRACE_RESPONSE_HEADERS = ["X-Request-ID", "X-Operation-ID"]
STATIC_DIRECTORIES = {"static": "/static", "uploads": "/uploads"}
logger = setup_logger(__name__)


def _setup_cors(app: FastAPI) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=ALLOWED_METHODS,
        allow_headers=["*"],
        expose_headers=TRACE_RESPONSE_HEADERS,
    )


def _setup_static_files(app: FastAPI) -> None:
    for dir_name, mount_path in STATIC_DIRECTORIES.items():
        if not os.path.exists(dir_name):
            os.makedirs(dir_name)
        app.mount(mount_path, StaticFiles(directory=dir_name), name=dir_name)


def _register_routers(app: FastAPI) -> None:
    routers = [
        health_router,
        catalog_router,
        catalog_attribute_router,
        catalog_category_router,
        legal_router,
        auth_router,
        demo_router,
        account_auth_router,
        email_verification_router,
        account_router,
        mail_preferences_router,
        session_router,
        D_main_router,
        D_user_profile_router,
        D_tariffs_router,
        D_subscription_router,
        D_tokens_router,
        D_biling_handler_router,
        D_unit_economy_router,
        D_ads_router,
        D_inventory_router,
        D_prices_router,
        D_finance_router,
        D_expense_router,
        D_cost_price_router,
        CP_home_router,
        CP_users_router,
        CP_tariffs_router,
        CP_roles_router,
        CP_payments_router,
        CP_audit_router,
        CP_mail_router,
        CP_operations_router,
    ]
    for router in routers:
        app.include_router(router)


async def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    if getattr(getattr(request, "state", None), "demo_request", False):
        return JSONResponse(
            status_code=503,
            headers={"Cache-Control": "no-store"},
            content=response_error(code="DEMO_UNAVAILABLE", message="Демонстрация пока недоступна."),
        )
    logger.error(
        "Необработанная ошибка HTTP-запроса %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=response_error(
            code="INTERNAL_SERVER_ERROR",
            message="Внутренняя ошибка сервера",
        ),
    )


def create_app() -> FastAPI:
    app = FastAPI(
        title="WB Insight API",
        description="API аналитики продавца WB Insight",
        version=APP_VERSION,
    )
    app.add_exception_handler(Exception, _handle_unexpected_exception)
    app.add_middleware(HTTPMetricsMiddleware)
    app.add_middleware(SessionSecurityMiddleware)
    app.add_middleware(PublicAuthSecurityMiddleware)
    app.add_middleware(AuditMiddleware)
    _setup_cors(app)
    app.add_middleware(OperationTraceMiddleware)
    app.add_middleware(DemoAccessMiddleware)
    _setup_static_files(app)
    _register_routers(app)
    return app


app = create_app()