"""Lista de processos lida de /proc com psutil. Somente leitura.

Nunca lê cmdline, environ, cwd, arquivos abertos ou conexões: argumentos e
variáveis de ambiente costumam carregar segredos. ``name`` (o comm do kernel) é
escolhido por quem criou o processo, então é tratado como dado hostil.
"""

import os
import re
import threading
import time
from collections.abc import Callable, Iterable

import psutil

MAX_PROCESSES = 2000
MAX_TEXT = 64
# process_iter só preenche estes atributos; nenhum deles toca cmdline/environ/cwd
ATTRS = ["pid", "ppid", "name", "exe", "username", "status", "num_threads", "create_time", "memory_info", "cpu_times"]
FIELDS = ("pid", "ppid", "name", "exe_name", "user", "status", "cpu_percent", "mem_rss", "mem_percent",
          "threads", "create_time", "cpu_time")

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean_text(value: object, max_len: int = MAX_TEXT) -> str | None:
    """Remove sequências ANSI e caracteres de controle; corta em ``max_len``. Vazio vira None."""
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub("", _ANSI.sub("", value))[:max_len]
    return text or None


def _psutil_infos() -> Iterable[dict]:
    # ad_value=None: campo negado (processo de outro usuário) ou de zumbi vira None;
    # processo que some durante a leitura é pulado pelo próprio process_iter
    for proc in psutil.process_iter(ATTRS, ad_value=None):
        yield proc.info


class ProcessCollector:
    """Guarda o tempo de CPU da leitura anterior para calcular CPU% por diferença."""

    def __init__(
        self,
        infos: Callable[[], Iterable[dict]] = _psutil_infos,
        clock: Callable[[], float] = time.monotonic,
        mem_total: Callable[[], int] = lambda: psutil.virtual_memory().total,
    ) -> None:
        self._infos = infos
        self._clock = clock
        self._mem_total = mem_total
        self._lock = threading.Lock()
        self._last_t: float | None = None
        # (pid, create_time): um PID reaproveitado nunca herda o tempo do processo antigo
        self._last_cpu: dict[tuple[int, float], float] = {}

    def list(self) -> dict:
        with self._lock:
            now = self._clock()
            dt = now - self._last_t if self._last_t is not None else 0.0
            mem_total = self._mem_total() or 1
            seen: dict[tuple[int, float], float] = {}
            rows = []
            for info in self._infos():
                row = self._row(info, mem_total)
                if row is None:
                    continue
                key = (row["pid"], row["create_time"])
                prev = self._last_cpu.get(key)
                if prev is not None and dt > 0:
                    row["cpu_percent"] = round(max(row["cpu_time"] - prev, 0.0) / dt * 100, 2)
                seen[key] = row["cpu_time"]
                rows.append(row)
            self._last_t, self._last_cpu = now, seen
        rows.sort(key=lambda r: (r["cpu_percent"], r["mem_rss"]), reverse=True)
        # warmup: primeira leitura, CPU% ainda sem base de comparação (tudo 0)
        return {"ts": time.time(), "truncated": len(rows) > MAX_PROCESSES, "warmup": dt <= 0,
                "processes": rows[:MAX_PROCESSES]}

    @staticmethod
    def _row(info: dict, mem_total: int) -> dict | None:
        pid = info.get("pid")
        if not isinstance(pid, int):
            return None
        ppid = info.get("ppid")
        mem = info.get("memory_info")
        cpu = info.get("cpu_times")
        exe = info.get("exe")
        rss = int(getattr(mem, "rss", 0) or 0)
        return {
            "pid": pid,
            "ppid": ppid if isinstance(ppid, int) else None,
            "name": clean_text(info.get("name")) or "?",
            "exe_name": clean_text(os.path.basename(exe)) if isinstance(exe, str) and exe else None,
            "user": clean_text(info.get("username")),
            "status": clean_text(info.get("status")) or "unknown",
            "cpu_percent": 0.0,
            "mem_rss": rss,
            "mem_percent": round(rss / mem_total * 100, 2),
            "threads": int(info.get("num_threads") or 0),
            "create_time": float(info.get("create_time") or 0.0),
            "cpu_time": float(getattr(cpu, "user", 0.0) or 0.0) + float(getattr(cpu, "system", 0.0) or 0.0),
        }
