"""Coleta periódica do Docker (via agent -> reader): estado ao vivo e histórico.

Independente do poller de sistema: se o Docker ou o reader caírem, as métricas
do host continuam. Estatísticas pesam no daemon (~1-2 s por container), então o
intervalo é maior e o reader limita a concorrência.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.database.models import DockerSample
from app.database.session import sessionmaker
from app.schemas.docker import ContainerOut, ContainersOut, validate_or_none
from app.services.agent_client import AgentError, get_agent
from app.services.metrics import HISTORY_RANGES, hub

log = logging.getLogger("koi.docker")

POLL_SECONDS = 10.0
PERSIST_SECONDS = 30
INFO_SECONDS = 300


@dataclass
class DockerState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    ts: float | None = None
    info: dict | None = None
    containers: list[dict] = field(default_factory=list)
    _prev: dict[str, tuple[float, dict]] = field(default_factory=dict)  # id -> (instante, totais)

    def summary(self) -> dict:
        running = sum(1 for c in self.containers if c.get("running"))
        return {
            "available": self.available, "error": self.error, "ts": self.ts, "info": self.info,
            "total": len(self.containers), "running": running, "stopped": len(self.containers) - running,
            "unhealthy": sum(1 for c in self.containers if c.get("health") == "unhealthy"),
        }

    def snapshot(self) -> dict:
        # passa pela allowlist do esquema: vale para o REST e para o WebSocket
        # (o WS não tem response_model; sem isto, campos extras do reader vazariam)
        raw = {"available": self.available, "error": self.error, "ts": self.ts, "containers": self.containers}
        return ContainersOut.model_validate(raw).model_dump(mode="json")


docker_state = DockerState()


def _rate(cur: float, prev: float, dt: float) -> float:
    # contador zerado (container reiniciado) daria taxa negativa
    return max(cur - prev, 0.0) / dt if dt > 0 else 0.0


def merge(containers: list[dict], stats: list[dict], now: float, prev: dict[str, tuple[float, dict]]) -> list[dict]:
    by_id = {s.get("id"): s for s in stats if isinstance(s, dict) and s.get("id") and "error" not in s}
    merged = []
    for c in containers:
        labels = c.get("labels") or {}
        entry = {
            **c,
            "id": (c.get("id") or "")[:12] or None,
            "compose_project": labels.get("com.docker.compose.project"),
            "compose_service": labels.get("com.docker.compose.service"),
            "stats": None,
        }
        s = by_id.get(c.get("id"))
        if s and c.get("running"):
            last = prev.get(c["id"])
            dt = now - last[0] if last else 0.0
            p = last[1] if last else s
            entry["stats"] = {
                "cpu_percent": s.get("cpu_percent", 0.0), "mem_used": s.get("mem_used", 0.0),
                "mem_limit": s.get("mem_limit", 0.0), "mem_percent": s.get("mem_percent", 0.0),
                "net_rx_bps": _rate(s.get("net_rx_total", 0.0), p.get("net_rx_total", 0.0), dt),
                "net_tx_bps": _rate(s.get("net_tx_total", 0.0), p.get("net_tx_total", 0.0), dt),
                "blk_read_bps": _rate(s.get("blk_read_total", 0.0), p.get("blk_read_total", 0.0), dt),
                "blk_write_bps": _rate(s.get("blk_write_total", 0.0), p.get("blk_write_total", 0.0), dt),
                "pids": s.get("pids", 0),
            }
            prev[c["id"]] = (now, s)
        merged.append(entry)
    alive = {c.get("id") for c in containers}
    for cid in list(prev):
        if cid not in alive:
            del prev[cid]
    return merged


async def poll_once(state: DockerState) -> None:
    agent = get_agent()
    try:
        containers = await agent.call("docker.containers.list")
        stats = (await agent.call("docker.containers.stats")).get("containers", [])
        if state.info is None or time.time() - state.info["_at"] > INFO_SECONDS:
            state.info = {**await agent.call("docker.info"), "_at": time.time()}
    except AgentError as exc:
        if state.available:
            log.warning("Docker indisponível: %s", exc)
        state.available, state.error = False, exc.message
        hub.publish({"type": "docker", "data": state.snapshot()})
        return
    now = time.time()
    if not isinstance(containers, list) or not isinstance(stats, list):
        state.available, state.error = False, "resposta inválida do leitor do Docker"
        hub.publish({"type": "docker", "data": state.snapshot()})
        return
    valid = []
    for item in merge([c for c in containers if isinstance(c, dict)], stats, now, state._prev):
        checked = validate_or_none(ContainerOut, item)
        if checked is None:
            log.warning("container descartado: resposta fora do esquema")
        else:
            valid.append(checked)
    state.containers = valid
    state.available, state.error, state.ts = True, None, now
    hub.publish({"type": "docker", "data": state.snapshot()})


async def persist(state: DockerState) -> None:
    settings = get_settings()
    ts = int(state.ts or time.time())
    async with sessionmaker()() as db:
        for c in state.containers:
            s = c.get("stats")
            if not s:
                continue
            await db.merge(DockerSample(
                ts=ts, name=c["name"], container_id=c.get("id") or "",
                cpu=s["cpu_percent"], mem_used=s["mem_used"], mem_limit=s["mem_limit"],
                net_rx=s["net_rx_bps"], net_tx=s["net_tx_bps"], blk_read=s["blk_read_bps"], blk_write=s["blk_write_bps"],
            ))
        cutoff = int(time.time()) - settings.retention_days * 86400
        await db.execute(delete(DockerSample).where(DockerSample.ts < cutoff))
        await db.commit()


async def poll_forever() -> None:
    last_persist = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(docker_state)
            if docker_state.available and started - last_persist >= PERSIST_SECONDS:
                last_persist = started
                await persist(docker_state)
        except Exception:
            log.exception("falha no ciclo de coleta do Docker")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))


async def history(name: str, range_key: str) -> dict:
    span, bucket = HISTORY_RANGES[range_key]
    since = int(time.time()) - span
    b = (DockerSample.ts // bucket) * bucket
    cols = [func.avg(getattr(DockerSample, c)) for c in ("cpu", "mem_used")] + [func.max(DockerSample.mem_limit)] + [
        func.avg(getattr(DockerSample, c)) for c in ("net_rx", "net_tx", "blk_read", "blk_write")]
    stmt = (select(b.label("t"), *cols).where(DockerSample.name == name, DockerSample.ts >= since)
            .group_by("t").order_by("t"))
    async with sessionmaker()() as db:
        rows = (await db.execute(stmt)).all()
    keys = ["t", "cpu", "mem_used", "mem_limit", "net_rx", "net_tx", "blk_read", "blk_write"]
    data = list(zip(*rows)) if rows else [()] * len(keys)
    return {"name": name, "range": range_key, "bucket": bucket, **{k: list(v) for k, v in zip(keys, data)}}


def public_info(info: dict | None) -> dict | None:
    return {k: v for k, v in info.items() if k != "_at"} if info else None
