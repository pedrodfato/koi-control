"""Respostas do módulo Processes. Também são a allowlist de saída da API: qualquer
campo que o agent mande a mais (por defeito ou comprometimento) é descartado."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# o agent já corta em 64; texto maior indica agent fora do contrato e o item é descartado
Text = Annotated[str, Field(max_length=64)]


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ProcessOut(_Out):
    pid: int
    ppid: int | None = None
    name: Text
    exe_name: Text | None = None
    user: Text | None = None
    status: Text
    cpu_percent: float = 0.0
    mem_rss: int = 0
    mem_percent: float = 0.0
    threads: int = 0
    create_time: float = 0.0
    cpu_time: float = 0.0


class ProcessSummaryOut(_Out):
    total: int = 0
    running: int = 0
    sleeping: int = 0
    zombie: int = 0
    threads: int = 0


class ProcessesOut(_Out):
    available: bool
    error: str | None = None
    ts: float | None = None
    truncated: bool = False
    summary: ProcessSummaryOut = ProcessSummaryOut()
    processes: list[ProcessOut] = []
