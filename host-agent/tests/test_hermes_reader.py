"""koi-hermes-reader: classificação dos logs do Hermes sem conteúdo, tail limitado e contenção."""

import json
import os

import pytest
from koi_shared import OPS

from koi_agent.config import AgentConfig
from koi_agent.operations.registry import OpError, Registry
from koi_agent.server import AgentServer
from koi_hermes_reader import logs
from koi_hermes_reader.logs import EVENT_FIELDS, classify, parse_line, read_tail
from koi_hermes_reader.registry import HermesRegistry
from tests.fakes import FakeReader
from tests.test_agent_docker import ask, run_servers

SECRET_USER = "Pedro Castro"
SECRET_TEXT = "me lembra de pagar o boleto 4242"


def L(msg, level="INFO", logger="gateway.run", ts="2026-12-03 05:01:02,123", session=None):
    sess = f" [{session}]" if session else ""
    return f"{ts} {level}{sess} {logger}: {msg}"


GATEWAY_LINES = [
    L("Starting Hermes Gateway..."),
    L("Gateway running with 2 platform(s)"),
    L("✓ telegram connected"),
    L(f"inbound message: platform=telegram user={SECRET_USER} chat=c12345 text_len=42 reply_to_id=None"),
    L("response ready: platform=telegram chat=12345 session=agent:main:telegram:dm:12345 elapsed=7.4s api_calls=3 response=812 chars"),
    L("[Telegram] Sending response (812 chars) to 12345", logger="gateway.platforms.base"),
    L("[Telegram] Primary Telegram API endpoint failed: ConnectError('')", logger="hermes_x.platforms.telegram.telegram_net"),
    L("Shutdown requested reason=signal clean=no pending=0", level="WARNING"),
    L("algo novo que ninguém conhece", level="WARNING", logger="gateway.novidade"),
    L(f"conversa: {SECRET_TEXT}", level="DEBUG"),
    "Traceback (most recent call last):",
    '  File "/opt/hermes/agent/chat_completion.py", line 10, in _call',
]

AGENT_LINES = [
    L("API call #7 model=claude-sonnet-4-5 [anthropic] provider=claude-code in=1200 out=300 total=1500",
      logger="agent.conversation", session="20261203_050102_ab12cd"),
    L("Streaming failed before delivery: APIStatusError(status 429, 'rate limit reached')", level="ERROR",
      logger="agent.chat_completion", session="20261203_050102_ab12cd"),
    L("API call failed (attempt 2) error_type=RateLimit provider=claude-code model=claude-sonnet-4-5",
      level="WARNING", logger="agent.conversation"),
    L("Unhandled exception in tool", level="ERROR", logger="agent.tool_executor"),
    L("memory monitor rss=812MB gateway pid=7", logger="hermes_cli.memory"),
    L(f"inbound message: platform=telegram user={SECRET_USER} chat=1 text_len=5", logger="gateway.run"),  # duplica gateway.log
]


def kinds(lines, source):
    return [e["kind"] for e in (classify(parse_line(x), source) for x in lines) if e]


def test_gateway_log_classification():
    assert kinds(GATEWAY_LINES, "gateway") == [
        "gateway_starting", "gateway_running", "platform_connected", "message_received", "response_sent",
        "telegram_error", "gateway_shutdown"]


def test_agent_log_classification_skips_gateway_duplicates():
    assert kinds(AGENT_LINES, "agent") == ["api_call", "provider_rate_limit", "provider_error", "agent_error"]


def test_fields_are_allowlisted_and_never_carry_content():
    events = [e for e in (classify(parse_line(x), "gateway") for x in GATEWAY_LINES) if e]
    events += [e for e in (classify(parse_line(x), "agent") for x in AGENT_LINES) if e]
    dump = json.dumps(events)
    for secret in (SECRET_USER, "Pedro", SECRET_TEXT, "boleto", "c12345", "12345", "agent:main", "ab12cd"):
        assert secret not in dump, secret
    assert all(set(e) == set(EVENT_FIELDS) for e in events)


def test_extracted_values():
    resp = classify(parse_line(GATEWAY_LINES[4]), "gateway")
    assert (resp["platform"], resp["api_calls"], resp["chars"], resp["duration"]) == ("telegram", 3, 812, 7.4)
    assert resp["ts"] == 1796274062.123  # 2026-12-03 05:01:02,123 UTC
    api = classify(parse_line(AGENT_LINES[0]), "agent")
    assert (api["model"], api["provider"]) == ("claude-sonnet-4-5", "claude-code")
    running = classify(parse_line(GATEWAY_LINES[1]), "gateway")
    assert running["count"] == 2
    err = classify(parse_line(AGENT_LINES[3]), "agent")
    assert err["detail"] == "agent.tool_executor"


def test_hostile_model_and_platform_names_are_neutralized():
    e = classify(parse_line(L("API call #1 model=<script> provider=x;rm", logger="agent.conversation")), "agent")
    assert e["model"] is None and e["provider"] is None
    e = classify(parse_line(L("inbound message: platform=tele\x1bgram user=x")), "gateway")
    assert e["platform"] is None


def test_unknown_warning_counts():
    assert logs.is_unknown(parse_line(GATEWAY_LINES[8]), "gateway") is True
    assert logs.is_unknown(parse_line(GATEWAY_LINES[2]), "gateway") is False
    assert parse_line("linha sem horário") is None


def test_read_tail_limits_bytes_and_drops_partial_first_line(tmp_path):
    f = tmp_path / "x.log"
    f.write_text("primeira-linha-longa\nsegunda\nterceira\n")
    assert read_tail(str(f), max_bytes=17) == ["segunda", "terceira"]
    assert read_tail(str(tmp_path / "nao-existe.log"), max_bytes=100) == []


def write_logs(tmp_path, gateway=GATEWAY_LINES, agent=AGENT_LINES):
    (tmp_path / "gateway.log").write_text("\n".join(gateway) + "\n")
    (tmp_path / "agent.log").write_text("\n".join(agent) + "\n")
    return str(tmp_path)


def test_registry_filters_by_since_and_reports_state(tmp_path):
    d = write_logs(tmp_path, gateway=GATEWAY_LINES + [L("Starting Hermes Gateway...", ts="2026-12-01 00:00:00,000")])
    reg = HermesRegistry(logs_dir=d, clock=lambda: 1796274062.123 + 60)
    handler, params = reg.resolve("hermes.events", {"since_seconds": 3600})
    out = handler(params)
    assert [e["kind"] for e in out["events"]].count("gateway_starting") == 1  # a de 01/12 ficou fora da janela
    assert out["model"] == "claude-sonnet-4-5" and out["provider"] == "claude-code"
    assert out["unknown"] == 1 and out["files"] == {"gateway.log": True, "agent.log": True}
    assert SECRET_TEXT not in json.dumps(out) and SECRET_USER not in json.dumps(out)


def test_registry_without_logs_dir_is_unavailable(tmp_path):
    reg = HermesRegistry(logs_dir=str(tmp_path / "sumiu"))
    handler, params = reg.resolve("hermes.events", {})
    with pytest.raises(OpError) as exc:
        handler(params)
    assert exc.value.code == "hermes_unavailable"


@pytest.mark.parametrize("op", ["system.snapshot", "docker.info", "journal.unit_logs", "hermes.raw"])
def test_reader_only_runs_hermes_ops(op, tmp_path):
    with pytest.raises(OpError):
        HermesRegistry(logs_dir=str(tmp_path)).resolve(op, {})


def test_contract():
    spec = OPS["hermes.events"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "admin", "hermes")


def test_agent_forwards_hermes_ops_and_never_reads_logs(tmp_path):
    reg = Registry(str(tmp_path / "d.sock"), str(tmp_path / "j.sock"), str(tmp_path / "h.sock"))
    handler, params = reg.resolve("hermes.events", {})
    with pytest.raises(OpError) as exc:
        handler(params)
    assert exc.value.code == "hermes_unavailable"


def test_full_chain_agent_to_hermes_reader(tmp_path):
    d = write_logs(tmp_path)
    reader = AgentServer(AgentConfig(socket_path=str(tmp_path / "h.sock"), allowed_uids=frozenset({os.getuid()})),
                         HermesRegistry(logs_dir=d, clock=lambda: 1796274062.123 + 60))
    agent = AgentServer(AgentConfig(socket_path=str(tmp_path / "a.sock"), allowed_uids=frozenset({os.getuid()}),
                                    docker_reader_socket=str(tmp_path / "x.sock"),
                                    journal_reader_socket=str(tmp_path / "y.sock"),
                                    hermes_reader_socket=reader.config.socket_path))
    resp = run_servers(reader, agent, fn=lambda: ask(agent.config.socket_path, "hermes.events", {"since_seconds": 3600}))
    assert resp["ok"] and resp["result"]["model"] == "claude-sonnet-4-5"


def test_config_env(monkeypatch):
    monkeypatch.setenv("KOI_AGENT_HERMES_READER_SOCKET", "/run/x/h.sock")
    assert AgentConfig.from_env().hermes_reader_socket == "/run/x/h.sock"


def test_compromised_hermes_reader_is_contained(tmp_path):
    from koi_agent.operations.docker_forward import ReaderForwarder
    with FakeReader(str(tmp_path / "h.sock"), lambda req: b"lixo\n") as fake:
        with pytest.raises(OpError) as exc:
            ReaderForwarder(fake.path, timeout=3, prefix="hermes", label="leitor do Hermes").call("hermes.events", {})
    assert exc.value.code == "hermes_bad_response"


@pytest.mark.parametrize("msg", [
    "[Telegram] Telegram polling error, will reconnect: Bad Gateway",
    "[Telegram] Telegram network error (attempt 2), reconnecting in 10s. Error: Timed out",
])
def test_telegram_reconnect_warnings_are_telegram_errors(msg):
    p = parse_line(L(msg, level="WARNING", logger="hermes_plugins.platforms__telegram.adapter"))
    assert classify(p, "gateway")["kind"] == "telegram_error" and logs.is_unknown(p, "gateway") is False
