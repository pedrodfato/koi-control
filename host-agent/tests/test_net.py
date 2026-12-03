"""net.listening: parsing de /proc/net para portas em escuta."""

import pytest
from koi_shared import OPS

from koi_agent.collectors.net import ListeningCollector, parse
from koi_agent.operations.registry import OpError, Registry

HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
TCP = HEADER + (
    "   0: 0100007F:2CAA 00000000:0000 0A 00000000:00000000 00:00000000 00000000   964        0 19502 2\n"   # 127.0.0.1:11434
    "   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 19509 2\n"   # 0.0.0.0:22
    "   2: 0100007F:20FB 0100007F:C350 01 00000000:00000000 00:00000000 00000000     0        0 19510 2\n"   # ESTABLISHED: fora
    "   3: lixo\n")
TCP6 = HEADER + (
    "   0: 00000000000000000000000000000000:0016 00000000000000000000000000000000:0000 0A 0 0 0 0 0 0 1\n"  # [::]:22
    "   1: 00000000000000000000000001000000:1F90 00000000000000000000000000000000:0000 0A 0 0 0 0 0 0 1\n")  # [::1]:8080
UDP = HEADER + (
    " 9: 3500007F:0035 00000000:0000 07 0 0 0 0 0 0 1\n"    # 127.0.0.53:53
    " 10: 0100007F:1234 0100007F:0035 01 0 0 0 0 0 0 1\n")  # conectado: fora


def test_tcp_listen_only():
    assert parse(TCP, "tcp", 4) == [{"proto": "tcp", "family": 4, "address": "127.0.0.1", "port": 11434},
                                     {"proto": "tcp", "family": 4, "address": "0.0.0.0", "port": 22}]


def test_ipv6():
    assert [(s["address"], s["port"]) for s in parse(TCP6, "tcp", 6)] == [("::", 22), ("::1", 8080)]


def test_udp_bound_only():
    assert [(s["address"], s["port"]) for s in parse(UDP, "udp", 4)] == [("127.0.0.53", 53)]


def test_collector_merges_sorts_and_dedups():
    files = {"/proc/net/tcp": TCP + TCP.splitlines(True)[2], "/proc/net/tcp6": TCP6, "/proc/net/udp": UDP, "/proc/net/udp6": ""}
    out = ListeningCollector(read=lambda p: files.get(p, ""))
    rows = out.list()["sockets"]
    assert [(r["proto"], r["address"], r["port"]) for r in rows] == [
        ("tcp", "0.0.0.0", 22), ("tcp", "::", 22), ("udp", "127.0.0.53", 53), ("tcp", "::1", 8080),
        ("tcp", "127.0.0.1", 11434)]


def test_real_proc():
    rows = ListeningCollector().list()["sockets"]
    assert all(set(r) == {"proto", "family", "address", "port"} for r in rows)


def test_contract_and_params():
    assert (OPS["net.listening"].mutating, OPS["net.listening"].service) == (False, "agent")
    with pytest.raises(OpError):
        Registry("/x", "/y", "/z").resolve("net.listening", {"pid": 1})
