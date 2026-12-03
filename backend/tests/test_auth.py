import pytest
from starlette.websockets import WebSocketDisconnect

from tests.conftest import CSRF, login


def test_login_sets_httponly_cookies(client):
    r = login(client)
    assert r.status_code == 200
    cookies = r.headers.get_list("set-cookie")
    access = next(c for c in cookies if c.startswith("koi_access="))
    refresh = next(c for c in cookies if c.startswith("koi_refresh="))
    assert "HttpOnly" in access and "SameSite=strict" in access
    assert "Path=/api/auth" in refresh
    assert client.get("/api/auth/me").json()["username"] == "pedro"


def test_requires_auth(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/system/history").status_code == 401
    assert client.get("/api/audit").status_code == 401


def test_csrf_header_required(client):
    r = client.post("/api/auth/login", json={"username": "pedro", "password": "x"})
    assert r.status_code == 403


def test_foreign_origin_rejected(client):
    r = client.post(
        "/api/auth/login",
        json={"username": "pedro", "password": "x"},
        headers={**CSRF, "Origin": "https://evil.example"},
    )
    assert r.status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"username": "pedro' OR 1=1--", "password": "x"},
        {"username": "<script>", "password": "x"},
        {"username": "pedro", "password": "x", "role": "admin"},
        {"username": "pedro", "password": "x" * 300},
    ],
)
def test_login_validation(client, body):
    assert client.post("/api/auth/login", json=body, headers=CSRF).status_code == 422


def test_lockout_after_failures(client):
    for _ in range(3):
        assert login(client, "wrong-password").status_code == 401
    # bloqueado: até a senha correta é recusada
    assert login(client).status_code == 401


def test_rate_limit_login(client):
    codes = [login(client, "wrong").status_code for _ in range(6)]
    assert codes[-1] == 429


def test_refresh_rotation_and_reuse_detection(client):
    login(client)
    old_refresh = client.cookies.get("koi_refresh")
    assert client.post("/api/auth/refresh", headers=CSRF).status_code == 200
    assert client.cookies.get("koi_refresh") != old_refresh

    # reapresentar o refresh antigo derruba a sessão
    client.cookies.set("koi_refresh", old_refresh, path="/api/auth")
    assert client.post("/api/auth/refresh", headers=CSRF).status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_logout_revokes_session(client):
    login(client)
    access = client.cookies.get("koi_access")
    assert client.post("/api/auth/logout", headers=CSRF).status_code == 204
    client.cookies.set("koi_access", access)
    assert client.get("/api/auth/me").status_code == 401


def test_audit_records_login(client):
    login(client, "wrong")
    login(client)
    actions = [(e["action"], e["success"]) for e in client.get("/api/audit").json()]
    assert ("auth.login", True) in actions and ("auth.login", False) in actions


def test_security_headers(client):
    r = client.get("/api/health")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_ws_rejects_foreign_origin(client):
    login(client)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/ws/metrics", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_json()
    assert exc.value.code == 1008


def test_ws_rejects_anonymous(client):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
            ws.receive_json()
    assert exc.value.code == 4401


def test_ws_reports_agent_down(client, monkeypatch):
    # os pollers não rodam nos testes: reproduz o que a coleta faz quando o agent não responde
    import asyncio

    from app.services.agent_client import AgentError, get_agent
    from app.services.metrics import hub

    try:
        asyncio.run(get_agent().call("system.snapshot"))
    except AgentError as exc:
        monkeypatch.setattr(hub, "latest", None)
        monkeypatch.setattr(hub, "agent_ok", False)
        monkeypatch.setattr(hub, "agent_error", exc.message)
    login(client)
    with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
        msg = ws.receive_json()
    assert msg == {"type": "agent_status", "ok": False, "error": "agent indisponível"}


def test_unknown_api_route_is_404_not_spa(client, tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>")
    monkeypatch.setenv("KOI_FRONTEND_DIST", str(dist))
    from app.core.config import get_settings
    from app.main import create_app
    from fastapi.testclient import TestClient

    get_settings.cache_clear()
    with TestClient(create_app()) as c:
        assert c.get("/api/nao-existe").status_code == 404
        assert c.get("/qualquer/rota").text == "<html></html>"
        assert "root:" not in c.get("/%2e%2e/%2e%2e/%2e%2e/etc/passwd").text
