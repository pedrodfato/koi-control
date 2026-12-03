"""Contrato journal.* e encaminhamento agent -> koi-journal-reader."""

import json
import os
import re
from pathlib import Path

import pytest
from koi_shared import OPS
from pydantic import ValidationError

from koi_agent.config import AgentConfig
from koi_agent.operations.docker_forward import ReaderForwarder
from koi_agent.operations.registry import OpError, Registry
from koi_agent.server import AgentServer
from tests.fakes import FakeReader
from tests.test_agent_docker import ask, run_servers

ROOT = Path(__file__).resolve().parents[2]
PARAMS = OPS["journal.unit_logs"].params


def test_contract_is_admin_journal_read_only():
    spec = OPS["journal.unit_logs"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "admin", "journal")
    assert all(not s.mutating for n, s in OPS.items() if n.startswith("journal."))


def test_params_defaults():
    assert PARAMS.model_validate({"unit": "ssh.service"}).model_dump() == \
        {"unit": "ssh.service", "lines": 200, "since_seconds": 0}


@pytest.mark.parametrize("params", [
    {"unit": "-rf.service"}, {"unit": "../x.service"}, {"unit": "x.mount"}, {"unit": "a b.service"},
    {"unit": "ssh.service", "lines": 0}, {"unit": "ssh.service", "lines": 501},
    {"unit": "ssh.service", "since_seconds": -1}, {"unit": "ssh.service", "since_seconds": 604_801},
    {"unit": "ssh.service", "follow": True}, {},
])
def test_params_rejected(params):
    with pytest.raises(ValidationError):
        PARAMS.model_validate(params)


# ---------- encaminhador generalizado ----------

def _code(fwd, op="journal.unit_logs", params=None):
    try:
        fwd.call(op, params or {"unit": "ssh.service", "lines": 1, "since_seconds": 0})
    except OpError as exc:
        return exc.code, exc.message
    return None, None


def test_journal_forwarder_unavailable_uses_journal_prefix(tmp_path):
    code, message = _code(ReaderForwarder(str(tmp_path / "nada.sock"), prefix="journal", label="leitor do journal"))
    assert code == "journal_unavailable" and "journal" in message


@pytest.mark.parametrize("behavior,code", [
    (lambda req: json.dumps({"id": "outro", "ok": True, "result": {}}).encode() + b"\n", "journal_bad_response"),
    (lambda req: b"lixo\n", "journal_bad_response"),
    (lambda req: None, "journal_unavailable"),
    (lambda req: json.dumps({"id": req["id"], "ok": False, "error": {"code": "$(id)", "message": "x"}}).encode() + b"\n",
     "journal_error"),
])
def test_compromised_journal_reader_is_contained(tmp_path, behavior, code):
    with FakeReader(str(tmp_path / "j.sock"), behavior) as fake:
        assert _code(ReaderForwarder(fake.path, timeout=3, prefix="journal", label="leitor do journal"))[0] == code


def test_docker_forwarder_codes_unchanged(tmp_path):
    assert _code(ReaderForwarder(str(tmp_path / "nada.sock")), "docker.info", {})[0] == "docker_unavailable"


# ---------- o agent só encaminha ----------

def _agent(tmp_path, journal_sock):
    cfg = AgentConfig(socket_path=str(tmp_path / "agent.sock"), allowed_uids=frozenset({os.getuid()}),
                      docker_reader_socket=str(tmp_path / "docker.sock"), journal_reader_socket=journal_sock)
    return AgentServer(cfg)


def test_agent_forwards_validated_params_to_journal_reader(tmp_path):
    seen = []

    def reply(req):
        seen.append(req)
        return json.dumps({"id": req["id"], "ok": True, "result": {"entries": []}}).encode() + b"\n"

    with FakeReader(str(tmp_path / "j.sock"), reply) as fake:
        agent = _agent(tmp_path, fake.path)
        resp = run_servers(agent, fn=lambda: ask(agent.config.socket_path, "journal.unit_logs", {"unit": "ssh.service"}))
    assert resp["ok"] and resp["result"] == {"entries": []}
    assert seen[0]["op"] == "journal.unit_logs"
    assert seen[0]["params"] == {"unit": "ssh.service", "lines": 200, "since_seconds": 0}


def test_agent_rejects_bad_params_without_contacting_reader(tmp_path):
    with FakeReader(str(tmp_path / "j.sock"), lambda req: b"") as fake:
        agent = _agent(tmp_path, fake.path)
        resp = run_servers(agent, fn=lambda: ask(agent.config.socket_path, "journal.unit_logs",
                                                 {"unit": "--since=1970.service"}))
    assert resp["error"]["code"] == "invalid_params" and fake.connections == 0


@pytest.mark.parametrize("op", ["journal.raw", "journal.follow", "journal.unit_logs.all"])
def test_agent_rejects_unknown_journal_ops(tmp_path, op):
    with FakeReader(str(tmp_path / "j.sock"), lambda req: b"") as fake:
        agent = _agent(tmp_path, fake.path)
        resp = run_servers(agent, fn=lambda: ask(agent.config.socket_path, op, {"unit": "ssh.service"}))
    assert resp["error"]["code"] == "unknown_op" and fake.connections == 0


def test_agent_registry_routes_by_service(tmp_path):
    reg = Registry(str(tmp_path / "docker.sock"), str(tmp_path / "journal.sock"))
    handler, params = reg.resolve("journal.unit_logs", {"unit": "ssh.service"})
    with pytest.raises(OpError) as exc:
        handler(params)
    assert exc.value.code == "journal_unavailable"  # nunca lê o journal localmente


def test_config_reads_journal_socket_from_env(monkeypatch):
    monkeypatch.setenv("KOI_AGENT_JOURNAL_READER_SOCKET", "/run/x/j.sock")
    assert AgentConfig.from_env().journal_reader_socket == "/run/x/j.sock"
    assert AgentConfig().journal_reader_socket == "/run/koi-journal/reader.sock"


# ---------- só o leitor executa journalctl ----------

def _sources(area):
    for p in (ROOT / area).rglob("*.py"):
        if "__pycache__" not in p.parts and "tests" not in p.parts:
            yield p


@pytest.mark.parametrize("area", ["host-agent/koi_agent", "host-agent/koi_docker_reader", "backend/app", "shared/koi_shared"])
def test_only_journal_reader_runs_journalctl(area):
    pattern = re.compile(r"journalctl|/var/log/journal")
    assert [str(p.relative_to(ROOT)) for p in _sources(area) if pattern.search(p.read_text())] == []
