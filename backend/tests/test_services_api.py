import asyncio
import json
import re
import time

import pytest
from koi_shared import OPS
from koi_shared.validators import SERVICE_UNIT_PATTERN
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import hash_password
from app.database.models import ServiceEvent, User
from app.database.session import dispose_db, sessionmaker
from app.services import service_metrics
from app.services.agent_client import AgentError
from app.services.service_metrics import ServiceState, transitions
from tests.conftest import CSRF, PASSWORD, login

SECRET = "SEGREDO-NO-UNIT-FILE-31"
HIGH = {"ssh.service", "docker.service"}


def svc(unit="ssh.service", active="active", restarts=0, since=1000.0, **extra):
    return {"unit": unit, "description": "OpenBSD Secure Shell server", "load": "loaded", "active": active,
            "sub": "running" if active == "active" else "dead", "enabled": "disabled", "main_pid": 42,
            "exit_code": None, "exit_status": 0, "result": "success", "restarts": restarts,
            "active_since": since, "inactive_since": None, "triggered_by": ["ssh.socket"], **extra}


def units(*rows):
    return {r["unit"]: r for r in rows}


def kinds(events):
    return [(e["unit"], e["kind"]) for e in events]


# ---------- transições ----------

def test_first_reading_has_no_events():
    assert transitions(None, units(svc(active="failed")), HIGH) == []


def test_failed_and_recovered():
    failed = svc("app.service", active="failed", result="exit-code", exit_code="exited", exit_status=203)
    evs = transitions(units(svc("app.service")), units(failed), HIGH)
    assert kinds(evs) == [("app.service", "failed")] and "203" in evs[0]["detail"]
    assert kinds(transitions(units(failed), units(svc("app.service")), HIGH)) == [("app.service", "recovered")]


def test_restarted_by_counter_and_by_new_active_since():
    assert kinds(transitions(units(svc(restarts=1)), units(svc(restarts=3)), HIGH)) == [("ssh.service", "restarted")]
    assert kinds(transitions(units(svc(since=1000.0)), units(svc(since=2000.0)), HIGH)) == [("ssh.service", "restarted")]
    # contador zerado por um restart manual não gera evento de contador, mas o active_since mudou
    assert kinds(transitions(units(svc(restarts=5, since=1.0)), units(svc(restarts=0, since=2.0)), HIGH)) == \
        [("ssh.service", "restarted")]


def test_stopped_and_started_only_for_highlights():
    stopped = svc(active="inactive", since=None)
    assert kinds(transitions(units(svc()), units(stopped), HIGH)) == [("ssh.service", "stopped")]
    assert kinds(transitions(units(stopped), units(svc()), HIGH)) == [("ssh.service", "started")]
    other = svc("cron.service")
    assert transitions(units(other), units({**other, "active": "inactive"}), HIGH) == []


def test_new_or_vanished_units_have_no_events():
    assert transitions(units(svc()), units(svc(), svc("novo.service", active="failed")), HIGH) == []
    assert transitions(units(svc(), svc("velho.service")), units(svc()), HIGH) == []


def test_none_restarts_never_count():
    assert transitions(units(svc("x.socket", restarts=None)), units(svc("x.socket", restarts=None)), HIGH) == []


# ---------- poller ----------

class FakeAgent:
    def __init__(self, rows):
        self.reply = {"ts": 1.0, "truncated": False, "services": rows}

    async def call(self, op, params=None):
        assert op == "services.list"
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent([svc(), svc("docker.service", restarts=2), svc("cron.service", active="inactive", since=None),
                      svc("old.service", active="inactive", load="not-loaded", since=None)])
    monkeypatch.setattr(service_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(service_metrics, "service_state", ServiceState())
    return fake


def run_db(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def test_summary_counts_loaded_units(client, agent):
    state = service_metrics.service_state
    run_db(lambda: service_metrics.poll_once(state))
    assert state.summary() == {"total": 3, "active": 2, "failed": 0, "inactive": 1, "not_loaded": 1}


def test_poll_drops_extra_fields_and_invalid_items(client, agent):
    agent.reply["services"] = [svc(Environment=f"TOKEN={SECRET}", ExecStart=SECRET),
                               svc("-rf.service"), svc("x.service", description="d" * 129)]
    state = service_metrics.service_state
    run_db(lambda: service_metrics.poll_once(state))
    snap = state.snapshot()
    assert [s["unit"] for s in snap["services"]] == ["ssh.service"]
    assert SECRET not in json.dumps(snap)


def test_poll_records_transitions_in_db(client, agent):
    state = service_metrics.service_state

    async def scenario():
        await service_metrics.poll_once(state)  # base
        agent.reply["services"] = [svc(active="failed", result="exit-code"), svc("docker.service", restarts=3),
                                   svc("cron.service", active="inactive", since=None)]
        await service_metrics.poll_once(state)
        return await service_metrics.events(None, 100)

    evs = run_db(scenario)
    assert {(e["unit"], e["kind"]) for e in evs} == {("ssh.service", "failed"), ("docker.service", "restarted")}


def test_agent_down_keeps_previous_base(client, agent):
    state = service_metrics.service_state

    async def scenario():
        await service_metrics.poll_once(state)
        good = agent.reply
        agent.reply = AgentError("unavailable", "agent fora do ar")
        await service_metrics.poll_once(state)
        assert not state.available and state.error == "agent fora do ar"
        agent.reply = good
        await service_metrics.poll_once(state)  # mesma leitura: nada mudou, nenhum evento
        return await service_metrics.events(None, 100)

    assert run_db(scenario) == []


def test_prune_removes_events_older_than_30_days(client):
    async def scenario():
        async with sessionmaker()() as db:
            db.add(ServiceEvent(ts=int(time.time()) - 31 * 86400, unit="a.service", kind="failed", detail=None))
            db.add(ServiceEvent(ts=int(time.time()) - 29 * 86400, unit="b.service", kind="failed", detail=None))
            await db.commit()
        await service_metrics.prune_events()
        async with sessionmaker()() as db:
            return (await db.execute(select(ServiceEvent.unit))).scalars().all()

    assert run_db(scenario) == ["b.service"]


# ---------- rotas ----------

def test_routes_require_login(client):
    assert client.get("/api/services").status_code == 401
    assert client.get("/api/services/events").status_code == 401


def test_list_route_with_highlights(client, agent):
    run_db(lambda: service_metrics.poll_once(service_metrics.service_state))
    login(client)
    body = client.get("/api/services").json()
    assert body["available"] and body["summary"]["active"] == 2
    assert "koi-agent.service" in body["highlights"] and "ssh.socket" in body["highlights"]
    assert {s["unit"] for s in body["services"]} == {"ssh.service", "docker.service", "cron.service", "old.service"}


def test_list_route_503_when_agent_down(client, agent):
    agent.reply = AgentError("systemd_unavailable", "systemd indisponível: x")
    run_db(lambda: service_metrics.poll_once(service_metrics.service_state))
    login(client)
    r = client.get("/api/services")
    assert r.status_code == 503 and r.json()["detail"] == "systemd indisponível: x"


def test_viewer_can_read(client, agent):
    async def seed():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    run_db(seed)
    run_db(lambda: service_metrics.poll_once(service_metrics.service_state))
    assert client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF).status_code == 200
    assert client.get("/api/services").status_code == 200
    assert client.get("/api/services/events?unit=ssh.service").status_code == 200


def test_events_route_filters_and_orders(client):
    now = int(time.time())

    async def seed():
        async with sessionmaker()() as db:
            for i, unit in enumerate(["a.service", "b.service", "a.service"]):
                db.add(ServiceEvent(ts=now + i, unit=unit, kind="restarted", detail=f"n{i}"))
            await db.commit()
    run_db(seed)
    login(client)
    body = client.get("/api/services/events?unit=a.service").json()
    assert [e["detail"] for e in body] == ["n2", "n0"]
    assert len(client.get("/api/services/events?limit=1").json()) == 1


@pytest.mark.parametrize("query", ["unit=-rf.service", "unit=../x.service", "unit=x.mount", "unit=a%20b.service",
                                   "limit=0", "limit=501", "limit=x"])
def test_events_route_validates(client, query):
    login(client)
    assert client.get(f"/api/services/events?{query}").status_code == 422


def test_ws_sends_services_without_secrets(client, agent):
    agent.reply["services"] = [svc(ExecStart=SECRET)]
    run_db(lambda: service_metrics.poll_once(service_metrics.service_state))
    login(client)
    with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
        msgs = [ws.receive_json() for _ in range(4)]
    services = next(m for m in msgs if m["type"] == "services")
    assert services["data"]["services"][0]["unit"] == "ssh.service"
    assert SECRET not in json.dumps(msgs)


def test_default_highlights_are_valid_units():
    assert all(re.match(SERVICE_UNIT_PATTERN, u) for u in get_settings().services_highlight)


def test_contract():
    assert not OPS["services.list"].mutating
