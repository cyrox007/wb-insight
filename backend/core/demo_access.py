"""Отдельный HTTP-контур демо. Штатная авторизация продавца не используется."""
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from core.auth_security import _check_limit
from core.database import Database
from core.logger import setup_logger
from models.demo_installation import DemoInstallation
from services.auth_rate_limit_service import RateLimitRule
from services.demo_provisioning import load_ready_showcase
from utils.jwt import DEMO_TTL_SECONDS, create_demo_token, verify_demo_token
from utils.responce_helps import response_error, response_success

logger = setup_logger(__name__)
router = APIRouter(prefix="/demo", tags=["Демонстрация"])
_START = "/demo/start"
_READ_PATHS = frozenset({
    "/demo/meta",
    "/dashboard/",
    "/dashboard/charts",
    "/dashboard/sync-status",
    "/dashboard/prices/",
    "/dashboard/stocks/",
    "/dashboard/finance/",
    "/dashboard/ads/",
    "/dashboard/expenses/",
    "/dashboard/unity/",
    "/dashboard/profile/",
})
_NO_STORE = {"Cache-Control": "no-store"}


def _unavailable() -> JSONResponse:
    return JSONResponse(
        response_error(code="DEMO_UNAVAILABLE", message="Демонстрация пока недоступна."),
        status_code=503,
        headers=_NO_STORE,
    )


def _metadata(installation: DemoInstallation) -> dict:
    return {
        "demo": True,
        "read_only": True,
        "fixture_version": installation.fixture_version,
        "date_from": installation.period_from.isoformat(),
        "date_to": installation.period_to.isoformat(),
        "label": "Демонстрационные данные",
    }


def with_demo_metadata(request: Request, payload: dict) -> dict:
    installation = getattr(request.state, "demo_installation", None)
    if installation is not None:
        payload["meta"].update(_metadata(installation))
    return payload


async def _load_installation(user_id: UUID | None = None) -> DemoInstallation | None:
    try:
        async with await Database.get_session() as session:
            return await load_ready_showcase(session, user_id=user_id)
    except (SQLAlchemyError, ConnectionError):
        return None


@router.post("/start")
async def start_demo(request: Request) -> JSONResponse:
    limited = await _check_limit(
        request, action="demo-start", ip_rule=RateLimitRule(limit=12, window_seconds=300),
    )
    if limited is not None:
        limited.headers.update(_NO_STORE)
        return limited
    installation = await _load_installation()
    if installation is None:
        return _unavailable()
    payload = response_success(
        access_token=create_demo_token(installation.user_id),
        token_type="bearer",
        expires_in=DEMO_TTL_SECONDS,
    )
    payload["meta"].update(_metadata(installation))
    return JSONResponse(payload, headers=_NO_STORE)


@router.head("/meta", include_in_schema=False)
@router.get("/meta")
async def demo_meta(request: Request) -> JSONResponse:
    installation = getattr(request.state, "demo_installation", None)
    if installation is None:
        return JSONResponse(
            response_error(code="DEMO_SESSION_REQUIRED", message="Откройте демо ещё раз."),
            status_code=401, headers=_NO_STORE,
        )
    payload = response_success()
    payload["meta"].update(_metadata(installation))
    return JSONResponse(payload, headers=_NO_STORE)


class DemoAccessMiddleware:
    """Отклоняет прочее до роутера, аудита и трассировки тел запросов."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        authorization = Headers(scope=scope).getlist("authorization")
        demo_claims = []
        for header in authorization:
            scheme, _, value = header.partition(" ")
            if scheme.lower() == "bearer" and (claims := verify_demo_token(value.strip())):
                demo_claims.append(claims)

        request = Request(scope)
        path, method = request.url.path, request.method
        is_demo_endpoint = path in {_START, "/demo/meta"}
        if not demo_claims and not is_demo_endpoint:
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        logger.info("request_id=%s demo=true method=%s", request_id, method)

        async def send_demo(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Request-ID"] = request_id
            if method == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        if demo_claims and (len(authorization) != 1 or method not in {"GET", "HEAD"} or path not in _READ_PATHS):
            response = JSONResponse(
                response_error(code="DEMO_READ_ONLY", message="Демо доступно только для чтения."),
                status_code=403,
            )
            await response(scope, receive, send_demo)
            return

        if demo_claims:
            installation = await _load_installation(UUID(demo_claims[0]["sub"]))
            if installation is None:
                await _unavailable()(scope, receive, send_demo)
                return
            request.state.demo_installation = installation
        request.state.demo_request = True
        await self.app(scope, receive, send_demo)
