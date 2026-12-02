"""Coleta periódica de processos (via agent): lista ao vivo e histórico dos maiores consumidores.

Poller independente: se esta coleta falhar, métricas do host e Docker continuam.
O histórico guarda só o top-N por minuto, agregado por "usuário:nome": PIDs mudam a
cada reinício e os workers de um mesmo programa interessam juntos.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.database.models import ProcessSample
from app.database.session import sessionmaker
from app.schemas.docker import validate_or_none
from app.schemas.processes import ProcessesOut, ProcessOut
from app.services.agent_client import AgentError, get_agent
from app.services.metrics import HISTORY_RANGES, hub

log = logging.getLogger("koi.processes")

POLL_SECONDS = 5.0
PERSIST_SECONDS = 60
TOP_N = 10
HISTORY_TOP = 5

Metric = Literal["cpu", "mem"]
_COLUMNS = {"cpu": ProcessSample.cpu, "mem": ProcessSample.mem_rss}


@dataclass
class ProcessState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    ts: float | None = None
    truncated: bool = False
    warmup: bool = False  # primeira leitura do agent: CPU% ainda zerado
    processes: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        def count(status: str) -> int:
            return sum(1 for p in self.processes if p["status"] == status)

        return {"total": len(self.processes), "running": count("running"), "sleeping": count("sleeping"),
                "zombie": count("zombie"), "threads": sum(p["threads"] for p in self.processes)}

    def snapshot(self) -> dict:
        # passa pela allowlist: vale para o REST e para o WebSocket
        raw = {"available": self.available, "error": self.error, "ts": self.ts, "truncated": self.truncated,
               "summary": self.summary(), "processes": self.processes}
        return ProcessesOut.model_validate(raw).model_dump(mode="json")


process_state = ProcessState()


def aggregate(processes: list[dict]) -> dict[str, dict]:
    groups: dict[str, dict] = {}
    for p in processes:
        user = p.get("user") or "?"
        # nome de usuário nunca tem ":" (formato do /etc/passwd), então a chave é inequívoca
        key = f"{user}:{p['name']}"[:160]
        g = groups.setdefault(key, {"key": key, "name": p["name"], "user": user, "cpu": 0.0, "mem_rss": 0, "count": 0})
        g["cpu"] += p["cpu_percent"]
        g["mem_rss"] += p["mem_rss"]
        g["count"] += 1
    return groups


def top_groups(processes: list[dict], n: int = TOP_N) -> list[dict]:
    groups = list(aggregate(processes).values())
    by_cpu = sorted(groups, key=lambda g: g["cpu"], reverse=True)[:n]
    by_mem = sorted(groups, key=lambda g: g["mem_rss"], reverse=True)[:n]
    return list({g["key"]: g for g in by_cpu + by_mem}.values())


async def poll_once(state: ProcessState) -> None:
    try:
        raw = await get_agent().call("processes.list")
    except AgentError as exc:
        if state.available:
            log.warning("lista de processos indisponível: %s", exc)
        state.available, state.error = False, exc.message
        hub.publish({"type": "processes", "data": state.snapshot()})
        return
    items = raw.get("processes") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        state.available, state.error = False, "resposta inválida do agent"
        hub.publish({"type": "processes", "data": state.snapshot()})
        return
    valid = [p for p in (validate_or_none(ProcessOut, item) for item in items) if p is not None]
    if len(valid) != len(items):
        log.warning("%d processo(s) descartado(s): fora do esquema", len(items) - len(valid))
    state.processes, state.truncated, state.warmup = valid, bool(raw.get("truncated")), bool(raw.get("warmup"))
    state.available, state.error, state.ts = True, None, time.time()
    hub.publish({"type": "processes", "data": state.snapshot()})


async def persist(state: ProcessState) -> None:
    if state.warmup:
        return  # gravaria CPU 0 para todos a cada reinício do agent
    settings = get_settings()
    ts = int(state.ts or time.time())
    async with sessionmaker()() as db:
        for g in top_groups(state.processes):
            await db.merge(ProcessSample(ts=ts, key=g["key"], name=g["name"], user=g["user"][:64],
                                         cpu=g["cpu"], mem_rss=g["mem_rss"], count=g["count"]))
        cutoff = int(time.time()) - settings.retention_days * 86400
        await db.execute(delete(ProcessSample).where(ProcessSample.ts < cutoff))
        await db.commit()


async def poll_forever() -> None:
    last_persist = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(process_state)
            if process_state.available and not process_state.warmup and started - last_persist >= PERSIST_SECONDS:
                last_persist = started
                await persist(process_state)
        except Exception:
            log.exception("falha no ciclo de coleta de processos")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))


async def history(range_key: str, metric: Metric) -> dict:
    span, bucket = HISTORY_RANGES[range_key]
    since = int(time.time()) - span
    col = _COLUMNS[metric]
    async with sessionmaker()() as db:
        # soma no período (ausência conta como zero): um pico isolado não vence um consumo constante
        top = (await db.execute(
            select(ProcessSample.key, func.max(ProcessSample.name), func.max(ProcessSample.user))
            .where(ProcessSample.ts >= since)
            .group_by(ProcessSample.key)
            .order_by(func.sum(col).desc())
            .limit(HISTORY_TOP)
        )).all()
        keys = [row[0] for row in top]
        b = (ProcessSample.ts // bucket) * bucket
        rows = (await db.execute(
            select(b.label("t"), ProcessSample.key, func.avg(col))
            .where(ProcessSample.ts >= since, ProcessSample.key.in_(keys))
            .group_by("t", ProcessSample.key)
            .order_by("t")
        )).all() if keys else []
    t = sorted({row[0] for row in rows})
    index = {v: i for i, v in enumerate(t)}
    series = [{"key": k, "name": n, "user": u, "values": [None] * len(t)} for k, n, u in top]
    by_key = {s["key"]: s for s in series}
    for tt, key, value in rows:
        by_key[key]["values"][index[tt]] = value
    return {"range": range_key, "bucket": bucket, "metric": metric, "t": t, "series": series}
