"""Terminal: gramática fechada, injeção recusada, comandos, confirmação, limites e auditoria."""

import asyncio
import json
import time

import pytest
from sqlalchemy import select

from app.core.security import hash_password
from app.database.models import AuditLog, User
from app.database.session import dispose_db, sessionmaker
from app.services import docker_metrics, process_metrics, service_metrics, terminal
from app.services.agent_client import AgentError
from app.services.metrics import hub
from app.services.terminal import TerminalError, clean_output, parse
from tests.conftest import CSRF, PASSWORD, login


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


def audits():
    async def inner():
        async with sessionmaker()() as db:
            return list((await db.execute(select(AuditLog).where(AuditLog.action == "terminal.exec")
                                          .order_by(AuditLog.id))).scalars())
    return run(inner)


def term(client, line, confirm=False):
    return client.post("/api/terminal/run", json={"line": line, "confirm": confirm}, headers=CSRF).json()


# ---------- gramática ----------

@pytest.mark.parametrize("line", [
    "status; rm -rf /", "status && id", "status | cat", "ps > /tmp/x", "svc logs $(id).service", "svc logs `id`.service",
    "docker logs hermes\nid", "svc status ssh.service #", "ps cpu 10 &", "status\x1b[31m", "svc logs ../etc.service",
    "docker logs ../../x", "help 'status'", 'help "x"', "ports *", "ps ~", "svc logs ssh.service -f", "x" * 201,
    "", "   ", "sudo status", "bash", "sh -c id", "shell", "docker exec hermes", "svc restart ssh.service",
])
def test_injection_and_unknown_are_rejected(line):
    with pytest.raises(TerminalError):
        parse(line)


@pytest.mark.parametrize("line,args", [
    ("ps mem 10", ["mem", 10]), ("ps", ["cpu", 15]), ("svc logs ssh.service 20", ["ssh.service", 20]),
    ("svc   status   ssh.service", ["ssh.service"]), ("docker logs hermes", ["hermes", 50]), ("ssh 48", [48]),
])
def test_valid_lines(line, args):
    assert parse(line)[1] == args


@pytest.mark.parametrize("line", ["ps cpu 51", "ps disco", "svc logs ssh.service 201", "ssh 0", "fw 169",
                                  "svc status", "docker logs", "status extra", "svc logs x.mount"])
def test_bad_arguments(line):
    with pytest.raises(TerminalError):
        parse(line)


def test_clean_output_strips_control_and_caps():
    lines, truncated = clean_output(["ok\x1b[31m vermelho\x07"] + ["x"] * 500)
    assert lines[0] == "ok vermelho" and len(lines) == terminal.MAX_LINES and truncated


def test_no_process_execution_anywhere_in_terminal():
    """Pela árvore sintática (comentários não contam): nada de subprocess/os/pty nem eval/exec/system."""
    import ast
    import inspect
    for mod in (terminal, __import__("app.api.terminal", fromlist=["x"])):
        tree = ast.parse(inspect.getsource(mod))
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert not {"subprocess", "os", "pty", "shlex", "pexpect"} & imported, mod.__name__
        calls = {n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
                 for n in ast.walk(tree) if isinstance(n, ast.Call)}
        assert not {"eval", "exec", "system", "Popen", "popen", "spawn", "create_subprocess_exec",
                    "create_subprocess_shell"} & calls, mod.__name__


# ---------- rota ----------

@pytest.fixture
def state(monkeypatch):
    snap = {"ts": time.time(), "cpu": {"percent": 12.5, "load": [0.5, 0.4, 0.3]},
            "memory": {"total": 2 << 30, "used": 1 << 30, "available": 1 << 30, "percent": 50.0, "swap_total": 0, "swap_used": 0},
            "disks": [{"mountpoint": "/", "device": "/dev/sda4", "used": 10 << 30, "total": 38 << 30, "percent": 30.0}],
            "network": {"rx_bps": 1000, "tx_bps": 500}, "uptime": 90000, "processes": 133}
    monkeypatch.setattr(hub, "latest", snap)
    monkeypatch.setattr(hub, "agent_ok", True)
    ps = process_metrics.ProcessState(available=True, processes=[
        {"pid": 10, "user": "root", "cpu_percent": 5.0, "mem_rss": 300 << 20, "status": "sleeping", "name": "dockerd"},
        {"pid": 11, "user": "pedro", "cpu_percent": 9.0, "mem_rss": 100 << 20, "status": "running", "name": "python"}])
    monkeypatch.setattr(process_metrics, "process_state", ps)
    ss = service_metrics.ServiceState(available=True, services=[
        {"unit": "ssh.service", "description": "OpenBSD Secure Shell", "load": "loaded", "active": "active", "sub": "running",
         "enabled": "disabled", "main_pid": 42, "result": "success", "exit_status": 0, "restarts": 0,
         "active_since": time.time() - 3600, "triggered_by": ["ssh.socket"]},
        {"unit": "app.service", "description": None, "load": "loaded", "active": "failed", "sub": "failed",
         "enabled": "enabled", "main_pid": None, "result": "exit-code", "exit_status": 1, "restarts": 3,
         "active_since": None, "triggered_by": []}])
    monkeypatch.setattr(service_metrics, "service_state", ss)


class FakeAgent:
    def __init__(self):
        self.calls = []

    async def call(self, op, params=None):
        self.calls.append((op, params))
        if op == "journal.unit_logs":
            return {"entries": [{"ts": 1.0, "ident": "sshd", "pid": 7, "text": "Accepted publickey \x1b[31mfor pedro"}]}
        if op == "net.listening":
            return {"sockets": [{"proto": "tcp", "family": 4, "address": "0.0.0.0", "port": 22},
                                {"proto": "tcp", "family": 4, "address": "127.0.0.1", "port": 8443}]}
        if op == "docker.containers.logs":
            raise AgentError("not_found", "container não encontrado")
        raise AssertionError(op)


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent()
    monkeypatch.setattr(terminal, "get_agent", lambda: fake)
    return fake


def test_admin_only_and_csrf(client):
    assert client.post("/api/terminal/run", json={"line": "status"}, headers=CSRF).status_code == 401

    async def seed():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    run(seed)
    client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF)
    assert client.post("/api/terminal/run", json={"line": "status"}, headers=CSRF).status_code == 403
    client.post("/api/auth/logout", headers=CSRF)
    login(client)
    assert client.post("/api/terminal/run", json={"line": "status"}).status_code == 403  # sem CSRF


def test_status_ps_svc_and_ports(client, state, agent):
    login(client)
    out = term(client, "status")
    assert out["ok"] and out["lines"][0].startswith("cpu      12.5%")
    ps = term(client, "ps cpu 1")["lines"]
    assert len(ps) == 2 and "python" in ps[1]
    assert "app.service" in "\n".join(term(client, "svc list failed")["lines"])
    st = term(client, "svc status ssh.service")["lines"]
    assert "ativada por ssh.socket" in st[2]
    ports = term(client, "ports")["lines"]
    assert "todas as interfaces" in ports[1] and "só local" in ports[2]


def test_logs_require_confirmation_then_run(client, state, agent):
    login(client)
    first = term(client, "svc logs ssh.service 5")
    assert first["needs_confirm"] and "continuar? [s/N]" in first["prompt"] and agent.calls == []
    assert audits() == []  # nada executado, nada a auditar
    second = term(client, "svc logs ssh.service 5", confirm=True)
    assert second["ok"] and second["lines"][0].endswith("Accepted publickey for pedro")  # ANSI removido
    assert agent.calls == [("journal.unit_logs", {"unit": "ssh.service", "lines": 5, "since_seconds": 0})]


def test_every_execution_is_audited_without_output(client, state, agent):
    login(client)
    term(client, "svc logs ssh.service 5", confirm=True)
    term(client, "status; id")
    term(client, "docker logs fantasma", confirm=True)
    rows = audits()
    assert [(r.success, json.loads(r.detail)["line"]) for r in rows] == [
        (True, "svc logs ssh.service 5"), (False, "status; id"), (False, "docker logs fantasma 50")]
    assert "Accepted" not in rows[0].detail and json.loads(rows[0].detail)["lines"] == 1
    assert json.loads(rows[2].detail)["reason"].startswith("docker.containers.logs")


def test_rejected_line_is_answered_not_executed(client, state, agent):
    login(client)
    r = term(client, "status && cat /etc/shadow")
    assert r["ok"] is False and "caracteres não permitidos" in r["error"] and agent.calls == []


def test_timeout(client, state, agent, monkeypatch):
    async def slow(_args):
        await asyncio.sleep(5)
        return ["nunca"]
    monkeypatch.setattr(terminal, "TIMEOUT", 0.2)
    monkeypatch.setitem(terminal.COMMANDS, "uptime", terminal.Command("uptime", "x", slow))
    login(client)
    r = term(client, "uptime")
    assert r["ok"] is False and "tempo esgotado" in r["error"]


def test_help(client, state, agent):
    login(client)
    lines = term(client, "help")["lines"]
    assert any(line.strip().startswith("svc logs <unit> [N]") for line in lines)
    assert term(client, "help svc logs")["lines"][0] == "svc logs <unit> [N]"


def test_rate_limit(client, state, agent):
    login(client)
    codes = [client.post("/api/terminal/run", json={"line": "uptime"}, headers=CSRF).status_code for _ in range(31)]
    assert codes[-1] == 429 and codes[:30] == [200] * 30


def test_body_validation(client):
    login(client)
    assert client.post("/api/terminal/run", json={"line": "status", "x": 1}, headers=CSRF).status_code == 422
    assert client.post("/api/terminal/run", json={"line": "a" * 1001}, headers=CSRF).status_code == 422


def test_unknown_subcommand_message_mentions_read_only():
    with pytest.raises(TerminalError) as exc:
        parse("svc restart ssh.service")
    assert exc.value.message == "svc restart: comando desconhecido (terminal só leitura; digite help)"
