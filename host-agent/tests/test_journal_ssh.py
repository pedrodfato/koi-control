"""journal.ssh_events: parser de mensagens do OpenSSH e argv fixo do journalctl."""

import json

import pytest
from koi_shared import OPS

from koi_journal_reader.journal import JOURNALCTL
from koi_journal_reader.registry import JournalRegistry
from koi_journal_reader.ssh import build_ssh_argv, clean_user, parse_ssh

FIELDS = "--output-fields=MESSAGE,_PID,SYSLOG_IDENTIFIER"


def line(msg, ident="sshd-session", ts=1796300000_000000, pid="4242"):
    return json.dumps({"__REALTIME_TIMESTAMP": str(ts), "MESSAGE": msg, "SYSLOG_IDENTIFIER": ident, "_PID": pid})


def parse(*msgs, ident="sshd-session"):
    return parse_ssh(("\n".join(line(m, ident) for m in msgs) + "\n").encode())


def one(msg, ident="sshd-session"):
    events, unparsed = parse(msg, ident=ident)
    assert unparsed == 0, msg
    assert len(events) == 1, msg
    e = events[0]
    return (e["kind"], e["user"], e["user_valid"], e["ip"], e["port"], e["method"])


@pytest.mark.parametrize("msg,expected", [
    ("Accepted publickey for pedro from 179.90.217.136 port 54406 ssh2: ED25519 SHA256:abc",
     ("accepted", "pedro", True, "179.90.217.136", 54406, "publickey")),
    ("Accepted password for root from 2001:db8::7 port 50022 ssh2",
     ("accepted", "root", True, "2001:db8::7", 50022, "password")),
    ("Failed password for root from 45.12.0.9 port 41234 ssh2",
     ("failed", "root", True, "45.12.0.9", 41234, "password")),
    ("Failed password for invalid user oracle from 45.12.0.9 port 41236 ssh2",
     ("failed", "oracle", False, "45.12.0.9", 41236, "password")),
    ("Failed none for invalid user admin from 45.12.0.9 port 41237 ssh2",
     ("failed", "admin", False, "45.12.0.9", 41237, "none")),
    ("Invalid user ubnt from 103.1.2.3 port 33333",
     ("invalid_user", "ubnt", False, "103.1.2.3", 33333, None)),
    ("Invalid user  from 103.1.2.3 port 33334",
     ("invalid_user", "(vazio)", False, "103.1.2.3", 33334, None)),
    ("error: maximum authentication attempts exceeded for root from 45.12.0.9 port 41240 ssh2 [preauth]",
     ("max_auth", "root", True, "45.12.0.9", 41240, None)),
    ("error: maximum authentication attempts exceeded for invalid user test from 45.12.0.9 port 41241 ssh2 [preauth]",
     ("max_auth", "test", False, "45.12.0.9", 41241, None)),
    ("Connection closed by authenticating user root 45.12.0.9 port 41242 [preauth]",
     ("preauth_close", "root", True, "45.12.0.9", 41242, None)),
    ("Disconnected from invalid user guest 45.12.0.9 port 41243 [preauth]",
     ("preauth_close", "guest", False, "45.12.0.9", 41243, None)),
    ("Connection reset by 45.12.0.9 port 41244 [preauth]",
     ("preauth_close", None, None, "45.12.0.9", 41244, None)),
])
def test_recognized_messages(msg, expected):
    assert one(msg) == expected


@pytest.mark.parametrize("msg", [
    "pam_unix(sshd:session): session opened for user pedro(uid=1000) by pedro(uid=0)",
    "pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh ruser= rhost=45.12.0.9  user=root",
    "Received disconnect from 45.12.0.9 port 41245:11: Bye Bye [preauth]",
    "Disconnected from user pedro 179.90.217.136 port 54406",
    "Connection from 45.12.0.9 port 41246 on 10.0.0.2 port 22 rdomain \"\"",
    "banner exchange: Connection from 45.12.0.9 port 41247: invalid format",
    "error: kex_exchange_identification: Connection closed by remote host",
    "Timeout before authentication for 45.12.0.9 port 41248",
    "Server listening on 0.0.0.0 port 22.",
    "Unable to negotiate with 45.12.0.9 port 41249: no matching host key type found.",
    "drop connection #0 from [45.12.0.9]:41250 on [10.0.0.2]:22 penalty: failed authentication",
    "srclimit_penalise: ipv4: new 45.12.0.0/24 deferred penalty of 5 seconds for penalty: connections without attempting authentication",
    "Postponed publickey for pedro from 179.90.217.136 port 54407 ssh2 [preauth]",
])
def test_known_noise_is_ignored_not_unparsed(msg):
    assert parse(msg) == ([], 0)


def test_unknown_sshd_line_counts_as_unparsed():
    assert parse("Mensagem nova do OpenSSH 11 que ninguém conhece") == ([], 1)


def test_other_identifiers_are_skipped():
    assert parse("Started ssh.service - OpenBSD Secure Shell server.", ident="systemd") == ([], 0)


def test_hostile_usernames_are_neutralized():
    kind, user, *_ = one("Invalid user \x1b[31m<script>alert(1)</script> from 103.1.2.3 port 1")
    assert kind == "invalid_user" and user == "(inválido)"
    assert clean_user("a" * 40) == "a" * 32
    assert clean_user("deploy@srv.x-1_ok") == "deploy@srv.x-1_ok"


def test_invalid_ip_or_port_is_unparsed():
    assert parse("Failed password for root from not-an-ip port 1 ssh2") == ([], 1)
    assert parse("Failed password for root from 1.2.3.4 port 99999 ssh2") == ([], 1)


def test_timestamp_and_only_allowlisted_fields():
    events, _ = parse("Failed password for root from 45.12.0.9 port 41234 ssh2")
    assert events[0]["ts"] == 1796300000.0
    assert set(events[0]) == {"ts", "kind", "user", "user_valid", "ip", "port", "method"}


def test_argv_is_fixed():
    assert build_ssh_argv(1796300000, 500) == [
        JOURNALCTL, "--no-pager", "--quiet", "-o", "json", FIELDS, "--unit=ssh.service", "--unit=sshd.service",
        "--lines=500", "--since=@1796300000"]


class FakeRun:
    def __init__(self, out):
        self.out, self.calls = out, []

    def __call__(self, argv):
        self.calls.append(argv)
        return self.out


def test_registry_op_returns_structured_events_and_truncation():
    out = ("\n".join([line("Failed password for root from 45.12.0.9 port 1 ssh2"),
                      line("Algo desconhecido"), line("Invalid user x from 45.12.0.9 port 2")]) + "\n").encode()
    run = FakeRun(out)
    reg = JournalRegistry(run=run, clock=lambda: 1_800_000_000.0)
    handler, params = reg.resolve("journal.ssh_events", {"since_seconds": 600, "limit": 3})
    result = handler(params)
    assert run.calls == [build_ssh_argv(1_799_999_400, 3)]
    assert [e["kind"] for e in result["events"]] == ["failed", "invalid_user"]
    assert result["unparsed"] == 1 and result["truncated"] is True and result["since_seconds"] == 600
    assert "Algo desconhecido" not in json.dumps(result)


@pytest.mark.parametrize("params", [{"since_seconds": 59}, {"since_seconds": 604_801}, {"limit": 0},
                                    {"limit": 5001}, {"unit": "x.service"}])
def test_params_rejected(params):
    from koi_agent.operations.registry import OpError
    with pytest.raises(OpError):
        JournalRegistry(run=FakeRun(b"")).resolve("journal.ssh_events", params)


def test_contract():
    spec = OPS["journal.ssh_events"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "admin", "journal")
