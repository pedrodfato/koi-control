"""IP do cliente atrás do Tailscale Serve (X-Forwarded-For), com validação."""

import pytest
from starlette.requests import Request

from app.core import deps
from app.core.config import get_settings


def request(headers=None, peer="172.18.0.1"):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "headers": raw, "client": (peer, 5555), "method": "GET", "path": "/"})


@pytest.fixture(autouse=True)
def fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_without_header_uses_peer():
    assert deps.client_ip(request()) == "172.18.0.1"


@pytest.mark.parametrize("xff,expected", [
    ("100.101.102.103", "100.101.102.103"),
    ("100.101.102.103, 10.0.0.1", "100.101.102.103"),
    (" fd7a:115c:a1e0::1 ", "fd7a:115c:a1e0::1"),
])
def test_uses_first_forwarded_address(xff, expected):
    assert deps.client_ip(request({"X-Forwarded-For": xff})) == expected


@pytest.mark.parametrize("xff", ["", "nao-e-ip", "1.2.3.4:80", "<script>", "999.1.1.1", "a" * 300])
def test_invalid_forwarded_value_falls_back_to_peer(xff):
    assert deps.client_ip(request({"X-Forwarded-For": xff})) == "172.18.0.1"


def test_can_be_disabled(monkeypatch):
    monkeypatch.setenv("KOI_TRUST_PROXY_HEADERS", "false")
    get_settings.cache_clear()
    assert deps.client_ip(request({"X-Forwarded-For": "100.1.1.1"})) == "172.18.0.1"


def test_login_audit_records_forwarded_ip(client):
    from tests.conftest import CSRF
    from tests.test_alerts_api import audit
    client.post("/api/auth/login", json={"username": "pedro", "password": "errada-123456"},
                headers={**CSRF, "X-Forwarded-For": "100.64.0.7"})
    [row] = audit("auth.login")
    assert row.ip == "100.64.0.7" and row.success is False


def test_rate_limit_is_per_forwarded_ip(client):
    from tests.conftest import CSRF
    body = {"username": "ninguem", "password": "errada-123456"}
    codes_a = [client.post("/api/auth/login", json=body, headers={**CSRF, "X-Forwarded-For": "100.64.0.1"}).status_code
               for _ in range(12)]
    assert 429 in codes_a
    other = client.post("/api/auth/login", json=body, headers={**CSRF, "X-Forwarded-For": "100.64.0.2"})
    assert other.status_code == 401  # outro IP não herda o bloqueio do primeiro
