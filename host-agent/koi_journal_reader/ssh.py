"""Eventos de SSH a partir do journal (OpenSSH: sshd, sshd-session, sshd-auth).

Devolve só eventos estruturados (tipo, usuário, IP, porta, método); a linha bruta
nunca sai daqui. Usuário fora da allowlist de caracteres vira "(inválido)": quem
controla esse texto é quem está do outro lado da internet. Linhas do sshd que não
casam nem com um evento nem com o ruído conhecido contam em ``unparsed``, para um
formato novo do OpenSSH não passar despercebido.
"""

import ipaddress
import json
import re

from koi_journal_reader.journal import JOURNALCTL

SSH_IDENTS = {"sshd", "sshd-session", "sshd-auth"}
MAX_USER = 32
_USER_OK = re.compile(r"^[A-Za-z0-9._@-]+$")

_PATTERNS = [
    ("accepted", re.compile(r"^Accepted (?P<method>\S+) for (?P<user>\S+) from (?P<ip>\S+) port (?P<port>\d+)"), True),
    ("failed", re.compile(r"^Failed (?P<method>\S+) for invalid user (?P<user>.*?) from (?P<ip>\S+) port (?P<port>\d+)"), False),
    ("failed", re.compile(r"^Failed (?P<method>\S+) for (?P<user>\S+) from (?P<ip>\S+) port (?P<port>\d+)"), True),
    ("invalid_user", re.compile(r"^Invalid user (?P<user>.*?) from (?P<ip>\S+) port (?P<port>\d+)"), False),
    ("max_auth", re.compile(r"^error: maximum authentication attempts exceeded for (?P<inv>invalid user )?"
                            r"(?P<user>.*?) from (?P<ip>\S+) port (?P<port>\d+)"), None),
    ("preauth_close", re.compile(r"^(?:Connection (?:closed|reset) by|Disconnected from) (?P<who>authenticating|invalid)"
                                 r" user (?P<user>.*?) (?P<ip>\S+) port (?P<port>\d+) \[preauth\]"), None),
    ("preauth_close", re.compile(r"^Connection (?:closed|reset) by (?P<ip>\S+) port (?P<port>\d+) \[preauth\]"), None),
]

# mensagens conhecidas que não são tentativa de autenticação (ou duplicam outra linha)
_NOISE = re.compile(
    r"^(pam_unix\(|pam_systemd\(|Received disconnect from|Disconnected from user |Connection from |banner exchange:|"
    r"error: kex_exchange_identification|kex_exchange_identification|Timeout before authentication|Server listening|"
    r"Unable to negotiate|drop connection|srclimit_penalise|Postponed |Received signal|Close session|Starting session|"
    r"User child is on pid|Exiting|ssh_dispatch_run_fatal|error: Protocol major versions differ|Bad protocol version|"
    r"Did not receive identification|beginning MaxStartups|exited MaxStartups|fatal: |Read error|"
    r"error: beginning MaxStartups|Disconnecting |PAM |pam_|Connection closed by \S+ port \d+$|"
    r"Connection reset by \S+ port \d+$|debug)"
)


def clean_user(raw: str) -> str:
    if raw == "":
        return "(vazio)"
    if not _USER_OK.match(raw):
        return "(inválido)"
    return raw[:MAX_USER]


def build_ssh_argv(since_epoch: int, limit: int) -> list[str]:
    return [JOURNALCTL, "--no-pager", "--quiet", "-o", "json", "--output-fields=MESSAGE,_PID,SYSLOG_IDENTIFIER",
            "--unit=ssh.service", "--unit=sshd.service", f"--lines={limit}", f"--since=@{since_epoch}"]


def _text(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(isinstance(v, int) and 0 <= v < 256 for v in value):
        return bytes(value).decode(errors="replace")
    return None


def _event(kind: str, m: re.Match, valid: bool | None, ts: float | None) -> dict | None:
    try:
        ip = str(ipaddress.ip_address(m.group("ip")))
    except ValueError:
        return None
    port = int(m.group("port"))
    if not 0 < port < 65536:
        return None
    groups = m.groupdict()
    user = clean_user(groups["user"]) if "user" in groups and groups["user"] is not None else None
    if kind == "max_auth":
        valid = not groups.get("inv")
    elif kind == "preauth_close":
        valid = None if "who" not in groups else groups["who"] == "authenticating"
    method = groups.get("method")
    return {"ts": ts, "kind": kind, "user": user, "user_valid": valid, "ip": ip, "port": port,
            "method": method[:32] if method else None}


def parse_ssh(output: bytes) -> tuple[list[dict], int]:
    events, unparsed = [], 0
    for raw in output.splitlines():
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict) or _text(entry.get("SYSLOG_IDENTIFIER")) not in SSH_IDENTS:
            continue
        msg = (_text(entry.get("MESSAGE")) or "").strip()
        try:
            ts = int(entry.get("__REALTIME_TIMESTAMP")) / 1_000_000
        except (TypeError, ValueError):
            ts = None
        for kind, pattern, valid in _PATTERNS:
            m = pattern.match(msg)
            if m:
                event = _event(kind, m, valid, ts)
                if event is None:
                    unparsed += 1
                else:
                    events.append(event)
                break
        else:
            if not _NOISE.match(msg):
                unparsed += 1
    return events, unparsed
