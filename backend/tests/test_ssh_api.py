"""Monitor de SSH: coleta incremental, agregação para as regras e aba SSH."""

import asyncio
import json
import time

import pytest
from sqlalchemy import select

from app.core.security import hash_password
from app.database.models import SecurityEvent, SshEvent, User
from app.database.session import dispose_db, sessionmaker
from app.services import alert_engine, ssh_metrics
from app.services.agent_client import AgentError
from app.services.alert_engine import AlertEngine
from app.services.alert_rules import Context, build_rules
from app.services.ssh_metrics import SshState
from tests.conftest import CSRF, PASSWORD, login

NOW = time.time()


def ev(kind="failed", user="root", valid=True, ip="45.12.0.9", port=40000, ts=None, method="password"):
    return {"ts": ts if ts is not None else NOW - 60, "kind": kind, "user": user, "user_valid": valid, "ip": ip,
            "port": port, "method": method}


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def stored():
    async def inner():
        async with sessionmaker()() as db:
            return list((await db.execute(select(SshEvent).order_by(SshEvent.ts))).scalars())
    return run(inner)


class FakeAgent:
    def __init__(self, events=None):
        self.calls = []
        self.reply = {"since_seconds": 3600, "truncated": False, "unparsed": 0, "events": events or []}

    async def call(self, op, params=None):
        self.calls.append((op, params))
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent()
    monkeypatch.setattr(ssh_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(ssh_metrics, "ssh_state", SshState())
    return fake


# ---------- coleta ----------

def test_first_poll_reads_24h_and_stores_events(client, agent):
    agent.reply["events"] = [ev(port=1), ev(kind="accepted", user="pedro", ip="179.90.217.136", port=2, method="publickey")]
    state = ssh_metrics.ssh_state
    run(lambda: ssh_metrics.poll_once(state))
    assert agent.calls == [("journal.ssh_events", {"since_seconds": 86400, "limit": 5000})]
    assert state.available and state.last_ts == pytest.approx(NOW - 60)
    assert [(r.kind, r.port) for r in stored()] == [("failed", 1), ("accepted", 2)]


def test_next_poll_is_incremental_and_dedups(client, agent):
    agent.reply["events"] = [ev(port=1, ts=NOW - 300)]
    state = ssh_metrics.ssh_state
    run(lambda: ssh_metrics.poll_once(state))
    agent.reply["events"] = [ev(port=1, ts=NOW - 300), ev(port=2, ts=NOW - 10)]  # sobreposição
    run(lambda: ssh_metrics.poll_once(state))
    since = agent.calls[1][1]["since_seconds"]
    assert 300 + 100 <= since <= 300 + 200  # desde o último visto, com folga de 120 s
    assert [r.port for r in stored()] == [1, 2]


def test_restart_resumes_from_db(client, agent):
    agent.reply["events"] = [ev(port=1, ts=NOW - 7200)]
    run(lambda: ssh_metrics.poll_once(ssh_metrics.ssh_state))
    fresh = SshState()  # API reiniciou
    run(lambda: ssh_metrics.poll_once(fresh))
    assert 7200 <= agent.calls[1][1]["since_seconds"] <= 7400


def test_invalid_events_are_dropped(client, agent):
    agent.reply["events"] = [ev(ip="não-é-ip"), ev(kind="hack"), ev(user="x" * 33), ev(ts=None) | {"ts": None},
                             ev(port=70000), {**ev(port=5), "raw": "linha bruta"}]
    run(lambda: ssh_metrics.poll_once(ssh_metrics.ssh_state))
    assert [r.port for r in stored()] == [5]


def test_agent_down_marks_unavailable(client, agent):
    agent.reply = AgentError("journal_unavailable", "leitor do journal indisponível")
    state = ssh_metrics.ssh_state
    run(lambda: ssh_metrics.poll_once(state))
    assert not state.available and state.error == "leitor do journal indisponível"


def test_status_keeps_unparsed_and_truncated(client, agent):
    agent.reply.update(unparsed=3, truncated=True)
    state = ssh_metrics.ssh_state
    run(lambda: ssh_metrics.poll_once(state))
    assert state.unparsed == 3 and state.truncated is True


# ---------- agregação para as regras ----------

def seed(*events):
    async def inner():
        async with sessionmaker()() as db:
            db.add_all(SshEvent(**e) for e in events)
            await db.commit()
    run(inner)


def test_load_ssh_aggregates_by_ip_within_windows(client):
    seed(*[ev(port=p) for p in range(12)],                                       # 12 falhas, 5 min
         *[ev(kind="invalid_user", user=f"u{i}", valid=False, port=100 + i, method=None) for i in range(6)],
         ev(port=500, ts=NOW - 400),                                             # fora da janela de força bruta
         ev(kind="failed", ip="1.1.1.1", port=1))
    eng = AlertEngine(build_rules())
    out = run(lambda: eng.load_ssh(NOW))
    assert out["by_ip"]["45.12.0.9"]["failures"] == 18  # failed + invalid_user nos últimos 300 s
    assert out["by_ip"]["45.12.0.9"]["invalid_users"] == 6
    assert out["by_ip"]["1.1.1.1"] == {"failures": 1, "invalid_users": 0, "sample": []}


def test_load_ssh_new_ip_logins(client):
    day = 86400
    seed(ev(kind="accepted", user="pedro", ip="179.90.217.136", ts=NOW - 2 * day, method="publickey", port=1),
         ev(kind="accepted", user="pedro", ip="179.90.217.136", ts=NOW - 60, method="publickey", port=2),  # IP conhecido
         ev(kind="accepted", user="root", ip="203.0.113.5", ts=NOW - 60, method="password", port=3),       # IP novo
         ev(kind="accepted", user="pedro", ip="198.51.100.1", ts=NOW - 40 * day, port=4),
         ev(kind="accepted", user="pedro", ip="198.51.100.1", ts=NOW - 30, port=5))                         # só >30d: novo
    out = run(lambda: AlertEngine(build_rules()).load_ssh(NOW))
    assert set(out["new_logins"]) == {"203.0.113.5", "198.51.100.1"}
    assert out["new_logins"]["203.0.113.5"]["user"] == "root"


def test_bruteforce_opens_alert_and_ssh_security_event(client):
    seed(*[ev(port=p) for p in range(12)])

    async def scenario():
        eng = AlertEngine(build_rules())
        c = Context(now=NOW, system=None, agent_ok=True, docker=None, services=None)
        c.ssh = await eng.load_ssh(NOW)
        await eng.evaluate(c)
        async with sessionmaker()() as db:
            return list((await db.execute(select(SecurityEvent))).scalars())

    [event] = run(scenario)
    assert (event.source, event.type, event.asset, event.state) == ("ssh", "ssh_bruteforce", "45.12.0.9", "new")


# ---------- aba SSH ----------

@pytest.mark.parametrize("who", ["anon", "viewer"])
def test_ssh_tab_is_admin_only(client, agent, who):
    if who == "viewer":
        async def inner():
            async with sessionmaker()() as db:
                db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
                await db.commit()
        run(inner)
        client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF)
    assert client.get("/api/security/ssh").status_code == (401 if who == "anon" else 403)


def test_ssh_tab_overview(client, agent):
    seed(*[ev(port=p) for p in range(5)],
         *[ev(kind="invalid_user", user="admin", valid=False, ip="103.1.2.3", port=100 + i, method=None) for i in range(3)],
         ev(kind="accepted", user="pedro", ip="179.90.217.136", port=9, method="publickey"),
         ev(kind="preauth_close", user=None, valid=None, ip="8.8.8.8", port=10, method=None),
         ev(port=11, ts=NOW - 3 * 86400))  # fora das 24 h
    ssh_metrics.ssh_state.available, ssh_metrics.ssh_state.unparsed = True, 2
    login(client)
    body = client.get("/api/security/ssh?hours=24").json()
    assert body["status"]["available"] is True and body["status"]["unparsed"] == 2
    assert body["summary"] == {"accepted": 1, "failures": 8, "ips_with_failures": 2, "invalid_users": 3}
    top = {r["ip"]: r for r in body["top_ips"]}
    assert top["45.12.0.9"]["failures"] == 5 and top["103.1.2.3"]["invalid"] == 3
    users = {u["user"]: u for u in body["top_users"]}
    assert users["root"]["count"] == 5 and users["root"]["valid"] is True and users["admin"]["valid"] is False
    assert body["accepted"][0] | {"ts": 0} == {"ts": 0, "user": "pedro", "ip": "179.90.217.136", "method": "publickey"}
    assert sum(h["failures"] for h in body["hourly"]) == 8 and sum(h["accepted"] for h in body["hourly"]) == 1
    hours = [h["t"] for h in body["hourly"]]
    assert len(hours) in (24, 25) and all(b - a == 3600 for a, b in zip(hours, hours[1:]))  # sem buracos
    assert client.get("/api/security/ssh?hours=0").status_code == 422
    assert client.get("/api/security/ssh?hours=169").status_code == 422
    assert json.dumps(body).count("preauth") == 0  # conexões sem usuário não entram nos rankings
