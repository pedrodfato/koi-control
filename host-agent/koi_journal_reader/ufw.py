"""Bloqueios do UFW a partir das mensagens do kernel no journal.

Só sai origem, destino, protocolo, porta de destino e interface. MAC, TTL, IDs e o
resto da linha ficam aqui. Origem e destino passam por ``ipaddress``; protocolo por
allowlist. Linha "[UFW BLOCK]" que não fecha conta em ``unparsed``.
"""

import ipaddress
import json
import re

from koi_journal_reader.journal import JOURNALCTL

_PREFIX = re.compile(r"^\[UFW (?:LIMIT )?BLOCK\] ")
_FIELD = re.compile(r"(\w+)=(\S*)")
_IFACE = re.compile(r"^[A-Za-z0-9._@-]{1,16}$")
PROTOS = {"TCP", "UDP", "ICMP", "ICMPv6", "UDPLITE", "SCTP", "2"}


def build_ufw_argv(since_epoch: int, limit: int) -> list[str]:
    return [JOURNALCTL, "--no-pager", "--quiet", "-o", "json", "--output-fields=MESSAGE", "_TRANSPORT=kernel",
            f"--lines={limit}", f"--since=@{since_epoch}"]


def _ip(value: str | None) -> str | None:
    try:
        return str(ipaddress.ip_address(value)) if value else None
    except ValueError:
        return None


def parse_ufw(output: bytes) -> tuple[list[dict], int]:
    events, unparsed = [], 0
    for raw in output.splitlines():
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        msg = entry.get("MESSAGE") if isinstance(entry, dict) else None
        if isinstance(msg, list) and all(isinstance(v, int) and 0 <= v < 256 for v in msg):
            msg = bytes(msg).decode(errors="replace")
        if not isinstance(msg, str) or not _PREFIX.match(msg):
            continue
        fields = dict(_FIELD.findall(msg))
        src, dst, proto = _ip(fields.get("SRC")), _ip(fields.get("DST")), fields.get("PROTO")
        dport = fields.get("DPT")
        if not src or not dst or proto not in PROTOS or (dport is not None and not (dport.isdigit() and 0 < int(dport) < 65536)):
            unparsed += 1
            continue
        try:
            ts = int(entry.get("__REALTIME_TIMESTAMP")) / 1_000_000
        except (TypeError, ValueError):
            ts = None
        iface = fields.get("IN")
        events.append({"ts": ts, "src": src, "dst": dst, "proto": proto, "dport": int(dport) if dport else None,
                       "iface": iface if iface and _IFACE.match(iface) else None})
    return events, unparsed
