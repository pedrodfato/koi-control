"""Módulo Services, somente leitura. Nenhuma rota pede start/stop/restart: o contrato nem tem essas operações."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from koi_shared.validators import SERVICE_UNIT_PATTERN

from app.core.deps import Principal, require_role
from app.schemas.services import ServiceEventOut, ServicesOut
from app.services import service_metrics

router = APIRouter(prefix="/api/services", tags=["services"])


@router.get("", response_model=ServicesOut)
async def services(_: Principal = Depends(require_role("viewer"))) -> dict:
    state = service_metrics.service_state
    if not state.available:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, state.error or "serviços indisponíveis")
    return state.snapshot()


@router.get("/events", response_model=list[ServiceEventOut])
async def service_events(
    unit: str | None = Query(None, pattern=SERVICE_UNIT_PATTERN, max_length=256),
    limit: int = Query(100, ge=1, le=500),
    _: Principal = Depends(require_role("viewer")),
) -> list[dict]:
    return await service_metrics.events(unit, limit)
