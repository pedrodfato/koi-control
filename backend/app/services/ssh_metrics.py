"""Coleta incremental dos eventos de SSH (agent -> leitor do journal) para ``ssh_events``.

A cada 60 s pede só o trecho desde o último evento visto (com folga de 120 s; a
restrição única descarta o que repetir). Depois de um reinício, retoma do evento
mais recente no banco. Retenção de 30 dias.
"""

import asyncio
import ipaddress
import logging
import time
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert

from app.database.models import SshEvent
from app.database.session import sessionmaker
from app.schemas.docker import validate_or_none
from app.services.agent_client import AgentError, get_agent

log = logging.getLogger("koi.ssh")

POLL_SECONDS = 60.0
FIRST_SINCE = 86_400
OVERLAP = 120
MAX_SINCE = 604_800
LIMIT = 5000
RETENTION_DAYS = 30
FAILURE_KINDS = ("failed", "invalid_user", "max_auth")


class SshEventIn(BaseModel):
    """Allowlist do que o leitor pode mandar; o resto (ou um campo a mais) é descartado."""

    model_config = ConfigDict(extra="ignore")

    ts: float
    kind: Literal["accepted", "failed", "invalid_user", "max_auth", "preauth_close"]
    user: Annotated[str, Field(max_length=32)] | None = None
    user_valid: bool | None = None
    ip: str
    port: Annotated[int, Field(gt=0, lt=65536)]
    method: Annotated[str, Field(max_length=32)] | None = None

    @field_validator("ip")
    @classmethod
    def _ip(cls, value: str) -> str:
        return str(ipaddress.ip_address(value))


@dataclass
class SshState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    last_poll: float | None = None
    last_ts: float | None = None
    unparsed: int = 0
    truncated: bool = False

    def status(self) -> dict:
        return {"available": self.available, "error": self.error, "last_poll": self.last_poll,
                "unparsed": self.unparsed, "truncated": self.truncated}


ssh_state = SshState()


async def poll_once(state: SshState) -> None:
    now = time.time()
    if state.last_ts is None:
        async with sessionmaker()() as db:
            state.last_ts = (await db.execute(select(func.max(SshEvent.ts)))).scalar()
    since = FIRST_SINCE if state.last_ts is None else int(now - state.last_ts) + OVERLAP
    since = max(60, min(since, MAX_SINCE))
    try:
        raw = await get_agent().call("journal.ssh_events", {"since_seconds": since, "limit": LIMIT})
    except AgentError as exc:
        if state.available:
            log.warning("eventos de SSH indisponíveis: %s", exc)
        state.available, state.error = False, exc.message
        return
    items = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        state.available, state.error = False, "resposta inválida do leitor do journal"
        return
    rows = [e for e in (validate_or_none(SshEventIn, item) for item in items) if e is not None]
    if len(rows) != len(items):
        log.warning("%d evento(s) de SSH descartado(s): fora do esquema", len(items) - len(rows))
    if rows:
        async with sessionmaker()() as db:
            await db.execute(insert(SshEvent).values(rows).on_conflict_do_nothing())
            await db.commit()
        state.last_ts = max([r["ts"] for r in rows] + ([state.last_ts] if state.last_ts else []))
    state.unparsed, state.truncated = int(raw.get("unparsed") or 0), bool(raw.get("truncated"))
    if state.truncated:
        log.warning("leitura de SSH truncada em %d linhas: pico de tentativas", LIMIT)
    state.available, state.error, state.last_poll = True, None, now


async def prune(now: float) -> None:
    async with sessionmaker()() as db:
        await db.execute(delete(SshEvent).where(SshEvent.ts < now - RETENTION_DAYS * 86400))
        await db.commit()


async def poll_forever() -> None:
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(ssh_state)
            if started - last_prune >= 3600:
                last_prune = started
                await prune(time.time())
        except Exception:
            log.exception("falha no ciclo de coleta de SSH")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))
