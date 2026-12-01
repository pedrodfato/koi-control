"""Converte o JSON de /containers/{id}/stats?stream=false em números simples."""

from typing import Any

from koi_docker_reader.sanitize import _d, _i


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def compute(raw: Any) -> dict:
    s = _d(raw)
    cpu, pre = _d(s.get("cpu_stats")), _d(s.get("precpu_stats"))
    cpu_delta = _num(_d(cpu.get("cpu_usage")).get("total_usage")) - _num(_d(pre.get("cpu_usage")).get("total_usage"))
    sys_delta = _num(cpu.get("system_cpu_usage")) - _num(pre.get("system_cpu_usage"))
    online = _i(cpu.get("online_cpus")) or len(_d(cpu.get("cpu_usage")).get("percpu_usage") or []) or 1
    cpu_pct = (cpu_delta / sys_delta) * online * 100.0 if sys_delta > 0 and cpu_delta >= 0 else 0.0

    mem = _d(s.get("memory_stats"))
    mstats = _d(mem.get("stats"))
    # mesma conta do `docker stats`: uso menos o cache inativo (cgroup v2 ou v1)
    cache = _num(mstats.get("inactive_file")) or _num(mstats.get("total_inactive_file"))
    usage = _num(mem.get("usage"))
    mem_used = max(usage - cache, 0.0) if usage >= cache else usage
    mem_limit = _num(mem.get("limit"))

    rx = tx = 0.0
    for iface in _d(s.get("networks")).values():
        iface = _d(iface)
        rx += _num(iface.get("rx_bytes"))
        tx += _num(iface.get("tx_bytes"))

    blk_read = blk_write = 0.0
    entries = _d(s.get("blkio_stats")).get("io_service_bytes_recursive")
    for e in entries if isinstance(entries, list) else []:
        e = _d(e)
        op = str(e.get("op", "")).lower()
        if op == "read":
            blk_read += _num(e.get("value"))
        elif op == "write":
            blk_write += _num(e.get("value"))

    return {
        "cpu_percent": round(min(cpu_pct, online * 100.0), 2),
        "online_cpus": online,
        "mem_used": mem_used,
        "mem_limit": mem_limit,
        "mem_percent": round(mem_used / mem_limit * 100.0, 2) if mem_limit else 0.0,
        "net_rx_total": rx,
        "net_tx_total": tx,
        "blk_read_total": blk_read,
        "blk_write_total": blk_write,
        "pids": _i(_d(s.get("pids_stats")).get("current")) or 0,
    }
