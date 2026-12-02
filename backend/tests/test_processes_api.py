import asyncio
import json
import time

import pytest
from sqlalchemy import func, select

from app.core.security import hash_password
from app.database.models import ProcessSample, User
from app.database.session import dispose_db, sessionmaker
from app.services import process_metrics
from app.services.agent_client import AgentError
from app.services.process_metrics import ProcessState, aggregate, top_groups
from tests.conftest import CSRF, PASSWORD, login

SECRET = "SEGREDO-NO-CMDLINE-77"
MB = 1024 * 1024


def proc(pid=100, name="python", user="pedro", cpu=12.0, rss=180 * MB, status="running", **extra):
    return {"pid": pid, "ppid": 1, "name": name, "exe_name": name, "user": user, "status": status,
            "cpu_percent": cpu, "mem_rss": rss, "mem_percent": 9.0, "threads": 4,
            "create_time": 1764600000.0, "cpu_time": 30.0, **extra}


class FakeAgent:
    def __init__(self, reply):
        self.reply = reply

    async def call(self, op, params=None):
        assert op == "processes.list"
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent({"ts": 1.0, "truncated": False, "processes": [
        proc(), proc(pid=200, name="dockerd", user="root", cpu=4.0, rss=95 * MB),
        proc(pid=201, name="dockerd", user="root", cpu=1.0, rss=5 * MB),
        proc(pid=300, name="defunct", user="pedro", cpu=0.0, rss=0, status="zombie"),
    ]})
    monkeypatch.setattr(process_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(process_metrics, "process_state", ProcessState())
    return fake


def run_db(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


# ---------- agregação ----------

def test_aggregate_sums_by_user_and_name():
    groups = aggregate([proc(pid=1, name="dockerd", user="root", cpu=4.0, rss=10),
                        proc(pid=2, name="dockerd", user="root", cpu=1.0, rss=5),
                        proc(pid=3, name="dockerd", user="pedro", cpu=1.0, rss=1)])
    assert groups["root:dockerd"] == {"key": "root:dockerd", "name": "dockerd", "user": "root",
                                      "cpu": 5.0, "mem_rss": 15, "count": 2}
    assert "pedro:dockerd" in groups


def test_aggregate_without_user_uses_question_mark():
    assert "?:kworker" in aggregate([proc(name="kworker", user=None)])


def test_top_groups_is_union_of_top_cpu_and_top_mem():
    procs = [proc(pid=1, name="cpuhog", cpu=90.0, rss=1), proc(pid=2, name="memhog", cpu=0.1, rss=900 * MB),
             proc(pid=3, name="quiet", cpu=0.0, rss=0)]
    assert {g["key"] for g in top_groups(procs, n=1)} == {"pedro:cpuhog", "pedro:memhog"}


# ---------- poller ----------

def test_poll_builds_summary(agent):
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert state.available and state.error is None
    assert state.summary() == {"total": 4, "running": 3, "sleeping": 0, "zombie": 1, "threads": 16}


def test_poll_drops_extra_fields_and_invalid_items(agent):
    agent.reply["processes"] = [proc(cmdline=["--token", SECRET], environ={"K": SECRET}),
                                proc(pid="abc"), proc(pid=5, name="x" * 65)]
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    snap = state.snapshot()
    assert [p["pid"] for p in snap["processes"]] == [100]
    assert SECRET not in json.dumps(snap)


def test_poll_agent_down_marks_unavailable(agent):
    agent.reply = AgentError("unavailable", "agent fora do ar")
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert not state.available and state.error == "agent fora do ar"


def test_poll_invalid_reply_marks_unavailable(agent):
    agent.reply = ["não", "é", "dict"]
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert not state.available and state.error == "resposta inválida do agent"


# ---------- persistência e histórico ----------

def test_persist_writes_groups_and_prunes_old(client, agent):
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))

    async def scenario():
        async with sessionmaker()() as db:
            db.add(ProcessSample(ts=int(time.time()) - 8 * 86400, key="root:velho", name="velho", user="root",
                                 cpu=1.0, mem_rss=1.0, count=1))
            await db.commit()
        await process_metrics.persist(state)
        async with sessionmaker()() as db:
            rows = (await db.execute(select(ProcessSample))).scalars().all()
            return {r.key: (r.cpu, r.count) for r in rows}

    assert run_db(scenario) == {"pedro:python": (12.0, 1), "root:dockerd": (5.0, 2), "pedro:defunct": (0.0, 1)}


def test_persist_skips_warmup_reading(client, agent):
    # primeira leitura do agent: CPU% ainda sem diferença, gravaria zeros falsos no histórico
    agent.reply["warmup"] = True
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert state.available and state.warmup

    async def scenario():
        await process_metrics.persist(state)
        async with sessionmaker()() as db:
            return (await db.execute(select(func.count()).select_from(ProcessSample))).scalar()

    assert run_db(scenario) == 0


def test_history_returns_top5_by_total_with_gaps(client):
    now = int(time.time()) // 60 * 60

    async def scenario():
        async with sessionmaker()() as db:
            db.add(ProcessSample(ts=now - 120, key="root:dockerd", name="dockerd", user="root", cpu=10.0, mem_rss=1.0, count=1))
            db.add(ProcessSample(ts=now - 60, key="root:dockerd", name="dockerd", user="root", cpu=10.0, mem_rss=1.0, count=1))
            db.add(ProcessSample(ts=now - 60, key="pedro:python", name="python", user="pedro", cpu=50.0, mem_rss=1.0, count=1))
            for i in range(6):
                db.add(ProcessSample(ts=now - 60, key=f"root:p{i}", name=f"p{i}", user="root", cpu=0.1 * i, mem_rss=1.0, count=1))
            await db.commit()
        return await process_metrics.history("1h", "cpu")

    h = run_db(scenario)
    assert h["metric"] == "cpu" and h["bucket"] == 10
    assert [s["key"] for s in h["series"]] == ["pedro:python", "root:dockerd", "root:p5", "root:p4", "root:p3"]
    assert h["t"] == [now - 120, now - 60]
    python = h["series"][0]
    assert python["name"] == "python" and python["user"] == "pedro" and python["values"] == [None, 50.0]



# ---------- rotas ----------

def test_routes_require_login(client):
    assert client.get("/api/processes").status_code == 401
    assert client.get("/api/processes/history").status_code == 401


def test_list_route(client, agent):
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    login(client)
    body = client.get("/api/processes").json()
    assert body["available"] and body["summary"]["zombie"] == 1
    assert {p["name"] for p in body["processes"]} == {"python", "dockerd", "defunct"}


def test_list_route_503_when_agent_down(client, agent):
    agent.reply = AgentError("unavailable", "agent fora do ar")
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    login(client)
    r = client.get("/api/processes")
    assert r.status_code == 503 and r.json()["detail"] == "agent fora do ar"


def test_viewer_can_read(client, agent):
    async def seed():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    run_db(seed)
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    assert client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF).status_code == 200
    assert client.get("/api/processes").status_code == 200
    assert client.get("/api/processes/history?range=1h&metric=mem").status_code == 200


@pytest.mark.parametrize("query", ["range=2h", "metric=disk", "range=1h;drop", "metric=CPU"])
def test_history_route_validates(client, query):
    login(client)
    assert client.get(f"/api/processes/history?{query}").status_code == 422


def test_history_route_empty(client):
    login(client)
    body = client.get("/api/processes/history?range=7d&metric=cpu").json()
    assert body == {"range": "7d", "bucket": 1800, "metric": "cpu", "t": [], "series": []}


def test_ws_sends_process_list_without_secrets(client, agent):
    agent.reply["processes"] = [proc(cmdline=SECRET)]
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    login(client)
    with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
        msgs = [ws.receive_json() for _ in range(3)]
    procs = next(m for m in msgs if m["type"] == "processes")
    assert procs["data"]["processes"][0]["name"] == "python"
    assert SECRET not in json.dumps(msgs)
