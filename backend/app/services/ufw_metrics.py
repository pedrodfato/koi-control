"""Coleta incremental dos bloqueios do UFW (agent -> leitor do journal), agregados por minuto.

Uma VPS pública leva milhares de bloqueios por dia: guardar cada um seria desperdício.
Fica a contagem por (minuto, origem, protocolo, porta), 7 dias. Só entram eventos mais
novos que o último visto, então a folga de releitura não conta nada duas vezes. Depois
de um reinício, retoma do minuto seguinte ao mais recente no banco.
"""

import asyncio
import ipaddress
import logging
import time
from collections import Counter
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert

from app.database.models import UfwBlockMinute
from app.database.session import sessionmaker
from app.schemas.docker import validate_or_none
from app.services.agent_client import AgentError, get_agent

log = logging.getLogger("koi.ufw")

POLL_SECONDS = 60.0
FIRST_SINCE = 3600
OVERLAP = 120
MAX_SINCE = 604_800
LIMIT = 5000
RETENTION_DAYS = 7


class UfwBlockIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ts: float
    src: str
    proto: Literal["TCP", "UDP", "ICMP", "ICMPv6", "UDPLITE", "SCTP", "2"]
    dport: Annotated[int, Field(gt=0, lt=65536)] | None = None

    @field_validator("src")
    @classmethod
    def _ip(cls, value: str) -> str:
        return str(ipaddress.ip_address(value))


@dataclass
class UfwState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    last_poll: float | None = None
    last_ts: float | None = None
    unparsed: int = 0
    truncated: bool = False

    def status(self) -> dict:
        return {"available": self.available, "error": self.error, "last_poll": self.last_poll,
                "unparsed": self.unparsed, "truncated": self.truncated}


ufw_state = UfwState()


async def poll_once(state: UfwState) -> None:
    now = time.time()
    if state.last_ts is None:
        async with sessionmaker()() as db:
            last_minute = (await db.execute(select(func.max(UfwBlockMinute.minute)))).scalar()
        # o minuto mais recente pode estar parcial: retoma do seguinte (perde no máximo um minuto)
        state.last_ts = last_minute + 59.999999 if last_minute is not None else None
    since = FIRST_SINCE if state.last_ts is None else int(now - state.last_ts) + OVERLAP
    since = max(60, min(since, MAX_SINCE))
    try:
        raw = await get_agent().call("journal.ufw_blocks", {"since_seconds": since, "limit": LIMIT})
    except AgentError as exc:
        if state.available:
            log.warning("bloqueios do UFW indisponíveis: %s", exc)
        state.available, state.error = False, exc.message
        return
    items = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        state.available, state.error = False, "resposta inválida do leitor do journal"
        return
    valid = [e for e in (validate_or_none(UfwBlockIn, item) for item in items) if e is not None]
    if len(valid) != len(items):
        log.warning("%d bloqueio(s) descartado(s): fora do esquema", len(items) - len(valid))
    fresh = [e for e in valid if state.last_ts is None or e["ts"] > state.last_ts]
    counts = Counter((int(e["ts"] // 60) * 60, e["src"], e["proto"], e["dport"] if e["dport"] is not None else -1)
                     for e in fresh)
    if counts:
        stmt = insert(UfwBlockMinute).values([
            {"minute": m, "src": s, "proto": p, "dport": d, "count": n} for (m, s, p, d), n in counts.items()])
        stmt = stmt.on_conflict_do_update(index_elements=["minute", "src", "proto", "dport"],
                                          set_={"count": UfwBlockMinute.count + stmt.excluded.count})
        async with sessionmaker()() as db:
            await db.execute(stmt)
            await db.commit()
        state.last_ts = max(e["ts"] for e in fresh)
    state.unparsed, state.truncated = int(raw.get("unparsed") or 0), bool(raw.get("truncated"))
    state.available, state.error, state.last_poll = True, None, now


async def prune(now: float) -> None:
    async with sessionmaker()() as db:
        await db.execute(delete(UfwBlockMinute).where(UfwBlockMinute.minute < now - RETENTION_DAYS * 86400))
        await db.commit()


async def poll_forever() -> None:
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(ufw_state)
            if started - last_prune >= 3600:
                last_prune = started
                await prune(time.time())
        except Exception:
            log.exception("falha no ciclo de coleta do UFW")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))
