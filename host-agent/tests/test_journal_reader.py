"""koi-journal-reader: argv fixo do journalctl, parsing e contenção."""

import json
import os
import shutil
import subprocess
import threading

import pytest

from koi_agent.config import AgentConfig
from koi_agent.operations.registry import OpError
from koi_agent.server import AgentServer
from koi_journal_reader import journal
from koi_journal_reader.journal import JOURNALCTL, MAX_TEXT, build_argv, parse, run_journalctl
from koi_journal_reader.registry import JournalRegistry
from tests.test_agent_docker import ask, run_servers

FIELDS = "--output-fields=MESSAGE,PRIORITY,_PID,SYSLOG_IDENTIFIER"


def entry(msg="Accepted publickey for pedro", ts=1796255673_123456, prio="6", pid="42", ident="sshd-session", **extra):
    e = {"__REALTIME_TIMESTAMP": str(ts), "__CURSOR": "s=abc", "MESSAGE": msg, "PRIORITY": prio, "_PID": pid,
         "SYSLOG_IDENTIFIER": ident, **extra}
    return json.dumps({k: v for k, v in e.items() if v is not None})


def output(*lines):
    return ("\n".join(lines) + "\n").encode()


# ---------- argv ----------

def test_argv_without_since():
    assert build_argv("ssh.service", 200, None) == [
        JOURNALCTL, "--no-pager", "--quiet", "-o", "json", FIELDS, "--unit=ssh.service", "--lines=200"]


def test_argv_with_since():
    assert build_argv("ssh.service", 5, 1796250000)[-1] == "--since=@1796250000"


# ---------- execução ----------

def test_run_uses_clean_env_no_shell_and_timeout(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout=b"{}\n", stderr=b"")

    monkeypatch.setattr(journal.subprocess, "run", fake_run)
    assert run_journalctl(build_argv("ssh.service", 1, None)) == b"{}\n"
    assert seen.get("shell", False) is False and seen["timeout"] == journal.TIMEOUT
    assert seen["stdin"] is subprocess.DEVNULL and seen["check"] is False
    assert seen["env"] == {"LANG": "C", "LC_ALL": "C", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": ""}


@pytest.mark.parametrize("behavior", ["missing", "timeout", "rc", "huge"])
def test_run_failures(monkeypatch, behavior):
    def fake_run(argv, **kwargs):
        if behavior == "missing":
            raise FileNotFoundError(argv[0])
        if behavior == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if behavior == "rc":
            return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"\x1b[31mNo journal files\x1b[0m")
        return subprocess.CompletedProcess(argv, 0, stdout=b"x" * (journal.MAX_OUTPUT + 1), stderr=b"")

    monkeypatch.setattr(journal.subprocess, "run", fake_run)
    with pytest.raises(OpError) as exc:
        run_journalctl(["x"])
    assert exc.value.code == "journal_unavailable" and "\x1b" not in exc.value.message


# ---------- parsing ----------

def test_parse_entry():
    entries, truncated = parse(output(entry()))
    assert truncated is False
    assert entries == [{"ts": 1796255673.123456, "priority": 6, "pid": 42, "ident": "sshd-session",
                        "text": "Accepted publickey for pedro"}]


def test_parse_only_allowlisted_fields():
    [e], _ = parse(output(entry(_CMDLINE="/usr/bin/x --token=s3cr3t", _EXE="/x", _UID="0")))
    assert set(e) == {"ts", "priority", "pid", "ident", "text"} and "s3cr3t" not in json.dumps(e)


def test_parse_binary_and_repeated_fields():
    raw = json.dumps({"__REALTIME_TIMESTAMP": "1000000", "MESSAGE": list(b"ol\xc3\xa1 \xff"),
                      "SYSLOG_IDENTIFIER": ["a", "b"], "PRIORITY": None})
    [e], _ = parse(output(raw))
    assert e["text"] == "olá �" and e["ident"] == "a b" and e["priority"] is None and e["ts"] == 1.0


def test_parse_cleans_ansi_and_control_but_keeps_tab():
    [e], _ = parse(output(entry(msg="\x1b[1;31mERRO\x1b[0m\tcampo\x07\x00fim\r")))
    assert e["text"] == "ERRO\tcampofim"


def test_parse_cuts_long_lines_and_flags_truncated():
    [e], truncated = parse(output(entry(msg="a" * (MAX_TEXT + 50))))
    assert len(e["text"]) == MAX_TEXT and truncated is True


def test_parse_skips_invalid_lines():
    entries, _ = parse(b"lixo\n" + output(entry()) + b"[1,2]\n\n" + output(entry(ts="abc")))
    assert len(entries) == 2 and entries[1]["ts"] is None


# ---------- registry ----------

class FakeRun:
    def __init__(self, out=b""):
        self.out = out or output(*[entry(msg=f"linha {i}") for i in range(3)])
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        return self.out


def test_unit_logs_builds_since_from_clock():
    run = FakeRun()
    reg = JournalRegistry(run=run, clock=lambda: 1_800_000_000.7)
    handler, params = reg.resolve("journal.unit_logs", {"unit": "ssh.service", "lines": 3, "since_seconds": 3600})
    result = handler(params)
    assert run.calls == [build_argv("ssh.service", 3, 1_799_996_400)]
    assert result["unit"] == "ssh.service" and result["lines"] == 3 and result["since_seconds"] == 3600
    assert [e["text"] for e in result["entries"]] == ["linha 0", "linha 1", "linha 2"]


def test_unit_logs_caps_entries_to_lines():
    reg = JournalRegistry(run=FakeRun(output(*[entry(msg=f"l{i}") for i in range(10)])))
    handler, params = reg.resolve("journal.unit_logs", {"unit": "ssh.service", "lines": 2})
    assert [e["text"] for e in handler(params)["entries"]] == ["l8", "l9"]


def test_busy_when_too_many_concurrent_reads():
    gate = threading.Event()

    def slow(argv):
        gate.wait(5)
        return b""

    reg = JournalRegistry(run=slow, busy_wait=0.1)
    handler, params = reg.resolve("journal.unit_logs", {"unit": "ssh.service"})
    threads = [threading.Thread(target=handler, args=(params,)) for _ in range(journal.MAX_CONCURRENT)]
    for t in threads:
        t.start()
    try:
        with pytest.raises(OpError) as exc:
            handler(params)
        assert exc.value.code == "journal_busy"
    finally:
        gate.set()
        for t in threads:
            t.join()


@pytest.mark.parametrize("op", ["system.snapshot", "docker.info", "processes.list", "services.list"])
def test_reader_only_runs_journal_ops(op):
    with pytest.raises(OpError) as exc:
        JournalRegistry(run=FakeRun()).resolve(op, {})
    assert exc.value.code == "unknown_op"


# ---------- servidor e cadeia completa ----------

def _reader(tmp_path, allowed, run):
    cfg = AgentConfig(socket_path=str(tmp_path / "journal.sock"), allowed_uids=frozenset(allowed))
    return AgentServer(cfg, JournalRegistry(run=run))


def test_reader_refuses_peer_not_allowed(tmp_path):
    run = FakeRun()
    reader = _reader(tmp_path, {os.getuid() + 1}, run)

    async def scenario():
        try:
            return await ask(reader.config.socket_path, "journal.unit_logs", {"unit": "ssh.service"})
        except (json.JSONDecodeError, ConnectionResetError):
            return None

    assert run_servers(reader, fn=scenario) is None and run.calls == []


def test_full_chain_agent_to_reader(tmp_path):
    run = FakeRun()
    reader = _reader(tmp_path, {os.getuid()}, run)
    agent = AgentServer(AgentConfig(socket_path=str(tmp_path / "agent.sock"), allowed_uids=frozenset({os.getuid()}),
                                    docker_reader_socket=str(tmp_path / "nada.sock"),
                                    journal_reader_socket=reader.config.socket_path))
    resp = run_servers(reader, agent, fn=lambda: ask(agent.config.socket_path, "journal.unit_logs",
                                                     {"unit": "ssh.service", "lines": 5}))
    assert resp["ok"] and len(resp["result"]["entries"]) == 3
    assert run.calls == [build_argv("ssh.service", 5, None)]


@pytest.mark.skipif(shutil.which("journalctl") != JOURNALCTL, reason="sem journalctl")
def test_real_journalctl():
    reg = JournalRegistry()
    handler, params = reg.resolve("journal.unit_logs", {"unit": "systemd-journald.service", "lines": 5})
    result = handler(params)  # sem o grupo systemd-journal pode vir vazio, mas nunca falha
    assert set(result) == {"unit", "lines", "since_seconds", "truncated", "entries"}
    assert all(set(e) == {"ts", "priority", "pid", "ident", "text"} for e in result["entries"])
