import asyncio
import json
import time

import pytest
from sqlalchemy import select

from app.core.security import hash_password
from app.database.models import Alert, AlertTransition, AuditLog, User
from app.database.session import dispose_db, sessionmaker
from app.services import alert_engine
from app.services.alert_engine import AlertEngine
from app.services.alert_rules import Observation, build_rules
from tests.conftest import CSRF, PASSWORD, login

NOW = int(time.time())  # a poda de 90 dias roda no lifespan: datas realistas


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def seed(*alerts):
    async def inner():
        async with sessionmaker()() as db:
            ids = []
            for kw in alerts:
                a = Alert(**{"rule": "cpu_high", "category": "infrastructure", "severity": "warning", "asset": "host",
                             "title": "CPU alta", "description": "CPU em 95%", "state": "open",
                             "evidence": json.dumps({"percent": 95.0}), "occurrences": 1, "opened_at": NOW,
                             "last_seen_at": NOW, **kw})
                a.dedup_key = kw.get("dedup_key", f"{a.rule}:{a.asset}")
                db.add(a)
                await db.flush()
                db.add(AlertTransition(alert_id=a.id, ts=NOW, actor="sistema", from_state=None, to_state=a.state))
                ids.append(a.id)
            await db.commit()
            return ids
    return run(inner)


@pytest.fixture
def engine(monkeypatch):
    eng = AlertEngine(build_rules())
    monkeypatch.setattr(alert_engine, "_engine", eng)
    return eng


def viewer_login(client):
    async def inner():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    run(inner)
    assert client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF).status_code == 200


def audit(action):
    async def inner():
        async with sessionmaker()() as db:
            return list((await db.execute(select(AuditLog).where(AuditLog.action == action))).scalars())
    return run(inner)


# ---------- leitura ----------

@pytest.mark.parametrize("url", ["/api/alerts", "/api/alerts/summary", "/api/alerts/rules", "/api/alerts/1"])
def test_anonymous_gets_401(client, engine, url):
    assert client.get(url).status_code == 401


def test_list_filters_by_state_and_category(client, engine):
    seed({"asset": "a"}, {"asset": "b", "state": "acknowledged"},
         {"asset": "c", "state": "resolved", "resolved_at": NOW, "resolved_by": "sistema"},
         {"asset": "d", "category": "docker", "rule": "container_down", "severity": "critical"})
    login(client)
    assert {a["asset"] for a in client.get("/api/alerts").json()} == {"a", "b", "d"}
    assert [a["asset"] for a in client.get("/api/alerts?state=resolved").json()] == ["c"]
    assert len(client.get("/api/alerts?state=all").json()) == 4
    assert [a["asset"] for a in client.get("/api/alerts?category=docker").json()] == ["d"]
    assert all(a["evidence"] == {"percent": 95.0} for a in client.get("/api/alerts").json())


@pytest.mark.parametrize("query", ["state=x", "category=x", "limit=0", "limit=501"])
def test_list_validates(client, engine, query):
    login(client)
    assert client.get(f"/api/alerts?{query}").status_code == 422


def test_detail_has_evidence_and_transitions(client, engine):
    [aid] = seed({})
    login(client)
    body = client.get(f"/api/alerts/{aid}").json()
    assert body["evidence"] == {"percent": 95.0} and body["condition_active"] is False
    assert body["transitions"] == [{"ts": NOW, "actor": "sistema", "from_state": None, "to_state": "open", "note": None}]
    assert client.get("/api/alerts/9999").status_code == 404


def test_summary_and_rules(client, engine):
    seed({}, {"asset": "x", "severity": "critical", "category": "docker"})
    login(client)
    assert client.get("/api/alerts/summary").json() == {
        "active": 2, "by_severity": {"warning": 1, "critical": 1}, "by_category": {"infrastructure": 1, "docker": 1}}
    rules = {r["id"]: r for r in client.get("/api/alerts/rules").json()}
    assert rules["cpu_high"]["severity"] == "warning" and rules["cpu_high"]["fire_after"] == 300
    from app.services.alert_rules import DEFAULTS
    assert "90%" in rules["cpu_high"]["limits"] and set(rules) == set(DEFAULTS)


def test_viewer_reads_but_cannot_act(client, engine):
    [aid] = seed({})
    viewer_login(client)
    assert client.get("/api/alerts").status_code == 200
    assert client.post(f"/api/alerts/{aid}/ack", json={}, headers=CSRF).status_code == 403
    assert client.post(f"/api/alerts/{aid}/resolve", json={}, headers=CSRF).status_code == 403


# ---------- ações ----------

def test_ack_requires_csrf(client, engine):
    [aid] = seed({})
    login(client)
    assert client.post(f"/api/alerts/{aid}/ack", json={}).status_code == 403


def test_ack_records_transition_and_audit(client, engine):
    [aid] = seed({})
    login(client)
    r = client.post(f"/api/alerts/{aid}/ack", json={"note": "olhando\x1b[31m agora"}, headers=CSRF)
    assert r.status_code == 200 and r.json()["state"] == "acknowledged" and r.json()["acknowledged_by"] == "pedro"
    assert r.json()["transitions"][-1]["note"] == "olhando agora"
    [row] = audit("alert.ack")
    assert (row.actor, row.target, row.success) == ("pedro", str(aid), True)
    assert client.post(f"/api/alerts/{aid}/ack", json={}, headers=CSRF).status_code == 409


def test_resolve_blocked_while_condition_active(client, engine):
    [aid] = seed({})
    engine.last_obs["cpu_high:host"] = Observation("host", True, False, "warning", "x", {})
    login(client)
    r = client.post(f"/api/alerts/{aid}/resolve", json={}, headers=CSRF)
    assert r.status_code == 409 and "ativa" in r.json()["detail"]


def test_resolve_when_condition_gone(client, engine):
    [aid] = seed({"state": "acknowledged"})
    engine.last_obs["cpu_high:host"] = Observation("host", False, False, "warning", "x", {})
    engine.trackers["cpu_high:host"] = None  # qualquer valor: precisa ser esquecido
    login(client)
    r = client.post(f"/api/alerts/{aid}/resolve", json={"note": "falso alarme"}, headers=CSRF)
    assert r.status_code == 200 and r.json()["state"] == "resolved" and r.json()["resolved_by"] == "pedro"
    assert "cpu_high:host" not in engine.trackers
    [row] = audit("alert.resolve")
    assert json.loads(row.detail) == {"note": "falso alarme", "rule": "cpu_high", "asset": "host"}
    assert client.post(f"/api/alerts/{aid}/resolve", json={}, headers=CSRF).status_code == 409


@pytest.mark.parametrize("body", [{"note": "x" * 201}, {"note": 1}, {"extra": True}])
def test_action_body_validated(client, engine, body):
    [aid] = seed({})
    login(client)
    assert client.post(f"/api/alerts/{aid}/ack", json=body, headers=CSRF).status_code == 422


def test_ws_sends_alert_summary(client, engine):
    seed({"severity": "critical"})
    run(engine.refresh_summary)  # o motor (em segundo plano em produção) atualiza o cache
    login(client)
    with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
        # "alerts" fecha o bloco inicial (snapshot/agent_status só vem se já houve coleta)
        for _ in range(6):
            alerts = ws.receive_json()
            if alerts["type"] == "alerts":
                break
    assert alerts["data"]["active"] == 1 and alerts["data"]["by_severity"] == {"critical": 1}
