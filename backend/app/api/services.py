"""Módulo Services, somente leitura. Nenhuma rota pede start/stop/restart: o contrato nem tem essas operações.

Logs vêm do koi-journal-reader (via agent): só admin, e cada leitura é auditada
sem o conteúdo, como os logs do Docker.
"""

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from koi_shared.validators import SERVICE_UNIT_PATTERN
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, client_ip, require_role
from app.core.ratelimit import limiter
from app.database.session import get_db
from app.schemas.docker import validate_or_none
from app.schemas.services import JournalLogsOut, ServiceEventOut, ServicesOut
from app.services import audit, service_metrics
from app.services.agent_client import AgentError, get_agent

router = APIRouter(prefix="/api/services", tags=["services"])

_UNAVAILABLE = {"journal_unavailable", "journal_timeout", "journal_busy", "unavailable", "timeout"}


def _http_error(exc: AgentError) -> HTTPException:
    if exc.code in _UNAVAILABLE:
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.message)
    if exc.code == "invalid_params":
        return HTTPException(422, exc.message)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message)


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


@router.get("/{unit}/logs", response_model=JournalLogsOut)
@limiter.limit("30/minute")
async def service_logs(
    request: Request,
    unit: str = Path(pattern=SERVICE_UNIT_PATTERN, max_length=256),
    # mesmos limites de JournalLines / JournalSinceSeconds do contrato
    lines: int = Query(200, ge=1, le=500),
    since_seconds: int = Query(0, ge=0, le=604_800),
    principal: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    params = {"unit": unit, "lines": lines, "since_seconds": since_seconds}
    try:
        result = await get_agent().call("journal.unit_logs", params)
    except AgentError as exc:
        await audit.record(db, actor=principal.username, action="journal.logs.read", target=unit, success=False,
                           ip=client_ip(request), detail={"lines": lines, "since_seconds": since_seconds, "reason": exc.code})
        raise _http_error(exc) from exc
    checked = validate_or_none(JournalLogsOut, result)
    await audit.record(db, actor=principal.username, action="journal.logs.read", target=unit, success=True,
                       ip=client_ip(request),
                       detail={"lines": lines, "since_seconds": since_seconds,
                               "returned": len(checked["entries"]) if checked else 0,
                               "truncated": checked["truncated"] if checked else False})
    if checked is None:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "resposta inválida do leitor do journal")
    return checked
