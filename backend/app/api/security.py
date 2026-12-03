"""Segurança: eventos detectados por regra (triagem humana) e a aba Autenticação.

Só admin. Os nomes de usuário de tentativas que falharam só aparecem se forem de um
usuário que existe: é comum digitar a senha no campo de usuário.
"""

import json
import time
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, client_ip, require_role
from app.database.models import Alert, AuditLog, SecurityEvent, SecurityEventTransition, User
from app.database.session import get_db
from app.schemas.security import SecurityEventDetailOut, SecurityEventOut, SecurityStateIn, SecurityTransitionOut
from app.services import audit
from app.services.alert_engine import SECURITY_OPEN

router = APIRouter(prefix="/api/security", tags=["security"])

AUTH_ACTIONS = ("auth.login", "auth.logout", "auth.refresh_reuse")
UNKNOWN_USER = "(usuário inexistente)"
# triagem: de onde para onde um evento pode ir
TRANSITIONS = {
    "new": {"investigating", "resolved", "false_positive"},
    "investigating": {"resolved", "false_positive", "new"},
    "resolved": {"investigating"},
    "false_positive": {"investigating"},
}


@router.get("/events", response_model=list[SecurityEventOut])
async def list_events(
    state: str = Query("open", pattern="^(open|closed|all)$"),
    limit: int = Query(100, ge=1, le=500),
    _: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> list[SecurityEvent]:
    stmt = select(SecurityEvent).order_by(SecurityEvent.last_seen.desc(), SecurityEvent.id.desc()).limit(limit)
    if state == "open":
        stmt = stmt.where(SecurityEvent.state.in_(SECURITY_OPEN))
    elif state == "closed":
        stmt = stmt.where(SecurityEvent.state.not_in(SECURITY_OPEN))
    return list((await db.execute(stmt)).scalars())


async def _detail(db: AsyncSession, event: SecurityEvent) -> dict:
    trans = (await db.execute(select(SecurityEventTransition).where(SecurityEventTransition.event_id == event.id)
                              .order_by(SecurityEventTransition.id))).scalars()
    out = SecurityEventDetailOut.model_validate(event).model_dump()
    out["transitions"] = [SecurityTransitionOut.model_validate(t).model_dump() for t in trans]
    alert = await db.get(Alert, event.alert_id) if event.alert_id else None
    out["alert"] = {"id": alert.id, "state": alert.state} if alert else None
    return out


async def _get(db: AsyncSession, event_id: int) -> SecurityEvent:
    event = await db.get(SecurityEvent, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "evento não encontrado")
    return event


@router.get("/events/{event_id}", response_model=SecurityEventDetailOut)
async def detail(event_id: int, _: Principal = Depends(require_role("admin")),
                 db: AsyncSession = Depends(get_db)) -> dict:
    return await _detail(db, await _get(db, event_id))


@router.post("/events/{event_id}/state", response_model=SecurityEventDetailOut)
async def change_state(event_id: int, request: Request, body: SecurityStateIn,
                       principal: Principal = Depends(require_role("admin")),
                       db: AsyncSession = Depends(get_db)) -> dict:
    event = await _get(db, event_id)
    if body.state not in TRANSITIONS.get(event.state, set()):
        raise HTTPException(status.HTTP_409_CONFLICT, f"não é possível ir de {event.state} para {body.state}")
    before = event.state
    db.add(SecurityEventTransition(event_id=event.id, ts=int(time.time()), actor=principal.username[:32],
                                   from_state=before, to_state=body.state, note=body.note))
    event.state = body.state
    await audit.record(db, actor=principal.username, action="security.event.state", target=str(event.id),
                       success=True, ip=client_ip(request), detail={"from": before, "to": body.state, "note": body.note})
    await db.refresh(event)
    return await _detail(db, event)


def _reason(row: AuditLog) -> str | None:
    if row.action == "auth.refresh_reuse":
        return "refresh_reuse"
    if row.action == "auth.login" and not row.success and row.detail:
        try:
            return str(json.loads(row.detail).get("reason"))[:32]
        except (json.JSONDecodeError, AttributeError):
            return None
    return None


@router.get("/auth")
async def auth_overview(
    hours: int = Query(24, ge=1, le=168),
    _: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    since = datetime.now(UTC) - timedelta(hours=hours)
    known = set((await db.execute(select(User.username))).scalars())
    found = (await db.execute(select(AuditLog).where(AuditLog.action.in_(AUTH_ACTIONS), AuditLog.ts >= since)
                              .order_by(AuditLog.id.desc()).limit(2000))).scalars().all()
    by_ip: dict[str, dict] = {}
    recent = []
    for row in found:
        ip = row.ip or "desconhecido"
        ts = row.ts.replace(tzinfo=UTC).timestamp() if row.ts.tzinfo is None else row.ts.timestamp()
        entry = by_ip.setdefault(ip, {"ip": ip, "failures": 0, "successes": 0, "last_ts": ts, "last_failure_reason": None})
        if row.success:
            entry["successes"] += row.action == "auth.login"
        else:
            entry["failures"] += 1
            entry["last_failure_reason"] = entry["last_failure_reason"] or _reason(row)
        if len(recent) < 200:
            recent.append({"ts": ts, "actor": row.actor if row.actor in known else UNKNOWN_USER, "action": row.action,
                           "success": row.success, "ip": ip, "reason": _reason(row)})
    ordered = sorted(by_ip.values(), key=lambda e: (-e["failures"], -e["last_ts"]))
    return {"hours": hours, "by_ip": ordered, "recent": recent}
