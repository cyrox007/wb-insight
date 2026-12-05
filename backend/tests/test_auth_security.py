from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient
from starlette.requests import Request

from core.dependencies import _authorize_control_panel
from core.middleware import auth_middle
from core.session_cookie import clear_refresh_cookie, set_refresh_cookie
from core.session_security import SessionSecurityMiddleware
from settings import config
from utils.jwt import create_access_token, create_refresh_token


USER_ID = "9da81db8-b89f-4aaf-9d9f-087c48b64e3c"


def _request(path: str, token: str, method: str = "GET") -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
            "client": ("test", 1234),
            "server": ("test", 80),
        }
    )


class _FakeResult:
    def __init__(self, role: str, is_active: bool = True):
        self._rows = [SimpleNamespace(role=role, is_active=is_active)]

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(self, role: str, is_active: bool = True):
        self.role = role
        self.is_active = is_active

    async def execute(self, _statement):
        return _FakeResult(self.role, self.is_active)


@pytest.mark.asyncio
async def test_access_token_is_accepted_by_auth_middleware():
    token = create_access_token({"sub": USER_ID})
    request = _request("/dashboard", token)

    await auth_middle(request)

    assert request.state.user["type"] == "access"


@pytest.mark.asyncio
async def test_refresh_token_cannot_be_used_as_access_token():
    token = create_refresh_token({"sub": USER_ID})
    request = _request("/dashboard", token)

    with pytest.raises(HTTPException) as exc_info:
        await auth_middle(request)

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_regular_user_cannot_open_control_panel():
    token = create_access_token({"sub": USER_ID})
    request = _request("/control-panel/users", token)

    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(request, _FakeSession("user"))

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail["error_type"] == "admin_required"


@pytest.mark.asyncio
async def test_manager_can_read_users_but_cannot_mutate_them():
    token = create_access_token({"sub": USER_ID})

    read_request = _request("/control-panel/users", token)
    await _authorize_control_panel(read_request, _FakeSession("manager"))
    assert "manager" in read_request.state.roles

    write_request = _request(
        f"/control-panel/users/{USER_ID}",
        token,
        method="PUT",
    )
    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(write_request, _FakeSession("manager"))
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_support_can_read_users_but_cannot_mutate_them():
    token = create_access_token({"sub": USER_ID})

    read_request = _request("/control-panel/users", token)
    await _authorize_control_panel(read_request, _FakeSession("support"))

    write_request = _request(
        f"/control-panel/users/{USER_ID}",
        token,
        method="PUT",
    )
    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(write_request, _FakeSession("support"))
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_analyst_can_open_staff_control_panel_overview_but_not_user_list():
    token = create_access_token({"sub": USER_ID})

    overview_request = _request("/control-panel/", token)
    await _authorize_control_panel(overview_request, _FakeSession("analyst"))

    users_request = _request("/control-panel/users", token)
    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(users_request, _FakeSession("analyst"))
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_admin_can_open_control_panel():
    token = create_access_token({"sub": USER_ID})
    request = _request("/control-panel/users", token)

    await _authorize_control_panel(request, _FakeSession("admin"))

    assert "admin" in request.state.roles


@pytest.mark.asyncio
async def test_admin_cannot_mutate_roles():
    token = create_access_token({"sub": USER_ID})
    request = _request("/control-panel/roles", token, method="POST")

    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(request, _FakeSession("admin"))

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail["error_type"] == "super_admin_required"


@pytest.mark.asyncio
async def test_super_admin_can_mutate_roles():
    token = create_access_token({"sub": USER_ID})
    request = _request("/control-panel/roles", token, method="POST")

    await _authorize_control_panel(request, _FakeSession("super_admin"))

    assert "super_admin" in request.state.roles


@pytest.mark.asyncio
async def test_inactive_admin_is_rejected():
    token = create_access_token({"sub": USER_ID})
    request = _request("/control-panel/users", token)

    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(
            request,
            _FakeSession("admin", is_active=False),
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail["error_type"] == "user_inactive"


@pytest.mark.asyncio
async def test_admin_cannot_delete_own_account():
    token = create_access_token({"sub": USER_ID})
    request = _request(f"/control-panel/users/{USER_ID}", token, method="DELETE")

    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(request, _FakeSession("admin"))

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["error_type"] == "self_account_deactivation"


@pytest.mark.asyncio
async def test_super_admin_cannot_remove_own_super_admin_role():
    token = create_access_token({"sub": USER_ID})
    request = _request(
        f"/control-panel/roles/{USER_ID}/super_admin",
        token,
        method="DELETE",
    )

    with pytest.raises(HTTPException) as exc_info:
        await _authorize_control_panel(request, _FakeSession("super_admin"))

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["error_type"] == "self_super_admin_removal"


def test_legacy_get_refresh_is_disabled():
    app = FastAPI()
    app.add_middleware(SessionSecurityMiddleware)

    @app.get("/auth/refresh")
    async def legacy_refresh():
        return {"status": "should-not-run"}

    client = TestClient(app)
    response = client.get("/auth/refresh")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_refresh_cookie_uses_production_scope_and_security_flags(monkeypatch):
    monkeypatch.setattr(config, "REFRESH_COOKIE_NAME", "refresh_token")
    monkeypatch.setattr(config, "REFRESH_TOKEN_EXPIRE_DAYS", 7)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    monkeypatch.setattr(config, "COOKIE_SAMESITE", "strict")
    monkeypatch.setattr(config, "COOKIE_DOMAIN", ".example.com")

    response = Response()
    set_refresh_cookie(response, "refresh-secret")
    header = response.headers["set-cookie"].lower()

    assert "refresh_token=refresh-secret" in header
    assert "httponly" in header
    assert "secure" in header
    assert "samesite=strict" in header
    assert "path=/" in header
    assert "domain=.example.com" in header
    assert "max-age=604800" in header


def test_refresh_cookie_clear_uses_same_root_scope(monkeypatch):
    monkeypatch.setattr(config, "REFRESH_COOKIE_NAME", "refresh_token")
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    monkeypatch.setattr(config, "COOKIE_SAMESITE", "lax")
    monkeypatch.setattr(config, "COOKIE_DOMAIN", ".example.com")

    response = Response()
    clear_refresh_cookie(response)
    header = response.headers["set-cookie"].lower()

    assert "refresh_token=" in header
    assert "max-age=0" in header
    assert "path=/" in header
    assert "domain=.example.com" in header
    assert "secure" in header
    assert "httponly" in header


def test_application_has_only_post_refresh_route():
    from app import app

    refresh_contract = app.openapi()["paths"]["/auth/refresh"]

    assert "post" in refresh_contract
    assert "get" not in refresh_contract


def test_demo_bearer_is_separate_from_access_and_refresh():
    from uuid import UUID
    from utils.jwt import create_demo_token, verify_demo_token, verify_token

    uid = UUID(USER_ID)
    first = create_demo_token(uid)
    first_claims = verify_demo_token(first)
    second_claims = verify_demo_token(create_demo_token(uid))
    assert first_claims["sub"] == USER_ID
    assert first_claims["exp"] - first_claims["iat"] == 1800
    assert first_claims["jti"] != second_claims["jti"]
    assert verify_token(first) is None
    assert verify_demo_token(create_access_token({"sub": USER_ID})) is None
    assert verify_demo_token(create_refresh_token({"sub": USER_ID})) is None
    assert verify_token(create_access_token({"sub": USER_ID}))["type"] == "access"


def test_demo_start_and_metadata_omit_cookies_and_keep_diagnostics_off(monkeypatch):
    from datetime import date
    from uuid import UUID

    from core import demo_access
    from core.audit import AuditMiddleware
    from core.operation_trace import OperationTraceMiddleware

    ready = SimpleNamespace(
        user_id=UUID(USER_ID), fixture_version="1.0",
        period_from=date(2026, 8, 25), period_to=date(2026, 11, 22),
    )

    async def check_limit(*args, **kwargs):
        return None

    async def load(user_id=None):
        return ready if user_id in {None, ready.user_id} else None

    async def unexpected(*args, **kwargs):
        pytest.fail("demo request must not persist a body trace or audit event")

    monkeypatch.setattr(demo_access, "_check_limit", check_limit)
    monkeypatch.setattr(demo_access, "_load_installation", load)
    monkeypatch.setattr("core.operation_trace.persist_operation_event", unexpected)
    monkeypatch.setattr("core.audit.persist_audit_event", unexpected)

    app = FastAPI()
    app.include_router(demo_access.router)
    app.add_middleware(AuditMiddleware)
    app.add_middleware(OperationTraceMiddleware)
    app.add_middleware(demo_access.DemoAccessMiddleware)
    client = TestClient(app)
    start = client.post("/demo/start")
    assert start.status_code == 200
    assert start.headers["cache-control"] == "no-store"
    assert "set-cookie" not in start.headers
    assert "refresh_token" not in start.json()
    headers = {"Authorization": f'Bearer {start.json()["access_token"]}'}
    info = client.get("/demo/meta", headers=headers)
    assert info.status_code == 200
    assert info.json()["meta"]["read_only"] is True
    assert info.json()["meta"]["date_from"] == "2026-08-25"
    assert info.headers["cache-control"] == "no-store"
    assert client.head("/demo/meta", headers=headers).content == b""
    assert client.get("/demo/meta").status_code == 401


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/auth/refresh"),
    ("POST", "/dashboard/"),
    ("PUT", "/dashboard/expenses/"),
    ("GET", "/control-panel/users/"),
    ("GET", "/billing/sber/callback"),
    ("POST", "/dashboard/tokens"),
    ("PUT", "/dashboard/plan"),
    ("POST", "/cost-prices/upload"),
    ("POST", "/billing/create-payment"),
])
def test_demo_middleware_denies_routes_outside_allowlist(method, path):
    from uuid import UUID
    from core.demo_access import DemoAccessMiddleware
    from utils.jwt import create_demo_token

    app = FastAPI()

    @app.api_route(path, methods=[method])
    async def disallowed_route():
        pytest.fail("disallowed handler must not receive a demo session")

    app.add_middleware(DemoAccessMiddleware)
    token = create_demo_token(UUID(USER_ID))
    response = TestClient(app).request(
        method, path, headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == "DEMO_READ_ONLY"


def test_demo_start_reuses_public_rate_limit(monkeypatch):
    from core import auth_security, demo_access
    from services.auth_rate_limit_service import RateLimitDecision

    async def limited(request, *, action, ip_rule, **kwargs):
        assert action == "demo-start"
        assert ip_rule.limit > 0 and ip_rule.window_seconds > 0
        return RateLimitDecision(allowed=False, retry_after_seconds=37)

    async def unexpected(*args, **kwargs):
        pytest.fail("rate-limited demo request must not load an installation")

    monkeypatch.setattr(auth_security, "check_auth_rate_limit", limited)
    monkeypatch.setattr(demo_access, "_load_installation", unexpected)
    app = FastAPI()
    app.include_router(demo_access.router)
    app.add_middleware(demo_access.DemoAccessMiddleware)
    response = TestClient(app).post("/demo/start")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "37"
    assert response.headers["cache-control"] == "no-store"
