"""journal.ufw_blocks: parser das linhas [UFW BLOCK] do kernel e argv fixo."""

import json

import pytest
from koi_shared import OPS

from koi_journal_reader.journal import JOURNALCTL
from koi_journal_reader.registry import JournalRegistry
from koi_journal_reader.ufw import build_ufw_argv, parse_ufw

BLOCK = ("[UFW BLOCK] IN=eth0 OUT= MAC=fa:16:3e:aa:bb:cc:fa:16:3e:dd:ee:ff:08:00 SRC=45.12.0.9 DST=10.0.0.2 LEN=44 "
         "TOS=0x00 PREC=0x00 TTL=242 ID=54321 PROTO=TCP SPT=49536 DPT=8443 WINDOW=1025 RES=0x00 SYN URGP=0 ")


def line(msg, ts=1796300000_000000):
    return json.dumps({"__REALTIME_TIMESTAMP": str(ts), "MESSAGE": msg})


def parse(*msgs):
    return parse_ufw(("\n".join(line(m) for m in msgs) + "\n").encode())


def test_tcp_block():
    events, unparsed = parse(BLOCK)
    assert unparsed == 0
    assert events == [{"ts": 1796300000.0, "src": "45.12.0.9", "dst": "10.0.0.2", "proto": "TCP", "dport": 8443,
                       "iface": "eth0"}]


def test_udp_icmp_ipv6_and_limit_block():
    msgs = [BLOCK.replace("PROTO=TCP", "PROTO=UDP").replace("DPT=8443", "DPT=5060"),
            "[UFW BLOCK] IN=eth0 OUT= SRC=1.2.3.4 DST=10.0.0.2 LEN=28 PROTO=ICMP TYPE=8 CODE=0 ID=1 SEQ=1 ",
            "[UFW BLOCK] IN=eth0 OUT= SRC=2001:db8::9 DST=2001:db8::2 LEN=72 PROTO=TCP SPT=1 DPT=23 ",
            "[UFW LIMIT BLOCK] IN=eth0 OUT= SRC=5.6.7.8 DST=10.0.0.2 PROTO=TCP SPT=2 DPT=22 "]
    events, unparsed = parse(*msgs)
    assert unparsed == 0
    assert [(e["proto"], e["dport"], e["src"]) for e in events] == [
        ("UDP", 5060, "45.12.0.9"), ("ICMP", None, "1.2.3.4"), ("TCP", 23, "2001:db8::9"), ("TCP", 22, "5.6.7.8")]


def test_other_kernel_lines_are_skipped():
    assert parse("eth0: Link is Up", "[UFW AUDIT] IN=eth0 SRC=1.1.1.1 DST=2.2.2.2 PROTO=TCP DPT=1",
                 "[UFW ALLOW] IN=eth0 SRC=1.1.1.1 DST=2.2.2.2 PROTO=TCP DPT=22") == ([], 0)


@pytest.mark.parametrize("msg", [
    BLOCK.replace("SRC=45.12.0.9", "SRC=<script>"),
    BLOCK.replace("DPT=8443", "DPT=99999"),
    BLOCK.replace("PROTO=TCP", "PROTO=XYZ;rm"),
    "[UFW BLOCK] sem campos",
])
def test_malformed_blocks_are_unparsed(msg):
    assert parse(msg) == ([], 1)


def test_hostile_interface_name_is_neutralized():
    [e], _ = parse(BLOCK.replace("IN=eth0", "IN=\x1b[31mx"))
    assert e["iface"] is None


def test_argv_is_fixed():
    assert build_ufw_argv(1796300000, 2000) == [
        JOURNALCTL, "--no-pager", "--quiet", "-o", "json", "--output-fields=MESSAGE", "_TRANSPORT=kernel",
        "--lines=2000", "--since=@1796300000"]


def test_registry_op():
    out = ("\n".join([line(BLOCK), line("eth0: Link is Up"), line("[UFW BLOCK] lixo")]) + "\n").encode()
    calls = []
    reg = JournalRegistry(run=lambda argv: calls.append(argv) or out, clock=lambda: 1_800_000_000.0)
    handler, params = reg.resolve("journal.ufw_blocks", {"since_seconds": 600, "limit": 3})
    result = handler(params)
    assert calls == [build_ufw_argv(1_799_999_400, 3)]
    assert len(result["events"]) == 1 and result["unparsed"] == 1 and result["truncated"] is True
    assert "MAC" not in json.dumps(result)


def test_contract():
    spec = OPS["journal.ufw_blocks"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "admin", "journal")
