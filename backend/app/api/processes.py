"""Módulo Processes, somente leitura. Sem kill/renice: a API nem tem como pedir isso ao agent."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import Principal, require_role
from app.schemas.processes import ProcessesOut
from app.services import process_metrics

router = APIRouter(prefix="/api/processes", tags=["processes"])


@router.get("", response_model=ProcessesOut)
async def processes(_: Principal = Depends(require_role("viewer"))) -> dict:
    state = process_metrics.process_state
    if not state.available:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, state.error or "lista de processos indisponível")
    return state.snapshot()


@router.get("/history")
async def process_history(
    range: Literal["1h", "6h", "24h", "7d"] = Query("1h"),
    metric: Literal["cpu", "mem"] = Query("cpu"),
    _: Principal = Depends(require_role("viewer")),
) -> dict:
    return await process_metrics.history(range, metric)
