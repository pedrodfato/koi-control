"""Módulo Docker, somente leitura. A API não tem acesso ao Docker: tudo passa por
agent -> koi-docker-reader, com operações tipadas do contrato."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, client_ip, require_role
from app.core.ratelimit import limiter
from app.database.session import get_db
from app.schemas.docker import ContainerDetailOut, ContainersOut, DockerSummaryOut, ImageOut, LogsOut, validate_or_none
from app.services import audit
from app.services.agent_client import AgentError, get_agent
from app.services.docker_metrics import docker_state, history, merge, public_info

router = APIRouter(prefix="/api/docker", tags=["docker"])

# mesmo padrão de ContainerRef (koi_shared); validado de novo no agent e no reader
REF_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$"
Ref = Path(pattern=REF_PATTERN, max_length=128)

_STATUS = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "invalid_params": 422,
    "unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    "timeout": status.HTTP_503_SERVICE_UNAVAILABLE,
    "docker_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    "docker_timeout": status.HTTP_503_SERVICE_UNAVAILABLE,
}


def _http_error(exc: AgentError) -> HTTPException:
    return HTTPException(_STATUS.get(exc.code, status.HTTP_502_BAD_GATEWAY), exc.message)


def _checked(model, data) -> dict:
    out = validate_or_none(model, data)
    if out is None:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "resposta inválida do leitor do Docker")
    return out


@router.get("/summary", response_model=DockerSummaryOut)
async def summary(_: Principal = Depends(require_role("viewer"))) -> dict:
    return {**docker_state.summary(), "info": public_info(docker_state.info)}


@router.get("/containers", response_model=ContainersOut)
async def containers(_: Principal = Depends(require_role("viewer"))) -> dict:
    return docker_state.snapshot()


@router.get("/containers/{ref}", response_model=ContainerDetailOut)
async def container_detail(ref: str = Ref, _: Principal = Depends(require_role("viewer"))) -> dict:
    try:
        raw = await get_agent().call("docker.containers.inspect", {"ref": ref})
    except AgentError as exc:
        raise _http_error(exc) from exc
    if not isinstance(raw, dict):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "resposta inválida do leitor do Docker")
    live = next((c for c in docker_state.containers if c.get("name") == raw.get("name")), None)
    [entry] = merge([raw], [], 0.0, {})
    entry["stats"] = live.get("stats") if live else None
    return _checked(ContainerDetailOut, entry)


@router.get("/containers/{ref}/history")
async def container_history(
    ref: str = Ref,
    range: Literal["1h", "6h", "24h", "7d"] = Query("1h"),
    _: Principal = Depends(require_role("viewer")),
) -> dict:
    return await history(ref, range)


@router.get("/containers/{ref}/logs", response_model=LogsOut)
@limiter.limit("30/minute")
async def container_logs(
    request: Request,
    ref: str = Ref,
    # mesmos limites de LogTail / LogSinceSeconds do contrato (test_docker_api confere)
    tail: int = Query(200, ge=1, le=1000),
    since_seconds: int = Query(0, ge=0, le=86_400),
    principal: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Só admin. Cada consulta é auditada, mas o CONTEÚDO dos logs nunca vai para o audit_log."""
    params = {"ref": ref, "tail": tail, "since_seconds": since_seconds}
    try:
        result = await get_agent().call("docker.containers.logs", params)
    except AgentError as exc:
        await audit.record(db, actor=principal.username, action="docker.logs.read", target=ref, success=False,
                           ip=client_ip(request), detail={"tail": tail, "since_seconds": since_seconds, "reason": exc.code})
        raise _http_error(exc) from exc
    checked = validate_or_none(LogsOut, result)
    lines = checked["lines"] if checked else None
    await audit.record(db, actor=principal.username, action="docker.logs.read", target=ref, success=True,
                       ip=client_ip(request),
                       detail={"tail": tail, "since_seconds": since_seconds,
                               "lines": len(lines) if isinstance(lines, list) else 0,
                               "truncated": checked["truncated"] if checked else False})
    if checked is None:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "resposta inválida do leitor do Docker")
    return checked


@router.get("/images", response_model=list[ImageOut])
async def images(_: Principal = Depends(require_role("viewer"))) -> list:
    try:
        raw = await get_agent().call("docker.images.list")
    except AgentError as exc:
        raise _http_error(exc) from exc
    if not isinstance(raw, list):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "resposta inválida do leitor do Docker")
    return [i for i in (validate_or_none(ImageOut, x) for x in raw) if i is not None]
