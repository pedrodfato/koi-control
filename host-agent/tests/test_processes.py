"""Coletor de processos: CPU% por diferença, limpeza de texto hostil e allowlist de campos."""

import asyncio
import json
import os
from collections import namedtuple

import pytest
from koi_shared import MAX_RESPONSE_BYTES, OPS

from koi_agent.collectors.processes import ATTRS, FIELDS, MAX_PROCESSES, ProcessCollector, clean_text
from koi_agent.operations.registry import OpError, Registry
from tests.test_server import _with_server

MB = 1024 * 1024
Mem = namedtuple("Mem", "rss")
Cpu = namedtuple("Cpu", "user system")


def info(pid=100, name="python", user_cpu=1.0, sys_cpu=0.0, rss=100 * MB, create=1000.0, status="running",
         user="pedro", exe="/usr/bin/python3.14", **extra):
    return {"pid": pid, "ppid": 1, "name": name, "exe": exe, "username": user, "status": status,
            "num_threads": 3, "create_time": create,
            "memory_info": Mem(rss) if rss is not None else None,
            "cpu_times": Cpu(user_cpu, sys_cpu) if user_cpu is not None else None, **extra}


class Feed:
    def __init__(self):
        self.rows: list[dict] = []
        self.t = 0.0

    def collector(self) -> ProcessCollector:
        return ProcessCollector(infos=lambda: list(self.rows), clock=lambda: self.t, mem_total=lambda: 1000 * MB)


def by_pid(result, pid):
    return next(p for p in result["processes"] if p["pid"] == pid)


def test_first_reading_is_zero_then_delta():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(user_cpu=1.0)]
    assert by_pid(col.list(), 100)["cpu_percent"] == 0.0
    feed.rows, feed.t = [info(user_cpu=1.5)], 5.0
    assert by_pid(col.list(), 100)["cpu_percent"] == 10.0


def test_first_reading_is_marked_as_warmup():
    feed = Feed()
    col = feed.collector()
    assert col.list()["warmup"] is True
    feed.t = 5.0
    assert col.list()["warmup"] is False


def test_cpu_counts_user_plus_system_and_one_core_is_100():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(user_cpu=1.0, sys_cpu=1.0)]
    col.list()
    feed.rows, feed.t = [info(user_cpu=2.0, sys_cpu=2.0)], 2.0
    assert by_pid(col.list(), 100)["cpu_percent"] == 100.0


def test_reused_pid_with_new_create_time_starts_from_zero():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(pid=100, create=1000.0, user_cpu=50.0)]
    col.list()
    feed.rows, feed.t = [info(pid=100, create=2000.0, user_cpu=51.0)], 5.0
    assert by_pid(col.list(), 100)["cpu_percent"] == 0.0


def test_vanished_processes_are_forgotten():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(pid=100), info(pid=200)]
    col.list()
    feed.rows, feed.t = [info(pid=200)], 5.0
    col.list()
    assert set(col._last_cpu) == {(200, 1000.0)}


def test_zombie_and_denied_fields_become_defaults():
    feed = Feed()
    feed.rows = [info(status="zombie", rss=None, user_cpu=None, exe=None)]
    row = by_pid(feed.collector().list(), 100)
    assert row["status"] == "zombie" and row["mem_rss"] == 0 and row["cpu_time"] == 0.0 and row["exe_name"] is None


def test_hostile_name_is_cleaned():
    feed = Feed()
    feed.rows = [info(name="\x1b[31mevil\x1b[0m\x07" + "a" * 100, user="x\x9by")]
    row = by_pid(feed.collector().list(), 100)
    assert row["name"] == "evil" + "a" * 60 and len(row["name"]) == 64
    assert row["user"] == "xy"


def test_clean_text_rejects_non_strings_and_empty():
    assert clean_text(None) is None and clean_text(42) is None and clean_text("\x1b[0m") is None


def test_exe_is_only_the_basename():
    feed = Feed()
    feed.rows = [info(exe="/opt/segredo/dir/bin/agente")]
    assert by_pid(feed.collector().list(), 100)["exe_name"] == "agente"


def test_cap_sorted_by_cpu_then_rss_and_truncated():
    feed = Feed()
    feed.rows = [info(pid=i + 2, rss=i) for i in range(MAX_PROCESSES + 1)]
    result = feed.collector().list()
    assert result["truncated"] is True and len(result["processes"]) == MAX_PROCESSES
    assert result["processes"][0]["pid"] == MAX_PROCESSES + 2  # maior RSS primeiro (CPU empatada em 0)


def test_only_allowlisted_fields_even_if_psutil_returns_more():
    feed = Feed()
    feed.rows = [info(cmdline=["--token", "s3cr3t"], environ={"KEY": "s3cr3t"}, cwd="/root")]
    result = feed.collector().list()
    assert set(result) == {"ts", "truncated", "warmup", "processes"}
    assert set(result["processes"][0]) == set(FIELDS)
    assert "s3cr3t" not in repr(result)


def test_attrs_never_ask_psutil_for_secrets():
    assert not {"cmdline", "environ", "cwd", "open_files", "connections", "net_connections"} & set(ATTRS)


def test_real_proc_contains_this_process():
    col = ProcessCollector()
    col.list()
    result = col.list()
    me = by_pid(result, os.getpid())
    assert set(me) == set(FIELDS) and me["user"] and me["mem_rss"] > 0 and me["threads"] >= 1


def test_contract_entry_is_read_only_viewer_agent():
    spec = OPS["processes.list"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "viewer", "agent")


def test_registry_rejects_params():
    reg = Registry("/nonexistent/reader.sock")
    handler, params = reg.resolve("processes.list", {})
    assert "processes" in handler(params)
    with pytest.raises(OpError) as exc:
        reg.resolve("processes.list", {"pid": 1})
    assert exc.value.code == "invalid_params"


def test_processes_list_over_socket(tmp_path):
    path = str(tmp_path / "agent.sock")

    async def ask():
        # mesmo limite do cliente da API: a lista real passa dos 64 KiB padrão do asyncio
        reader, writer = await asyncio.open_unix_connection(path, limit=MAX_RESPONSE_BYTES)
        writer.write(b'{"id":"p1","op":"processes.list","params":{}}\n')
        await writer.drain()
        line = await reader.readline()
        writer.close()
        return json.loads(line)

    resp = _with_server(path, frozenset({os.getuid()}), ask)
    assert resp["ok"] and any(p["pid"] == os.getpid() for p in resp["result"]["processes"])
