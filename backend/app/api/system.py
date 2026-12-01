from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import Principal, require_role
from app.services.agent_client import AgentError, get_agent
from app.services.metrics import history, hub

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/info")
async def info(_: Principal = Depends(require_role("viewer"))) -> dict:
    try:
        return await get_agent().call("system.info")
    except AgentError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.message) from exc


@router.get("/snapshot")
async def snapshot(_: Principal = Depends(require_role("viewer"))) -> dict:
    if hub.latest is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, hub.agent_error or "aguardando a primeira coleta")
    return {"agent_ok": hub.agent_ok, "agent_error": hub.agent_error, "data": hub.latest}


@router.get("/history")
async def get_history(
    range: Literal["1h", "6h", "24h", "7d"] = Query("1h"),
    _: Principal = Depends(require_role("viewer")),
) -> dict:
    return await history(range)
