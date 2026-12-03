"""Hermes: coleta de eventos sem conteúdo, regras e visão geral da tela."""

import asyncio
import json
import time

import pytest
from sqlalchemy import select

from app.database.models import HermesEvent
from app.database.session import dispose_db, sessionmaker
from app.services import docker_metrics, hermes_metrics
from app.services.agent_client import AgentError
from app.services.alert_engine import AlertEngine
from app.services.alert_rules import DEFAULTS, Context, build_rules
from app.services.hermes_metrics import HermesState
from tests.conftest import login

NOW = time.time()


def ev(kind, ago=60, **kw):
    base = dict.fromkeys(("platform", "chars", "api_calls", "duration", "model", "provider", "count", "detail"))
    return {**base, "ts": NOW - ago, "kind": kind, **kw}


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def stored():
    async def inner():
        async with sessionmaker()() as db:
            return [(r.kind, r.ts) for r in (await db.execute(select(HermesEvent).order_by(HermesEvent.ts))).scalars()]
    return run(inner)


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.reply = {"since_seconds": 86400, "events": [], "truncated": False, "unknown": 0,
                      "model": "claude-sonnet-4-5", "provider": "claude-code",
                      "files": {"gateway.log": True, "agent.log": True}}

    async def call(self, op, params=None):
        self.calls.append((op, params))
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent()
    monkeypatch.setattr(hermes_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(hermes_metrics, "hermes_state", HermesState())
    return fake


def test_poll_stores_events_and_model(client, agent):
    agent.reply["events"] = [ev("message_received", 120, platform="telegram"),
                             ev("response_sent", 110, platform="telegram", chars=800, api_calls=2, duration=7.5)]
    state = hermes_metrics.hermes_state
    run(lambda: hermes_metrics.poll_once(state))
    assert agent.calls == [("hermes.events", {"since_seconds": 86400})]
    assert [k for k, _ in stored()] == ["message_received", "response_sent"]
    assert (state.available, state.model, state.provider) == (True, "claude-sonnet-4-5", "claude-code")


def test_incremental_and_dedup(client, agent):
    agent.reply["events"] = [ev("message_received", 300)]
    state = hermes_metrics.hermes_state
    run(lambda: hermes_metrics.poll_once(state))
    agent.reply["events"] = [ev("message_received", 300), ev("response_sent", 10)]
    run(lambda: hermes_metrics.poll_once(state))
    assert 400 <= agent.calls[1][1]["since_seconds"] <= 500
    assert [k for k, _ in stored()] == ["message_received", "response_sent"]


def test_extra_fields_and_invalid_events_dropped(client, agent):
    agent.reply["events"] = [{**ev("message_received"), "user": "Fulano", "text": "segredo"},
                             ev("kind_inventado"), ev("api_call", model="x" * 65), {"ts": None, "kind": "api_call"}]
    run(lambda: hermes_metrics.poll_once(hermes_metrics.hermes_state))
    assert [k for k, _ in stored()] == ["message_received"]


def test_reader_down(client, agent):
    agent.reply = AgentError("hermes_unavailable", "logs do Hermes não encontrados")
    state = hermes_metrics.hermes_state
    run(lambda: hermes_metrics.poll_once(state))
    assert not state.available and state.error == "logs do Hermes não encontrados"


# ---------- regras ----------

def seed(*events):
    async def inner():
        async with sessionmaker()() as db:
            db.add_all(HermesEvent(**e) for e in events)
            await db.commit()
    run(inner)


def test_rule_defaults():
    assert DEFAULTS["hermes_provider_errors"] == {"enabled": True, "threshold": 5, "window": 900}
    assert DEFAULTS["hermes_telegram_errors"] == {"enabled": True, "threshold": 3, "window": 600}


def test_load_hermes_and_rules_fire(client):
    seed(*[ev("provider_rate_limit", 60 + i) for i in range(4)], ev("provider_error", 30),
         *[ev("telegram_error", 20 + i, platform="telegram") for i in range(3)],
         ev("provider_error", 5000))  # fora da janela

    async def scenario():
        eng = AlertEngine(build_rules())
        load = await eng.load_hermes(NOW)
        c = Context(now=NOW, system=None, agent_ok=True, docker=None, services=None)
        c.hermes = load
        await eng.evaluate(c)
        return load, await eng.summary()

    load, summary = run(scenario)
    assert load == {"provider_errors": 5, "telegram_errors": 3}
    assert summary["by_category"] == {"hermes": 2}


# ---------- visão geral ----------

def test_overview(client, agent, monkeypatch):
    seed(ev("gateway_starting", 7200), ev("gateway_running", 7190, count=2), ev("platform_connected", 7180, platform="telegram"),
         ev("message_received", 600, platform="telegram"),
         ev("response_sent", 590, platform="telegram", chars=800, api_calls=2, duration=8.0),
         ev("response_sent", 300, platform="telegram", chars=100, api_calls=1, duration=4.0),
         ev("provider_rate_limit", 200), ev("api_call", 100, model="claude-sonnet-4-5", provider="claude-code"))
    st = hermes_metrics.hermes_state
    st.available, st.model, st.provider, st.last_poll = True, "claude-sonnet-4-5", "claude-code", NOW
    monkeypatch.setattr(docker_metrics.docker_state, "available", True)
    monkeypatch.setattr(docker_metrics.docker_state, "containers", [
        {"name": "hermes", "running": True, "state": "running", "health": "-", "started_at": "2026-12-01T14:19:33Z",
         "restart_count": 0, "stats": {"cpu_percent": 3.2, "mem_used": 300.0, "mem_limit": 2000.0}}])
    login(client)
    body = client.get("/api/hermes").json()
    assert body["container"]["running"] is True and body["container"]["stats"]["cpu_percent"] == 3.2
    assert body["gateway"]["state"] == "running" and body["gateway"]["platforms"] == 2
    assert (body["model"], body["provider"]) == ("claude-sonnet-4-5", "claude-code")
    assert body["last_activity"] == pytest.approx(NOW - 300, abs=1)
    a = body["activity_24h"]
    assert (a["received"], a["responses"], a["provider_errors"], a["avg_response_seconds"]) == (1, 2, 1, 6.0)
    assert [r["ts"] for r in body["restarts"]] == [pytest.approx(NOW - 7200, abs=1)]
    assert body["timeline"][0]["kind"] == "api_call" and len(body["hourly"]) in (24, 25)
    assert "Fulano" not in json.dumps(body)


def test_gateway_state_after_shutdown(client, agent):
    seed(ev("gateway_running", 600, count=2), ev("gateway_shutdown", 100))
    hermes_metrics.hermes_state.available = True
    login(client)
    assert client.get("/api/hermes").json()["gateway"]["state"] == "stopped"


def test_requires_login(client):
    assert client.get("/api/hermes").status_code == 401
