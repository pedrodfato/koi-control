"""Agent <-> reader: encaminhamento, isolamento de falhas e leitor comprometido."""

import asyncio
import json
import os
import re
from pathlib import Path

import pytest
from koi_shared import MAX_RESPONSE_BYTES

from koi_agent.config import AgentConfig
from koi_agent.operations.docker_forward import ReaderForwarder
from koi_agent.operations.registry import OpError, Registry
from koi_agent.server import AgentServer
from koi_docker_reader.client import DockerClient
from koi_docker_reader.registry import DockerRegistry
from tests.fakes import SECRET, FakeDockerd, FakeReader

ROOT = Path(__file__).resolve().parents[2]


async def ask(path: str, op: str, params: dict | None = None) -> dict:
    reader, writer = await asyncio.open_unix_connection(path, limit=MAX_RESPONSE_BYTES)
    writer.write(json.dumps({"id": "t1", "op": op, "params": params or {}}).encode() + b"\n")
    await writer.drain()
    line = await reader.readline()
    writer.close()
    return json.loads(line)


def run_servers(*servers, fn):
    async def inner():
        tasks = []
        for s in servers:
            await s.start()
            tasks.append(asyncio.create_task(s.serve_forever()))
        try:
            return await fn()
        finally:
            for t in tasks:
                t.cancel()
            for s in servers:
                await s.close()

    return asyncio.run(inner())


def agent_server(tmp_path, reader_sock):
    cfg = AgentConfig(socket_path=str(tmp_path / "agent.sock"), allowed_uids=frozenset({os.getuid()}),
                      docker_reader_socket=reader_sock)
    return AgentServer(cfg)


# ---------- system.* não depende do Docker ----------

def test_system_ops_work_without_reader(tmp_path):
    agent = agent_server(tmp_path, str(tmp_path / "nao-existe.sock"))
    path = agent.config.socket_path

    async def scenario():
        snap = await ask(path, "system.snapshot")
        info = await ask(path, "system.info")
        docker = await ask(path, "docker.containers.list")
        snap2 = await ask(path, "system.snapshot")  # continua ok depois da falha do Docker
        return snap, info, docker, snap2

    snap, info, docker, snap2 = run_servers(agent, fn=scenario)
    assert snap["ok"] and info["ok"] and snap2["ok"]
    assert docker == {"id": "t1", "ok": False, "result": None,
                      "error": {"code": "docker_unavailable", "message": "leitor do Docker indisponível"}}


# ---------- cadeia completa: agent -> reader real -> dockerd falso ----------

def test_full_chain_with_peercred(tmp_path):
    with FakeDockerd(str(tmp_path / "docker.sock")) as dockerd:
        reader = AgentServer(
            AgentConfig(socket_path=str(tmp_path / "reader.sock"), allowed_uids=frozenset({os.getuid()})),
            DockerRegistry(DockerClient(dockerd.path, timeout=2)),
        )
        agent = agent_server(tmp_path, reader.config.socket_path)

        async def scenario():
            listing = await ask(agent.config.socket_path, "docker.containers.list")
            logs = await ask(agent.config.socket_path, "docker.containers.logs", {"ref": "hermes", "tail": 5})
            snap = await ask(agent.config.socket_path, "system.snapshot")
            return listing, logs, snap

        listing, logs, snap = run_servers(reader, agent, fn=scenario)
    assert listing["ok"] and [c["name"] for c in listing["result"]] == ["hermes", "sem-health"]
    assert logs["ok"] and logs["result"]["lines"][0]["text"] == "OK iniciado"
    assert snap["ok"]
    assert SECRET not in json.dumps([listing, logs])
    assert all(m == "GET" for m, _ in dockerd.requests)


def test_reader_refuses_peer_not_allowed(tmp_path):
    with FakeDockerd(str(tmp_path / "docker.sock")) as dockerd:
        reader = AgentServer(
            AgentConfig(socket_path=str(tmp_path / "reader.sock"), allowed_uids=frozenset({os.getuid() + 12345})),
            DockerRegistry(DockerClient(dockerd.path, timeout=2)),
        )
        if os.getuid() == 0:
            pytest.skip("root é sempre permitido")
        fwd = ReaderForwarder(reader.config.socket_path, timeout=2)

        async def scenario():
            return await asyncio.to_thread(lambda: _expect_error(fwd, "docker.info", {}))

        code = run_servers(reader, fn=scenario)
    assert code == "docker_unavailable"
    assert dockerd.requests == []  # nunca chegou ao Docker


def _expect_error(fwd, op, params):
    try:
        fwd.call(op, params)
    except OpError as exc:
        return exc.code
    return None


# ---------- operações desconhecidas nunca chegam ao reader ----------

@pytest.mark.parametrize("op", ["docker.containers.kill", "docker.containers.exec", "docker.raw", "docker.images.pull"])
def test_agent_rejects_unknown_docker_ops_without_contacting_reader(tmp_path, op):
    with FakeReader(str(tmp_path / "reader.sock"), lambda req: b"") as fake:
        agent = agent_server(tmp_path, fake.path)
        resp = run_servers(agent, fn=lambda: ask(agent.config.socket_path, op, {"ref": "hermes"}))
    assert resp["error"]["code"] == "unknown_op"
    assert fake.connections == 0


def test_agent_validates_params_before_forwarding(tmp_path):
    with FakeReader(str(tmp_path / "reader.sock"), lambda req: b"") as fake:
        agent = agent_server(tmp_path, fake.path)
        resp = run_servers(agent, fn=lambda: ask(agent.config.socket_path, "docker.containers.inspect",
                                                 {"ref": "../../images"}))
    assert resp["error"]["code"] == "invalid_params"
    assert fake.connections == 0


# ---------- leitor comprometido ou com defeito ----------

def ok_reply(req, result):
    return json.dumps({"id": req["id"], "ok": True, "result": result}).encode() + b"\n"


@pytest.mark.parametrize(
    "behavior,code",
    [
        (lambda req: json.dumps({"id": "outro", "ok": True, "result": []}).encode() + b"\n", "docker_bad_response"),
        (lambda req: b"isto nao e json\n", "docker_bad_response"),
        (lambda req: b"\xff\xfe\n", "docker_bad_response"),
        (lambda req: json.dumps({"id": req["id"], "ok": True, "extra": 1}).encode() + b"\n", "docker_bad_response"),
        (lambda req: b"x" * (MAX_RESPONSE_BYTES + 10) + b"\n", "docker_bad_response"),
        (lambda req: None, "docker_unavailable"),
        (lambda req: json.dumps({"id": req["id"], "ok": False,
                                 "error": {"code": "../../etc", "message": "m" * 5000}}).encode() + b"\n", "docker_error"),
    ],
)
def test_compromised_reader_is_contained(tmp_path, behavior, code):
    with FakeReader(str(tmp_path / "reader.sock"), behavior) as fake:
        err = _expect_error(ReaderForwarder(fake.path, timeout=3), "docker.info", {})
    assert err == code


def test_reader_error_message_is_truncated(tmp_path):
    reply = lambda req: json.dumps({"id": req["id"], "ok": False,  # noqa: E731
                                    "error": {"code": "not_found", "message": "m" * 5000}}).encode() + b"\n"
    with FakeReader(str(tmp_path / "reader.sock"), reply) as fake:
        try:
            ReaderForwarder(fake.path, timeout=3).call("docker.info", {})
        except OpError as exc:
            assert exc.code == "not_found" and len(exc.message) == 300


def test_slow_reader_times_out(tmp_path):
    import time

    def slow(req):
        time.sleep(2)
        return ok_reply(req, {})

    with FakeReader(str(tmp_path / "reader.sock"), slow) as fake:
        assert _expect_error(ReaderForwarder(fake.path, timeout=0.5), "docker.info", {}) == "docker_timeout"


def test_agent_registry_never_runs_docker_locally():
    reg = Registry("/nonexistent/reader.sock")
    handler, params = reg.resolve("docker.info", {})
    with pytest.raises(OpError) as exc:
        handler(params)
    assert exc.value.code == "docker_unavailable"


# ---------- nenhum acesso ao socket do Docker fora do reader ----------

def _sources(*dirs):
    for d in dirs:
        for p in (ROOT / d).rglob("*.py"):
            if "__pycache__" not in p.parts and "tests" not in p.parts:
                yield p


@pytest.mark.parametrize("area", ["host-agent/koi_agent", "backend/app", "shared/koi_shared"])
def test_only_reader_knows_docker_socket(area):
    # \b: o nome da unit "docker.socket" (Services) não é o socket do daemon
    pattern = re.compile(r"docker\.sock\b|koi_docker_reader\.client|DockerClient")
    offenders = [str(p.relative_to(ROOT)) for p in _sources(area) if pattern.search(p.read_text())]
    assert offenders == []


def _unit_groups(rel: str) -> set[str]:
    groups = set()
    for line in (ROOT / rel).read_text().splitlines():
        if line.startswith(("SupplementaryGroups=", "Group=")):
            groups.update(line.split("=", 1)[1].split())
    return groups


def test_only_the_reader_unit_gets_docker_group():
    assert "docker" not in _unit_groups("deployment/systemd/koi-agent.service")
    assert "docker" in _unit_groups("deployment/systemd/koi-docker-reader.service")
    for rel in ("deployment/systemd/koi-agent.service", "deployment/systemd/koi-docker-reader.service"):
        text = (ROOT / rel).read_text()
        assert not re.search(r"^PrivateUsers=", text, re.M), rel
        assert re.search(r"^CapabilityBoundingSet=$", text, re.M), rel
        assert re.search(r"^User=(?!root)", text, re.M), rel


def test_compose_never_mounts_docker_socket_or_reader_dir():
    lines = [l.split("#", 1)[0] for l in (ROOT / "deployment/compose.yaml").read_text().splitlines()]
    code = "\n".join(lines)  # sem comentários
    assert "docker.sock" not in code and "/run/koi-docker" not in code
    assert not re.search(r"^\s*group_add\s*:", code, re.M)
