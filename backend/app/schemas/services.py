"""Respostas do módulo Services. Também são a allowlist de saída da API: qualquer
campo que o agent mande a mais (ex.: ExecStart, Environment de um unit file) é descartado."""

from typing import Annotated

from koi_shared.validators import SERVICE_UNIT_PATTERN
from pydantic import BaseModel, ConfigDict, Field

Unit = Annotated[str, Field(pattern=SERVICE_UNIT_PATTERN, max_length=256)]
State = Annotated[str, Field(max_length=32)]


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ServiceOut(_Out):
    unit: Unit
    description: Annotated[str, Field(max_length=128)] | None = None
    load: State
    active: State
    sub: State
    enabled: State | None = None
    main_pid: int | None = None
    exit_code: State | None = None
    exit_status: int | None = None
    result: State | None = None
    restarts: int | None = None
    active_since: float | None = None
    inactive_since: float | None = None
    triggered_by: list[Unit] = []


class ServiceSummaryOut(_Out):
    total: int = 0
    active: int = 0
    failed: int = 0
    inactive: int = 0
    not_loaded: int = 0


class ServicesOut(_Out):
    available: bool
    error: str | None = None
    ts: float | None = None
    truncated: bool = False
    summary: ServiceSummaryOut = ServiceSummaryOut()
    highlights: list[str] = []
    services: list[ServiceOut] = []


class ServiceEventOut(_Out):
    id: int
    ts: int
    unit: str
    kind: str
    detail: str | None = None


class JournalEntryOut(_Out):
    ts: float | None = None
    priority: int | None = None
    pid: int | None = None
    ident: Annotated[str, Field(max_length=64)] | None = None
    text: Annotated[str, Field(max_length=2000)]


class JournalLogsOut(_Out):
    unit: Unit
    lines: int
    since_seconds: int
    truncated: bool = False
    entries: list[JournalEntryOut] = []
