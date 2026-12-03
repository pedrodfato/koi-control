"""Coleta periódica dos serviços systemd (via agent) e histórico de transições.

O systemd não guarda histórico de falhas: a API compara cada leitura com a anterior e
grava as transições em ``service_events``. A primeira leitura após subir só serve de base.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.database.models import ServiceEvent
from app.database.session import sessionmaker
from app.schemas.docker import validate_or_none
from app.schemas.services import ServiceOut, ServicesOut
from app.services.agent_client import AgentError, get_agent
from app.services.metrics import hub

log = logging.getLogger("koi.services")

POLL_SECONDS = 15.0
PRUNE_SECONDS = 3600
RETENTION_DAYS = 30


@dataclass
class ServiceState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    ts: float | None = None
    truncated: bool = False
    services: list[dict] = field(default_factory=list)
    _prev: dict[str, dict] | None = None  # base para as transições; mantida se o agent cair

    def summary(self) -> dict:
        loaded = [s for s in self.services if s["load"] != "not-loaded"]

        def count(active: str) -> int:
            return sum(1 for s in loaded if s["active"] == active)

        return {"total": len(loaded), "active": count("active"), "failed": count("failed"),
                "inactive": count("inactive"), "not_loaded": len(self.services) - len(loaded)}

    def snapshot(self) -> dict:
        raw = {"available": self.available, "error": self.error, "ts": self.ts, "truncated": self.truncated,
               "summary": self.summary(), "highlights": get_settings().services_highlight, "services": self.services}
        return ServicesOut.model_validate(raw).model_dump(mode="json")


service_state = ServiceState()


def _failure_detail(s: dict) -> str:
    parts = [s.get("result") or "falha"]
    if s.get("exit_code"):
        parts.append(f"{s['exit_code']}, status {s.get('exit_status')}")
    return " · ".join(parts)


def transitions(prev: dict[str, dict] | None, cur: dict[str, dict], highlights: set[str]) -> list[dict]:
    if prev is None:
        return []
    out = []

    def add(unit: str, kind: str, detail: str | None) -> None:
        out.append({"unit": unit, "kind": kind, "detail": detail})

    for unit, c in cur.items():
        p = prev.get(unit)
        if p is None:
            continue
        pa, ca = p["active"], c["active"]
        if ca == "failed" and pa != "failed":
            add(unit, "failed", _failure_detail(c))
        elif pa == "failed" and ca != "failed":
            add(unit, "recovered", f"agora {ca}")
        pr, cr = p.get("restarts"), c.get("restarts")
        if pr is not None and cr is not None and cr > pr:
            add(unit, "restarted", f"reinícios automáticos: {pr} → {cr}")
        elif pa == ca == "active" and p.get("active_since") and c.get("active_since") \
                and c["active_since"] != p["active_since"]:
            add(unit, "restarted", "reiniciado entre duas leituras")
        if unit in highlights:
            if pa == "active" and ca == "inactive":
                add(unit, "stopped", None)
            elif pa == "inactive" and ca == "active":
                add(unit, "started", None)
    return out


async def poll_once(state: ServiceState) -> None:
    try:
        raw = await get_agent().call("services.list")
    except AgentError as exc:
        if state.available:
            log.warning("serviços indisponíveis: %s", exc)
        state.available, state.error = False, exc.message
        hub.publish({"type": "services", "data": state.snapshot()})
        return
    items = raw.get("services") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        state.available, state.error = False, "resposta inválida do agent"
        hub.publish({"type": "services", "data": state.snapshot()})
        return
    valid = [s for s in (validate_or_none(ServiceOut, item) for item in items) if s is not None]
    if len(valid) != len(items):
        log.warning("%d serviço(s) descartado(s): fora do esquema", len(items) - len(valid))
    cur = {s["unit"]: s for s in valid}
    found = transitions(state._prev, cur, set(get_settings().services_highlight))
    state._prev = cur
    if found:
        now = int(time.time())
        async with sessionmaker()() as db:
            db.add_all(ServiceEvent(ts=now, **e) for e in found)
            await db.commit()
        for e in found:
            log.info("serviço %s: %s", e["unit"], e["kind"])
    state.services, state.truncated = valid, bool(raw.get("truncated"))
    state.available, state.error, state.ts = True, None, time.time()
    hub.publish({"type": "services", "data": state.snapshot()})


async def prune_events() -> None:
    cutoff = int(time.time()) - RETENTION_DAYS * 86400
    async with sessionmaker()() as db:
        await db.execute(delete(ServiceEvent).where(ServiceEvent.ts < cutoff))
        await db.commit()


async def events(unit: str | None, limit: int) -> list[dict]:
    stmt = select(ServiceEvent).order_by(ServiceEvent.id.desc()).limit(limit)
    if unit:
        stmt = stmt.where(ServiceEvent.unit == unit)
    async with sessionmaker()() as db:
        rows = (await db.execute(stmt)).scalars().all()
    return [{"id": r.id, "ts": r.ts, "unit": r.unit, "kind": r.kind, "detail": r.detail} for r in rows]


async def poll_forever() -> None:
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(service_state)
            if started - last_prune >= PRUNE_SECONDS:
                last_prune = started
                await prune_events()
        except Exception:
            log.exception("falha no ciclo de coleta de serviços")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))
