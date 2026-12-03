"""Coleta incremental dos eventos do Hermes (agent -> koi-hermes-reader) para ``hermes_events``.

Os eventos já chegam sem conteúdo; aqui ainda passam por uma allowlist de tipos e
campos. A cada 60 s pede só o trecho desde o último evento visto (folga de 120 s; a
restrição única descarta repetidos). Retenção de 30 dias.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert

from app.database.models import HermesEvent
from app.database.session import sessionmaker
from app.schemas.docker import validate_or_none
from app.services.agent_client import AgentError, get_agent

log = logging.getLogger("koi.hermes")

POLL_SECONDS = 60.0
FIRST_SINCE = 86_400
OVERLAP = 120
MAX_SINCE = 604_800
RETENTION_DAYS = 30

Kind = Literal["gateway_starting", "gateway_running", "gateway_shutdown", "platform_connected", "message_received",
               "response_sent", "telegram_error", "api_call", "provider_rate_limit", "provider_error", "agent_error"]
Name = Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z0-9._:/@-]+$")]


class HermesEventIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ts: float
    kind: Kind
    platform: Annotated[str, Field(max_length=24, pattern=r"^[a-z0-9_]+$")] | None = None
    chars: Annotated[int, Field(ge=0)] | None = None
    api_calls: Annotated[int, Field(ge=0)] | None = None
    duration: Annotated[float, Field(ge=0)] | None = None
    model: Name | None = None
    provider: Name | None = None
    count: Annotated[int, Field(ge=0)] | None = None
    detail: Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z0-9_.]+$")] | None = None


@dataclass
class HermesState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    last_poll: float | None = None
    last_ts: float | None = None
    unknown: int = 0
    model: str | None = None
    provider: str | None = None
    files: dict = field(default_factory=dict)

    def status(self) -> dict:
        return {"available": self.available, "error": self.error, "last_poll": self.last_poll,
                "unknown": self.unknown, "files": self.files}


hermes_state = HermesState()


def _name(value: object) -> str | None:
    checked = validate_or_none(HermesEventIn, {"ts": 0, "kind": "api_call", "model": value})
    return checked["model"] if checked else None


async def poll_once(state: HermesState) -> None:
    now = time.time()
    if state.last_ts is None:
        async with sessionmaker()() as db:
            state.last_ts = (await db.execute(select(func.max(HermesEvent.ts)))).scalar()
    since = FIRST_SINCE if state.last_ts is None else int(now - state.last_ts) + OVERLAP
    since = max(60, min(since, MAX_SINCE))
    try:
        raw = await get_agent().call("hermes.events", {"since_seconds": since})
    except AgentError as exc:
        if state.available:
            log.warning("eventos do Hermes indisponíveis: %s", exc)
        state.available, state.error = False, exc.message
        return
    items = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        state.available, state.error = False, "resposta inválida do leitor do Hermes"
        return
    rows = [e for e in (validate_or_none(HermesEventIn, item) for item in items) if e is not None]
    if len(rows) != len(items):
        log.warning("%d evento(s) do Hermes descartado(s): fora do esquema", len(items) - len(rows))
    if rows:
        async with sessionmaker()() as db:
            await db.execute(insert(HermesEvent).values(rows).on_conflict_do_nothing())
            await db.commit()
        state.last_ts = max([r["ts"] for r in rows] + ([state.last_ts] if state.last_ts else []))
    state.model = _name(raw.get("model")) or state.model
    state.provider = _name(raw.get("provider")) or state.provider
    files = raw.get("files")
    state.files = {k: bool(v) for k, v in files.items() if k in ("gateway.log", "agent.log")} if isinstance(files, dict) else {}
    state.unknown = int(raw.get("unknown") or 0)
    state.available, state.error, state.last_poll = True, None, now


async def prune(now: float) -> None:
    async with sessionmaker()() as db:
        await db.execute(delete(HermesEvent).where(HermesEvent.ts < now - RETENTION_DAYS * 86400))
        await db.commit()


async def poll_forever() -> None:
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(hermes_state)
            if started - last_prune >= 3600:
                last_prune = started
                await prune(time.time())
        except Exception:
            log.exception("falha no ciclo de coleta do Hermes")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))
