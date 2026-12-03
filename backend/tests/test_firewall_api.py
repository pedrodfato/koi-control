"""Firewall: coleta agregada por minuto, regra de varredura e aba Firewall."""

import asyncio
import time

import pytest
from sqlalchemy import select

from app.database.models import UfwBlockMinute
from app.database.session import dispose_db, sessionmaker
from app.services import ufw_metrics
from app.services.agent_client import AgentError
from app.services.alert_engine import AlertEngine
from app.services.alert_rules import DEFAULTS, Context, build_rules
from app.services.ufw_metrics import UfwState
from tests.conftest import login

NOW = time.time()
MIN = int(NOW // 60) * 60


def blk(src="45.12.0.9", dport=8443, proto="TCP", ts=None):
    return {"ts": ts if ts is not None else NOW - 30, "src": src, "dst": "10.0.0.2", "proto": proto, "dport": dport,
            "iface": "eth0"}


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def stored():
    async def inner():
        async with sessionmaker()() as db:
            rows = (await db.execute(select(UfwBlockMinute))).scalars()
            return sorted((r.src, r.proto, r.dport, r.count) for r in rows)
    return run(inner)


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.reply = {"since_seconds": 3600, "truncated": False, "unparsed": 0, "events": []}

    async def call(self, op, params=None):
        self.calls.append((op, params))
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent()
    monkeypatch.setattr(ufw_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(ufw_metrics, "ufw_state", UfwState())
    return fake


def test_poll_aggregates_per_minute_source_and_port(client, agent):
    agent.reply["events"] = [blk(), blk(), blk(dport=22), blk(proto="ICMP", dport=None), blk(src="1.2.3.4")]
    state = ufw_metrics.ufw_state
    run(lambda: ufw_metrics.poll_once(state))
    assert agent.calls == [("journal.ufw_blocks", {"since_seconds": 3600, "limit": 5000})]
    assert stored() == [("1.2.3.4", "TCP", 8443, 1), ("45.12.0.9", "ICMP", -1, 1), ("45.12.0.9", "TCP", 22, 1),
                        ("45.12.0.9", "TCP", 8443, 2)]


def test_overlap_is_not_counted_twice(client, agent):
    agent.reply["events"] = [blk(ts=NOW - 100)]
    state = ufw_metrics.ufw_state
    run(lambda: ufw_metrics.poll_once(state))
    agent.reply["events"] = [blk(ts=NOW - 100), blk(ts=NOW - 10)]  # a segunda leitura repete a primeira
    run(lambda: ufw_metrics.poll_once(state))
    assert sum(c for *_, c in stored()) == 2


def test_invalid_events_dropped_and_status(client, agent):
    agent.reply.update(unparsed=2, truncated=True,
                       events=[blk(src="nope"), blk(proto="XYZ"), blk(dport=0), {**blk(), "mac": "aa:bb"}])
    state = ufw_metrics.ufw_state
    run(lambda: ufw_metrics.poll_once(state))
    assert stored() == [("45.12.0.9", "TCP", 8443, 1)]
    assert state.available and state.unparsed == 2 and state.truncated


def test_agent_down(client, agent):
    agent.reply = AgentError("journal_unavailable", "leitor do journal indisponível")
    state = ufw_metrics.ufw_state
    run(lambda: ufw_metrics.poll_once(state))
    assert not state.available and state.error == "leitor do journal indisponível"


# ---------- regra de varredura ----------

def seed(*rows):
    async def inner():
        async with sessionmaker()() as db:
            db.add_all(UfwBlockMinute(**r) for r in rows)
            await db.commit()
    run(inner)


def test_port_scan_rule_is_disabled_by_default():
    assert DEFAULTS["port_scan"] == {"enabled": False, "threshold": 20, "window": 600}
    assert {r.id: r for r in build_rules()}["port_scan"].enabled is False


def test_load_ufw_counts_distinct_ports_per_source(client):
    seed(*[{"minute": MIN, "src": "45.12.0.9", "proto": "TCP", "dport": p, "count": 2} for p in range(25)],
         {"minute": MIN, "src": "45.12.0.9", "proto": "ICMP", "dport": -1, "count": 5},
         {"minute": MIN - 3600, "src": "8.8.8.8", "proto": "TCP", "dport": 1, "count": 1})
    eng = AlertEngine(build_rules(overrides={"port_scan": {"enabled": True}}))
    out = run(lambda: eng.load_ufw(NOW))
    assert out == {"45.12.0.9": {"ports": 25, "blocks": 55}}


def test_port_scan_fires_only_when_enabled(client):
    seed(*[{"minute": MIN, "src": "45.12.0.9", "proto": "TCP", "dport": p, "count": 1} for p in range(25)])

    async def scenario(enabled):
        eng = AlertEngine(build_rules(overrides={"port_scan": {"enabled": enabled}}))
        c = Context(now=NOW, system=None, agent_ok=True, docker=None, services=None)
        c.ufw = await eng.load_ufw(NOW)
        await eng.evaluate(c)
        return await eng.summary()

    assert run(lambda: scenario(False))["active"] == 0
    assert run(lambda: scenario(True))["by_category"] == {"security": 1}


# ---------- aba Firewall ----------

def test_firewall_tab(client, agent):
    seed({"minute": MIN, "src": "45.12.0.9", "proto": "TCP", "dport": 22, "count": 10},
         {"minute": MIN, "src": "45.12.0.9", "proto": "TCP", "dport": 3389, "count": 3},
         {"minute": MIN - 7200, "src": "1.2.3.4", "proto": "TCP", "dport": 22, "count": 4},
         {"minute": MIN, "src": "5.6.7.8", "proto": "ICMP", "dport": -1, "count": 1},
         {"minute": MIN - 3 * 86400, "src": "9.9.9.9", "proto": "TCP", "dport": 23, "count": 99})  # fora das 24 h
    ufw_metrics.ufw_state.available = True
    login(client)
    body = client.get("/api/security/firewall?hours=24").json()
    assert body["summary"] == {"blocks": 18, "sources": 3, "ports": 2}
    assert body["top_sources"][0] == {"src": "45.12.0.9", "blocks": 13, "ports": 2, "last": MIN}
    ports = {(p["proto"], p["dport"]): p for p in body["top_ports"]}
    assert ports[("TCP", 22)] == {"proto": "TCP", "dport": 22, "blocks": 14, "sources": 2}
    assert ports[("ICMP", None)]["blocks"] == 1
    hours = [h["t"] for h in body["hourly"]]
    assert sum(h["blocks"] for h in body["hourly"]) == 18 and all(b - a == 3600 for a, b in zip(hours, hours[1:]))
    assert client.get("/api/security/firewall?hours=0").status_code == 422


def test_firewall_tab_admin_only(client, agent):
    assert client.get("/api/security/firewall").status_code == 401
