"""Coleta periódica de métricas: distribui ao vivo via WebSocket e guarda histórico."""

import asyncio
import contextlib
import logging
import time
from typing import Any

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.database.models import MetricSample
from app.database.session import sessionmaker
from app.services.agent_client import AgentError, get_agent

log = logging.getLogger("koi.metrics")

# janela -> (segundos, largura do balde em segundos). Mantém ~360 pontos por gráfico.
HISTORY_RANGES: dict[str, tuple[int, int]] = {
    "1h": (3600, 10),
    "6h": (6 * 3600, 60),
    "24h": (24 * 3600, 240),
    "7d": (7 * 24 * 3600, 1800),
}


class MetricsHub:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict]] = set()
        self.latest: dict | None = None
        self.agent_ok: bool = False
        self.agent_error: str | None = None

    def subscribe(self) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=8)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict]) -> None:
        self._subscribers.discard(queue)

    def publish(self, message: dict) -> None:
        for queue in self._subscribers:
            if queue.full():  # cliente lento: descarta o mais antigo, nunca bloqueia
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(message)


hub = MetricsHub()


def _sample_from_snapshot(snap: dict[str, Any]) -> MetricSample:
    root = next((d for d in snap["disks"] if d["mountpoint"] == "/"), None)
    mem = snap["memory"]
    return MetricSample(
        ts=int(snap["ts"]),
        cpu=snap["cpu"]["percent"],
        mem_used=mem["used"],
        mem_total=mem["total"],
        swap_used=mem["swap_used"],
        disk_root_pct=root["percent"] if root else None,
        net_rx=snap["network"]["rx_bps"],
        net_tx=snap["network"]["tx_bps"],
        load1=snap["cpu"]["load"][0],
    )


async def poll_forever() -> None:
    settings = get_settings()
    agent = get_agent()
    last_persist = 0.0
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            snap = await agent.call("system.snapshot")
            hub.latest, hub.agent_ok, hub.agent_error = snap, True, None
            hub.publish({"type": "snapshot", "data": snap})

            if started - last_persist >= settings.persist_every_seconds:
                last_persist = started
                async with sessionmaker()() as db:
                    await db.merge(_sample_from_snapshot(snap))
                    if started - last_prune >= 3600:
                        last_prune = started
                        cutoff = int(time.time()) - settings.retention_days * 86400
                        await db.execute(delete(MetricSample).where(MetricSample.ts < cutoff))
                    await db.commit()
        except AgentError as exc:
            if hub.agent_ok or hub.agent_error is None:
                log.warning("agent indisponível: %s", exc)
            hub.agent_ok, hub.agent_error = False, exc.message
            hub.publish({"type": "agent_status", "ok": False, "error": exc.message})
        except Exception:
            log.exception("falha no ciclo de coleta")
        elapsed = time.monotonic() - started
        await asyncio.sleep(max(settings.poll_interval_seconds - elapsed, 0.1))


async def history(range_key: str) -> dict:
    span, bucket = HISTORY_RANGES[range_key]
    since = int(time.time()) - span
    b = (MetricSample.ts // bucket) * bucket
    stmt = (
        select(
            b.label("t"),
            func.avg(MetricSample.cpu),
            func.avg(MetricSample.mem_used),
            func.max(MetricSample.mem_total),
            func.avg(MetricSample.net_rx),
            func.avg(MetricSample.net_tx),
            func.avg(MetricSample.load1),
            func.avg(MetricSample.disk_root_pct),
        )
        .where(MetricSample.ts >= since)
        .group_by("t")
        .order_by("t")
    )
    async with sessionmaker()() as db:
        rows = (await db.execute(stmt)).all()
    # formato colunar: é o que o uPlot consome direto
    cols = list(zip(*rows)) if rows else [()] * 8
    return {
        "range": range_key,
        "bucket": bucket,
        "t": list(cols[0]),
        "cpu": list(cols[1]),
        "mem_used": list(cols[2]),
        "mem_total": list(cols[3]),
        "net_rx": list(cols[4]),
        "net_tx": list(cols[5]),
        "load1": list(cols[6]),
        "disk_root_pct": list(cols[7]),
    }
