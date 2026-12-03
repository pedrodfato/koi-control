"""Portas em escuta lidas de /proc/net (equivalente a `ss -ltnu`, sem privilégio).

Não informa o processo dono da porta: isso exige ler /proc/<pid>/fd de outros usuários
(root). TCP conta só sockets em LISTEN (estado 0A); UDP conta sockets ligados a uma porta
sem destino (estado 07, sem endereço remoto).
"""

import ipaddress
import struct
from collections.abc import Callable

FILES = (("tcp", 4, "/proc/net/tcp"), ("tcp", 6, "/proc/net/tcp6"), ("udp", 4, "/proc/net/udp"), ("udp", 6, "/proc/net/udp6"))
MAX_SOCKETS = 2000


def _addr(hex_addr: str, family: int) -> str | None:
    try:
        raw = bytes.fromhex(hex_addr)
        if family == 4 and len(raw) == 4:
            return str(ipaddress.IPv4Address(struct.pack("<I", struct.unpack(">I", raw)[0])))
        if family == 6 and len(raw) == 16:
            # quatro palavras de 32 bits na ordem do host (little-endian)
            words = struct.unpack(">4I", raw)
            return str(ipaddress.IPv6Address(struct.pack("<4I", *words)))
    except (ValueError, struct.error):
        return None
    return None


def parse(text: str, proto: str, family: int) -> list[dict]:
    out = []
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 4 or ":" not in cols[1] or ":" not in cols[2]:
            continue
        local_hex, port_hex = cols[1].rsplit(":", 1)
        remote_port = cols[2].rsplit(":", 1)[1]
        state = cols[3]
        if proto == "tcp" and state != "0A":
            continue
        if proto == "udp" and (state != "07" or remote_port != "0000"):
            continue
        address = _addr(local_hex, family)
        try:
            port = int(port_hex, 16)
        except ValueError:
            continue
        if address is None or not 0 < port < 65536:
            continue
        out.append({"proto": proto, "family": family, "address": address, "port": port})
    return out


def _read(path: str) -> str:
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            return f.read(4 << 20)
    except OSError:
        return ""


class ListeningCollector:
    def __init__(self, read: Callable[[str], str] = _read) -> None:
        self._read = read

    def list(self) -> dict:
        found: dict[tuple, dict] = {}
        for proto, family, path in FILES:
            for s in parse(self._read(path), proto, family):
                found[(s["proto"], s["family"], s["address"], s["port"])] = s
        rows = sorted(found.values(), key=lambda s: (s["port"], s["proto"], s["family"], s["address"]))
        return {"sockets": rows[:MAX_SOCKETS], "truncated": len(rows) > MAX_SOCKETS}
