"""Limites editáveis, eventos de segurança, aba Autenticação e linha do tempo de atividade."""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.security import hash_password
from app.database.models import (
    Alert,
    AlertRuleSetting,
    AlertTransition,
    AuditLog,
    SecurityEvent,
    SecurityEventTransition,
    ServiceEvent,
    User,
)
from app.database.session import dispose_db, sessionmaker
from app.services import alert_engine
from app.services.alert_engine import AlertEngine
from app.services.alert_rules import build_rules
from tests.conftest import CSRF, PASSWORD, login

NOW = int(time.time())


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def add(*rows):
    async def inner():
        async with sessionmaker()() as db:
            db.add_all(rows)
            await db.commit()
            return [r.id for r in rows if hasattr(r, "id")]
    return run(inner)


def rows(model, *where):
    async def inner():
        async with sessionmaker()() as db:
            return list((await db.execute(select(model).where(*where))).scalars())
    return run(inner)


@pytest.fixture
def engine(monkeypatch):
    eng = AlertEngine(build_rules(), lambda ov: build_rules(overrides=ov))
    monkeypatch.setattr(alert_engine, "_engine", eng)
    return eng


def viewer_login(client):
    add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
    assert client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF).status_code == 200


def event(**kw):
    base = dict(dedup_key="auth_failures:100.64.0.7", source="koi-control", type="auth_failures", severity="high",
                asset="100.64.0.7", title="Tentativas repetidas de login no koi-control", description="6 falhas",
                evidence=json.dumps({"failures": 6}), rule="auth_failures", state="new", first_seen=NOW,
                last_seen=NOW, occurrences=1)
    return SecurityEvent(**{**base, **kw})


# ---------- limites editáveis ----------

def test_rules_expose_params_and_editable_fields(client, engine):
    login(client)
    rules = {r["id"]: r for r in client.get("/api/alerts/rules").json()}
    assert rules["cpu_high"]["params"] == {"enabled": True, "fire_at": 90, "clear_at": 80, "fire_after": 300, "clear_after": 300}
    assert rules["cpu_high"]["editable"] == ["clear_after", "clear_at", "enabled", "fire_after", "fire_at"]
    assert rules["service_failed"]["editable"] == ["enabled"]


def test_admin_updates_rule_and_change_is_persisted_audited_and_applied(client, engine):
    login(client)
    r = client.put("/api/alerts/rules/cpu_high", json={"fire_at": 95, "clear_at": 70}, headers=CSRF)
    assert r.status_code == 200 and r.json()["params"]["fire_at"] == 95 and "> 95%" in r.json()["limits"]
    assert engine.rules["cpu_high"].params["fire_at"] == 95
    [row] = rows(AlertRuleSetting)
    assert json.loads(row.params)["clear_at"] == 70 and row.updated_by == "pedro"
    [audit] = rows(AuditLog, AuditLog.action == "alert.rule.update")
    detail = json.loads(audit.detail)
    assert detail["before"]["fire_at"] == 90 and detail["after"]["fire_at"] == 95 and audit.target == "cpu_high"
    # segunda edição parte da primeira, não dos padrões
    client.put("/api/alerts/rules/cpu_high", json={"enabled": False}, headers=CSRF)
    [row] = rows(AlertRuleSetting)
    assert json.loads(row.params) == {"enabled": False, "fire_at": 95.0, "clear_at": 70.0, "fire_after": 300, "clear_after": 300}


@pytest.mark.parametrize("rule_id,body,code", [
    ("cpu_high", {"fire_at": 50}, 422),
    ("cpu_high", {"threshold": 2}, 422),
    ("cpu_high", {}, 422),
    ("nao_existe", {"enabled": False}, 404),
    ("cpu_high", {"fire_at": "95"}, 422),
])
def test_rule_update_validation(client, engine, rule_id, body, code):
    login(client)
    assert client.put(f"/api/alerts/rules/{rule_id}", json=body, headers=CSRF).status_code == code
    assert rows(AlertRuleSetting) == []


def test_viewer_cannot_update_rules_and_csrf_required(client, engine):
    login(client)
    assert client.put("/api/alerts/rules/cpu_high", json={"enabled": False}).status_code == 403
    client.post("/api/auth/logout", headers=CSRF)
    viewer_login(client)
    assert client.put("/api/alerts/rules/cpu_high", json={"enabled": False}, headers=CSRF).status_code == 403


# ---------- eventos de segurança ----------

@pytest.mark.parametrize("url", ["/api/security/events", "/api/security/events/1", "/api/security/auth"])
def test_security_is_admin_only(client, engine, url):
    assert client.get(url).status_code == 401
    viewer_login(client)
    assert client.get(url).status_code == 403


def test_list_and_detail(client, engine):
    [aid] = add(Alert(dedup_key="auth_failures:100.64.0.7", rule="auth_failures", category="security", severity="high",
                      asset="100.64.0.7", title="t", description="d", state="open", occurrences=1, opened_at=NOW,
                      last_seen_at=NOW))
    ids = add(event(alert_id=aid), event(dedup_key="x:1", asset="1", state="resolved"))
    add(SecurityEventTransition(event_id=ids[0], ts=NOW, actor="sistema", from_state=None, to_state="new"))
    login(client)
    assert [e["asset"] for e in client.get("/api/security/events").json()] == ["100.64.0.7"]
    assert len(client.get("/api/security/events?state=all").json()) == 2
    assert [e["asset"] for e in client.get("/api/security/events?state=closed").json()] == ["1"]
    body = client.get(f"/api/security/events/{ids[0]}").json()
    assert body["evidence"] == {"failures": 6} and body["alert"] == {"id": aid, "state": "open"}
    assert body["transitions"][0]["to_state"] == "new"
    assert client.get("/api/security/events/9999").status_code == 404


@pytest.mark.parametrize("start,target,code", [
    ("new", "investigating", 200), ("new", "resolved", 200), ("new", "false_positive", 200),
    ("investigating", "resolved", 200), ("resolved", "investigating", 200),
    ("new", "new", 409), ("resolved", "false_positive", 409),
])
def test_state_transitions(client, engine, start, target, code):
    [eid] = add(event(state=start))
    login(client)
    r = client.post(f"/api/security/events/{eid}/state", json={"state": target, "note": "ok"}, headers=CSRF)
    assert r.status_code == code
    if code == 200:
        assert r.json()["state"] == target and r.json()["transitions"][-1]["actor"] == "pedro"
        [audit] = rows(AuditLog, AuditLog.action == "security.event.state")
        assert json.loads(audit.detail) == {"from": start, "to": target, "note": "ok"}


@pytest.mark.parametrize("body", [{"state": "apagado"}, {"state": "resolved", "note": "x" * 201}, {"state": "resolved", "x": 1}])
def test_state_body_validated(client, engine, body):
    [eid] = add(event())
    login(client)
    assert client.post(f"/api/security/events/{eid}/state", json=body, headers=CSRF).status_code == 422


# ---------- aba Autenticação ----------

def test_auth_overview_by_ip_hides_unknown_usernames(client, engine):
    old = datetime.now(UTC) - timedelta(hours=30)
    add(AuditLog(actor="minhasenha123", action="auth.login", success=False, ip="100.64.0.7",
                 detail=json.dumps({"reason": "bad_credentials"})),
        AuditLog(actor="pedro", action="auth.login", success=False, ip="100.64.0.7", detail=json.dumps({"reason": "locked"})),
        AuditLog(actor="pedro", action="auth.refresh_reuse", success=False, ip="100.64.0.8"),
        AuditLog(actor="pedro", action="auth.logout", success=True, ip="100.64.0.8"),
        AuditLog(ts=old, actor="pedro", action="auth.login", success=False, ip="100.64.0.9"),
        AuditLog(actor="pedro", action="docker.logs.read", success=True, ip="100.64.0.8"))
    login(client)  # o próprio login de teste também entra (sucesso, IP do testclient)
    body = client.get("/api/security/auth?hours=24").json()
    by_ip = {r["ip"]: r for r in body["by_ip"]}
    assert by_ip["100.64.0.7"]["failures"] == 2 and by_ip["100.64.0.7"]["successes"] == 0
    assert by_ip["100.64.0.8"]["failures"] == 1 and "100.64.0.9" not in by_ip
    actors = [r["actor"] for r in body["recent"]]
    assert "minhasenha123" not in json.dumps(body) and "(usuário inexistente)" in actors
    assert all(r["action"] != "docker.logs.read" for r in body["recent"])
    assert client.get("/api/security/auth?hours=0").status_code == 422
    assert client.get("/api/security/auth?hours=169").status_code == 422


# ---------- atividade ----------

def seed_activity():
    [aid] = add(Alert(dedup_key="cpu_high:host", rule="cpu_high", category="infrastructure", severity="warning",
                      asset="host", title="CPU alta", description="d", state="open", occurrences=1, opened_at=NOW - 30,
                      last_seen_at=NOW - 30))
    [eid] = add(event())
    add(ServiceEvent(ts=NOW - 40, unit="ssh.service", kind="failed", detail="exit-code"),
        AlertTransition(alert_id=aid, ts=NOW - 30, actor="sistema", from_state=None, to_state="open"),
        SecurityEventTransition(event_id=eid, ts=NOW - 20, actor="sistema", from_state=None, to_state="new"),
        AuditLog(ts=datetime.fromtimestamp(NOW - 10, UTC), actor="pedro", action="alert.ack", success=True,
                 target=str(aid), ip="100.64.0.7"))


def test_activity_admin_sees_three_labelled_categories_in_order(client, engine):
    seed_activity()
    login(client)
    items = client.get("/api/activity?category=all&before=" + str(NOW - 5)).json()["items"]
    assert [(i["category"], i["kind"]) for i in items] == [
        ("audit", "alert.ack"), ("security", "security.new"), ("operational", "alert.open"),
        ("operational", "service.failed")]
    assert items[2]["title"] == "CPU alta · host" and items[3]["title"] == "ssh.service"


def test_activity_filters_and_paginates(client, engine):
    seed_activity()
    login(client)
    ops = client.get(f"/api/activity?category=operational&before={NOW - 5}").json()
    assert {i["category"] for i in ops["items"]} == {"operational"}
    page = client.get(f"/api/activity?category=all&limit=2&before={NOW - 5}").json()
    assert len(page["items"]) == 2 and page["next_before"] == page["items"][-1]["ts"]
    rest = client.get(f"/api/activity?category=all&limit=10&before={page['next_before']}").json()["items"]
    assert [i["kind"] for i in rest] == ["alert.open", "service.failed"]


def test_viewer_sees_only_operational_activity(client, engine):
    seed_activity()
    viewer_login(client)
    items = client.get(f"/api/activity?before={NOW - 5}").json()["items"]
    assert items and {i["category"] for i in items} == {"operational"}
    assert client.get("/api/activity?category=security").status_code == 403
    assert client.get("/api/activity?category=audit").status_code == 403


@pytest.mark.parametrize("query", ["category=x", "limit=0", "limit=501", "before=abc"])
def test_activity_validates(client, engine, query):
    login(client)
    assert client.get(f"/api/activity?{query}").status_code == 422


def test_activity_audit_detail_is_readable(client, engine):
    add(AuditLog(ts=datetime.fromtimestamp(NOW - 10, UTC), actor="pedro", action="alert.rule.update", success=True,
                 target="cpu_high", detail=json.dumps({"before": {"fire_at": 90}, "after": {"fire_at": 95}})),
        AuditLog(ts=datetime.fromtimestamp(NOW - 9, UTC), actor="pedro", action="auth.login", success=True,
                 target="abc123sessao", ip="100.64.0.7"))
    login(client)
    items = {i["kind"]: i for i in client.get(f"/api/activity?category=audit&before={NOW - 5}").json()["items"]}
    assert items["alert.rule.update"]["detail"] == 'before={"fire_at": 90}, after={"fire_at": 95}'
    assert items["auth.login"]["title"] == "koi-control" and "abc123sessao" not in json.dumps(items)
