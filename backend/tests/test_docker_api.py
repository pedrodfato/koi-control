import asyncio
import json
import time

import pytest
from koi_shared import OPS
from koi_shared.ops import LogsParams

from app.api import docker as docker_api
from app.core.security import hash_password
from app.database.models import AuditLog, DockerSample, User
from app.database.session import dispose_db, sessionmaker
from app.services import docker_metrics
from app.services.agent_client import AgentClient, AgentError
from app.services.docker_metrics import DockerState, merge
from tests.conftest import CSRF, PASSWORD, login

SECRET = "SEGREDO-DA-API-9a7e"
LOG_TEXT = "linha-de-log-confidencial-42"


def container(name="hermes", cid="c1" * 32, running=True, **extra):
    return {"id": cid, "name": name, "image": "hermes-hermes", "image_id": "sha256:x", "created": "t",
            "state": "running" if running else "exited", "running": running, "exit_code": 0,
            "started_at": "2026-12-01T14:19:33Z", "finished_at": None, "restart_count": 0,
            "restart_policy": "unless-stopped", "health": "-", "health_failing_streak": None, "tty": False,
            "ports": [], "networks": ["hermes_default"], "mounts": [],
            "labels": {"com.docker.compose.project": "hermes"}, "limits": {"memory": 0, "nano_cpus": 0, "pids": None},
            **extra}


def stats(cid="c1" * 32, rx=1000.0, tx=500.0, **extra):
    return {"id": cid, "name": "hermes", "cpu_percent": 12.5, "mem_used": 200.0, "mem_limit": 1000.0,
            "mem_percent": 20.0, "net_rx_total": rx, "net_tx_total": tx, "blk_read_total": 0.0,
            "blk_write_total": 0.0, "pids": 7, **extra}


class FakeAgent:
    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    async def call(self, op, params=None):
        self.calls.append((op, params))
        reply = self.replies.get(op)
        if isinstance(reply, AgentError):
            raise reply
        if callable(reply):
            return reply(params)
        return reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent({
        "docker.containers.list": [container()],
        "docker.containers.stats": {"containers": [stats()]},
        "docker.info": {"version": "29.10.1", "api_version": "1.56"},
        "docker.containers.inspect": container(),
        "docker.containers.logs": {"id": "c1" * 32, "name": "hermes", "tail": 200, "since_seconds": 0,
                                   "truncated": False, "lines": [{"stream": "stdout", "ts": None, "text": LOG_TEXT}]},
        "docker.images.list": [{"id": "sha256:a", "tags": ["hermes-hermes:latest"], "size": 1, "created": 1,
                                "containers": 1, "dangling": False}],
    })
    monkeypatch.setattr(docker_api, "get_agent", lambda: fake)
    monkeypatch.setattr(docker_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(docker_metrics, "docker_state", DockerState())
    monkeypatch.setattr(docker_api, "docker_state", docker_metrics.docker_state)
    return fake


def make_viewer():
    async def inner():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    asyncio.run(inner())
    asyncio.run(dispose_db())


def audit_rows(action):
    async def inner():
        async with sessionmaker()() as db:
            from sqlalchemy import select
            return list((await db.execute(select(AuditLog).where(AuditLog.action == action))).scalars())
    try:
        return asyncio.run(inner())
    finally:
        asyncio.run(dispose_db())


ENDPOINTS = ["/api/docker/summary", "/api/docker/containers", "/api/docker/containers/hermes",
             "/api/docker/containers/hermes/history", "/api/docker/containers/hermes/logs", "/api/docker/images"]


# ---------- autorização ----------

@pytest.mark.parametrize("url", ENDPOINTS)
def test_anonymous_gets_401(client, agent, url):
    assert client.get(url).status_code == 401
    assert agent.calls == []


def test_viewer_reads_but_cannot_see_logs(client, agent):
    make_viewer()
    r = client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF)
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    for url in ENDPOINTS[:-2] + ENDPOINTS[-1:]:
        assert client.get(url).status_code == 200, url
    assert client.get("/api/docker/containers/hermes/logs").status_code == 403
    assert all(op != "docker.containers.logs" for op, _ in agent.calls)
    assert client.get("/api/audit").status_code == 403  # auditoria também é só admin


def test_admin_reads_logs_and_access_is_audited_without_content(client, agent):
    login(client)
    r = client.get("/api/docker/containers/hermes/logs?tail=50&since_seconds=600")
    assert r.status_code == 200 and r.json()["lines"][0]["text"] == LOG_TEXT
    assert ("docker.containers.logs", {"ref": "hermes", "tail": 50, "since_seconds": 600}) in agent.calls
    [entry] = audit_rows("docker.logs.read")
    assert (entry.actor, entry.target, entry.success) == ("pedro", "hermes", True)
    assert json.loads(entry.detail) == {"tail": 50, "since_seconds": 600, "lines": 1, "truncated": False}
    assert LOG_TEXT not in (entry.detail or "")


def test_failed_log_read_is_audited(client, agent):
    agent.replies["docker.containers.logs"] = AgentError("not_found", "container ou recurso não encontrado")
    login(client)
    assert client.get("/api/docker/containers/fantasma/logs").status_code == 404
    [entry] = audit_rows("docker.logs.read")
    assert entry.success is False and json.loads(entry.detail)["reason"] == "not_found"


# ---------- validação e injeção ----------

@pytest.mark.parametrize(
    "url",
    [
        "/api/docker/containers/hermes/logs?tail=0",
        "/api/docker/containers/hermes/logs?tail=1001",
        "/api/docker/containers/hermes/logs?since_seconds=-1",
        "/api/docker/containers/hermes/logs?since_seconds=86401",
        "/api/docker/containers/hermes/logs?tail=abc",
        "/api/docker/containers/a;id",
        "/api/docker/containers/-f",
        "/api/docker/containers/" + "a" * 129,
        "/api/docker/containers/%2e%2e",
        "/api/docker/containers/hérmes",
        "/api/docker/containers/hermes/history?range=1y",
    ],
)
def test_invalid_input_never_reaches_agent(client, agent, url):
    login(client)
    assert client.get(url).status_code in (404, 422)
    assert agent.calls == []


def test_path_traversal_does_not_reach_other_routes(client, agent):
    login(client)
    r = client.get("/api/docker/containers/..%2f..%2fauth%2fme")
    assert r.status_code in (404, 422) and agent.calls == []


def test_api_client_refuses_unknown_and_mutating_ops():
    async def scenario(op, params):
        try:
            await AgentClient("/nonexistent").call(op, params)
        except AgentError as exc:
            return exc.code
    for op in ("docker.containers.kill", "docker.containers.exec", "docker.raw", "shell.exec"):
        assert asyncio.run(scenario(op, {})) == "unknown_op"
    assert asyncio.run(scenario("docker.containers.logs", {"ref": "hermes", "follow": True})) == "invalid_params"


# ---------- agent/reader comprometido: a saída da API continua filtrada ----------

def test_compromised_agent_extra_fields_are_dropped_rest_and_ws(client, agent):
    poisoned = container(Env=[f"TOKEN={SECRET}"], Cmd=["--key", SECRET], secret=SECRET,
                         labels={"com.docker.compose.project": "hermes", "x": SECRET},
                         mounts=[{"type": "bind", "destination": "/d", "rw": True, "name": None, "source": SECRET}])
    agent.replies["docker.containers.list"] = [poisoned]
    agent.replies["docker.containers.inspect"] = poisoned
    agent.replies["docker.containers.stats"] = {"containers": [stats(extra_secret=SECRET)]}
    agent.replies["docker.containers.logs"] = {"id": "x", "name": "hermes", "tail": 1, "since_seconds": 0,
                                               "truncated": False, "raw": SECRET,
                                               "lines": [{"stream": "stdout", "ts": None, "text": "ok", "env": SECRET}]}
    agent.replies["docker.images.list"] = [{"id": "a", "tags": [], "size": 1, "created": 1, "containers": 0,
                                            "dangling": True, "Labels": {"k": SECRET}}]
    asyncio.run(docker_metrics.poll_once(docker_metrics.docker_state))
    login(client)
    bodies = [client.get(u).text for u in ENDPOINTS[:2] + ["/api/docker/containers/hermes",
                                                           "/api/docker/containers/hermes/logs", "/api/docker/images"]]
    assert all(SECRET not in b for b in bodies)
    with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
        msgs = [ws.receive_json() for _ in range(2)]
    docker_msg = next(m for m in msgs if m["type"] == "docker")
    assert docker_msg["data"]["containers"][0]["name"] == "hermes"
    assert SECRET not in json.dumps(msgs)


@pytest.mark.parametrize(
    "code,http",
    [("docker_unavailable", 503), ("docker_timeout", 503), ("unavailable", 503), ("not_found", 404),
     ("docker_bad_response", 502), ("bad_response", 502), ("docker_error", 502)],
)
def test_error_mapping(client, agent, code, http):
    agent.replies["docker.containers.inspect"] = AgentError(code, "falhou")
    agent.replies["docker.images.list"] = AgentError(code, "falhou")
    login(client)
    assert client.get("/api/docker/containers/hermes").status_code == http
    assert client.get("/api/docker/images").status_code == http


# ---------- poller: indisponibilidade e taxas ----------

def test_docker_down_does_not_touch_system_metrics(agent):
    from app.services.metrics import hub
    hub.latest = {"marca": "sistema"}
    agent.replies["docker.containers.list"] = AgentError("docker_unavailable", "leitor do Docker indisponível")
    state = docker_metrics.docker_state
    asyncio.run(docker_metrics.poll_once(state))
    assert state.available is False and state.error == "leitor do Docker indisponível"
    assert hub.latest == {"marca": "sistema"}
    s = state.summary()
    assert (s["available"], s["total"]) == (False, 0)


def test_rates_reset_and_pruning():
    prev = {}
    c = container()
    first = merge([c], [stats(rx=1000, tx=500)], now=100.0, prev=prev)
    assert first[0]["stats"]["net_rx_bps"] == 0.0  # primeira amostra: sem taxa
    second = merge([c], [stats(rx=3000, tx=1500)], now=110.0, prev=prev)
    assert (second[0]["stats"]["net_rx_bps"], second[0]["stats"]["net_tx_bps"]) == (200.0, 100.0)
    reset = merge([c], [stats(rx=10, tx=5)], now=120.0, prev=prev)  # container reiniciado
    assert reset[0]["stats"]["net_rx_bps"] == 0.0
    stopped = merge([container(running=False)], [], now=130.0, prev=prev)
    assert stopped[0]["stats"] is None
    merge([], [], now=140.0, prev=prev)
    assert prev == {}
    assert len(first[0]["id"]) == 12


def test_stats_error_entries_are_ignored():
    out = merge([container()], [{"id": "c1" * 32, "error": "not_found"}], now=1.0, prev={})
    assert out[0]["stats"] is None


# ---------- histórico ----------

def test_history_by_name_with_buckets(client, agent):
    now = int(time.time())

    async def seed():
        async with sessionmaker()() as db:
            for i in range(6):
                db.add(DockerSample(ts=now - 60 + i * 10, name="hermes", container_id="a", cpu=10.0 * i,
                                    mem_used=100.0, mem_limit=1000.0, net_rx=1.0, net_tx=2.0,
                                    blk_read=0.0, blk_write=0.0))
            db.add(DockerSample(ts=now, name="outro", container_id="b", cpu=99.0, mem_used=1.0, mem_limit=1.0,
                                net_rx=0.0, net_tx=0.0, blk_read=0.0, blk_write=0.0))
            await db.commit()
    asyncio.run(seed())
    asyncio.run(dispose_db())
    login(client)
    h = client.get("/api/docker/containers/hermes/history?range=1h").json()
    assert h["name"] == "hermes" and h["bucket"] == 10 and len(h["t"]) >= 6
    assert 99.0 not in h["cpu"]  # não mistura containers


def test_persist_and_retention(client, agent):
    state = docker_metrics.docker_state
    asyncio.run(docker_metrics.poll_once(state))
    asyncio.run(docker_metrics.poll_once(state))
    asyncio.run(docker_metrics.persist(state))

    async def count():
        async with sessionmaker()() as db:
            from sqlalchemy import func, select
            return (await db.execute(select(func.count()).select_from(DockerSample))).scalar()
    try:
        assert asyncio.run(count()) == 1
    finally:
        asyncio.run(dispose_db())


# ---------- coerência com o contrato ----------

def test_api_limits_match_contract():
    fields = LogsParams.model_fields
    tail = {type(m).__name__: m for m in fields["tail"].metadata}
    since = {type(m).__name__: m for m in fields["since_seconds"].metadata}
    assert (tail["Ge"].ge, tail["Le"].le) == (1, 1000)
    assert (since["Ge"].ge, since["Le"].le) == (0, 86_400)


def test_contract_docker_ops_are_read_only():
    docker_ops = {n: s for n, s in OPS.items() if n.startswith("docker.")}
    assert docker_ops and all(s.service == "docker" and not s.mutating for s in docker_ops.values())
    assert OPS["docker.containers.logs"].min_role == "admin"
    assert all(s.min_role == "viewer" for n, s in docker_ops.items() if n != "docker.containers.logs")


# ---------- dados malformados do upstream: nunca 500 ----------

@pytest.mark.parametrize(
    "op,url,reply",
    [
        ("docker.containers.inspect", "/api/docker/containers/hermes", "texto"),
        ("docker.containers.inspect", "/api/docker/containers/hermes", {"name": 123, "running": "talvez"}),
        ("docker.containers.logs", "/api/docker/containers/hermes/logs", {"lines": "não é lista"}),
        ("docker.containers.logs", "/api/docker/containers/hermes/logs", None),
        ("docker.images.list", "/api/docker/images", {"não": "é lista"}),
    ],
)
def test_malformed_upstream_gives_502(client, agent, op, url, reply):
    agent.replies[op] = reply
    login(client)
    assert client.get(url).status_code == 502


def test_poller_drops_invalid_containers_keeps_valid(agent):
    agent.replies["docker.containers.list"] = [container(), {"name": ["lista"], "running": "x"}, "lixo", 42]
    state = docker_metrics.docker_state
    asyncio.run(docker_metrics.poll_once(state))
    assert state.available and [c["name"] for c in state.containers] == ["hermes"]


def test_poller_handles_non_list_payloads(agent):
    agent.replies["docker.containers.list"] = {"não": "lista"}
    state = docker_metrics.docker_state
    asyncio.run(docker_metrics.poll_once(state))
    assert state.available is False and "inválida" in state.error


def test_images_skip_invalid_items(client, agent):
    agent.replies["docker.images.list"] = [{"id": "a", "tags": ["ok:1"], "dangling": False}, {"tags": "x"}, None]
    login(client)
    assert [i["tags"] for i in client.get("/api/docker/images").json()] == [["ok:1"]]
