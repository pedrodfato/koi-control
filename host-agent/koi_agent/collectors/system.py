"""Coleta de métricas do host com psutil. Somente leitura."""

import os
import platform
import socket
import threading
import time
from pathlib import Path

import psutil

# interfaces virtuais que inflariam o total de tráfego (o Docker cria uma por container)
_VIRTUAL_NIC_PREFIXES = ("lo", "veth", "docker", "br-", "virbr", "tailscale", "wg")
_IGNORED_FSTYPES = {"squashfs", "overlay", "tmpfs", "devtmpfs", "nsfs", "efivarfs"}


def _os_pretty_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "desconhecido"


def _is_physical_nic(name: str) -> bool:
    return not name.startswith(_VIRTUAL_NIC_PREFIXES)


class SystemCollector:
    """Mantém as amostras anteriores para calcular taxas (bytes/s)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        psutil.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)
        self._last_t = time.monotonic()
        self._last_net = psutil.net_io_counters(pernic=True)
        self._last_disk = psutil.disk_io_counters()

    def info(self) -> dict:
        return {
            "hostname": socket.gethostname(),
            "os": _os_pretty_name(),
            "kernel": platform.release(),
            "arch": platform.machine(),
            "cpu_model": _cpu_model(),
            "cpu_logical": psutil.cpu_count(logical=True),
            "cpu_physical": psutil.cpu_count(logical=False),
            "boot_time": psutil.boot_time(),
        }

    def snapshot(self) -> dict:
        with self._lock:
            now = time.monotonic()
            dt = max(now - self._last_t, 1e-3)

            nets = psutil.net_io_counters(pernic=True)
            interfaces = []
            rx_total = tx_total = 0.0
            for name, cur in sorted(nets.items()):
                prev = self._last_net.get(name)
                rx = max(cur.bytes_recv - prev.bytes_recv, 0) / dt if prev else 0.0
                tx = max(cur.bytes_sent - prev.bytes_sent, 0) / dt if prev else 0.0
                physical = _is_physical_nic(name)
                if physical:
                    rx_total += rx
                    tx_total += tx
                    interfaces.append({
                        "name": name,
                        "rx_bps": rx,
                        "tx_bps": tx,
                        "rx_total": cur.bytes_recv,
                        "tx_total": cur.bytes_sent,
                    })

            disk_io = psutil.disk_io_counters()
            read_bps = write_bps = 0.0
            if disk_io and self._last_disk:
                read_bps = max(disk_io.read_bytes - self._last_disk.read_bytes, 0) / dt
                write_bps = max(disk_io.write_bytes - self._last_disk.write_bytes, 0) / dt

            self._last_t, self._last_net, self._last_disk = now, nets, disk_io

            cpu_total = psutil.cpu_percent(interval=None)
            cpu_per_core = psutil.cpu_percent(interval=None, percpu=True)

        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
        load1, load5, load15 = os.getloadavg()

        return {
            "ts": time.time(),
            "cpu": {
                "percent": cpu_total,
                "per_core": cpu_per_core,
                "load": [load1, load5, load15],
            },
            "memory": {
                "total": mem.total,
                "available": mem.available,
                "used": mem.total - mem.available,
                "percent": mem.percent,
                "cached": getattr(mem, "cached", 0),
                "buffers": getattr(mem, "buffers", 0),
                "swap_total": swap.total,
                "swap_used": swap.used,
            },
            "disks": self._partitions(),
            "disk_io": {"read_bps": read_bps, "write_bps": write_bps},
            "network": {"rx_bps": rx_total, "tx_bps": tx_total, "interfaces": interfaces},
            "uptime": time.time() - psutil.boot_time(),
            "temperature": self._temperature(),
            "processes": len(psutil.pids()),
        }

    @staticmethod
    def _partitions() -> list[dict]:
        seen: set[str] = set()
        result = []
        for part in psutil.disk_partitions(all=False):
            if part.fstype in _IGNORED_FSTYPES or part.device in seen:
                continue
            seen.add(part.device)
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except (PermissionError, OSError):
                continue
            result.append({
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total": usage.total,
                "used": usage.used,
                "free": usage.free,
                "percent": usage.percent,
            })
        return result

    @staticmethod
    def _temperature() -> dict | None:
        # em VPS quase sempre volta vazio: o hypervisor não expõe sensores
        reader = getattr(psutil, "sensors_temperatures", None)
        if reader is None:
            return None
        try:
            sensors = reader()
        except (OSError, RuntimeError):
            return None
        readings = [
            {"sensor": name, "label": entry.label or name, "current": entry.current}
            for name, entries in sensors.items()
            for entry in entries
            if entry.current is not None
        ]
        if not readings:
            return None
        return {"max": max(r["current"] for r in readings), "readings": readings}
