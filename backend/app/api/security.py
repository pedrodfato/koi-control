"""Segurança: eventos detectados por regra (triagem humana) e a aba Autenticação.

Só admin. Os nomes de usuário de tentativas que falharam só aparecem se forem de um
usuário que existe: é comum digitar a senha no campo de usuário.
"""

import json
import time
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import Integer, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, client_ip, require_role
from app.database.models import Alert, AuditLog, SecurityEvent, SecurityEventTransition, SshEvent, UfwBlockMinute, User
from app.database.session import get_db
from app.schemas.security import SecurityEventDetailOut, SecurityEventOut, SecurityStateIn, SecurityTransitionOut
from app.services import audit, ssh_metrics, ufw_metrics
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


@router.get("/ssh")
async def ssh_overview(
    hours: int = Query(24, ge=1, le=168),
    _: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    since = time.time() - hours * 3600
    failure = SshEvent.kind.in_(ssh_metrics.FAILURE_KINDS)
    window = SshEvent.ts >= since
    is_fail = case((failure, 1), else_=0)
    is_invalid = case((failure & (SshEvent.user_valid.is_(False)), 1), else_=0)
    is_ok = case((SshEvent.kind == "accepted", 1), else_=0)

    totals = (await db.execute(select(func.sum(is_ok), func.sum(is_fail), func.sum(is_invalid),
                                      func.count(func.distinct(case((failure, SshEvent.ip)))))
                               .where(window))).one()
    ips = (await db.execute(
        select(SshEvent.ip, func.sum(is_fail).label("f"), func.sum(is_invalid), func.sum(is_ok),
               func.count(func.distinct(SshEvent.user)), func.max(SshEvent.ts))
        .where(window, SshEvent.kind != "preauth_close").group_by(SshEvent.ip)
        .order_by(func.sum(is_fail).desc(), func.max(SshEvent.ts).desc()).limit(20))).all()
    users = (await db.execute(
        select(SshEvent.user, func.count(), func.max(case((SshEvent.user_valid.is_(True), 1), else_=0)))
        .where(window, failure, SshEvent.user.is_not(None)).group_by(SshEvent.user)
        .order_by(func.count().desc()).limit(15))).all()
    accepted = (await db.execute(
        select(SshEvent.ts, SshEvent.user, SshEvent.ip, SshEvent.method)
        .where(window, SshEvent.kind == "accepted").order_by(SshEvent.ts.desc()).limit(50))).all()
    bucket = (func.cast(SshEvent.ts / 3600, Integer) * 3600).label("t")
    found = {int(t): (int(f or 0), int(a or 0)) for t, f, a in
             (await db.execute(select(bucket, func.sum(is_fail), func.sum(is_ok)).where(window).group_by("t"))).all()}
    # toda hora do período entra, com zero se não houve nada: o gráfico não liga pontos distantes com uma reta
    start, end = int(since // 3600) * 3600, int(time.time() // 3600) * 3600
    hourly = [(t, *found.get(t, (0, 0))) for t in range(start, end + 1, 3600)]
    return {
        "hours": hours,
        "status": ssh_metrics.ssh_state.status(),
        "summary": {"accepted": int(totals[0] or 0), "failures": int(totals[1] or 0),
                    "ips_with_failures": int(totals[3] or 0), "invalid_users": int(totals[2] or 0)},
        "top_ips": [{"ip": ip, "failures": int(f or 0), "invalid": int(i or 0), "accepted": int(a or 0),
                     "users": int(u or 0), "last_ts": last} for ip, f, i, a, u, last in ips],
        "top_users": [{"user": u, "count": int(n), "valid": bool(v)} for u, n, v in users],
        "accepted": [{"ts": ts, "user": u, "ip": ip, "method": m} for ts, u, ip, m in accepted],
        "hourly": [{"t": t, "failures": f, "accepted": a} for t, f, a in hourly],
    }


@router.get("/firewall")
async def firewall_overview(
    hours: int = Query(24, ge=1, le=168),
    _: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    since = int(time.time() - hours * 3600) // 60 * 60
    window = UfwBlockMinute.minute >= since
    port = case((UfwBlockMinute.dport >= 0, UfwBlockMinute.dport))
    blocks, sources, ports = (await db.execute(
        select(func.sum(UfwBlockMinute.count), func.count(func.distinct(UfwBlockMinute.src)),
               func.count(func.distinct(port))).where(window))).one()
    top_src = (await db.execute(
        select(UfwBlockMinute.src, func.sum(UfwBlockMinute.count), func.count(func.distinct(port)),
               func.max(UfwBlockMinute.minute))
        .where(window).group_by(UfwBlockMinute.src).order_by(func.sum(UfwBlockMinute.count).desc()).limit(20))).all()
    top_ports = (await db.execute(
        select(UfwBlockMinute.proto, UfwBlockMinute.dport, func.sum(UfwBlockMinute.count),
               func.count(func.distinct(UfwBlockMinute.src)))
        .where(window).group_by(UfwBlockMinute.proto, UfwBlockMinute.dport)
        .order_by(func.sum(UfwBlockMinute.count).desc()).limit(20))).all()
    bucket = (UfwBlockMinute.minute // 3600 * 3600).label("t")
    found = {int(t): int(n or 0) for t, n in
             (await db.execute(select(bucket, func.sum(UfwBlockMinute.count)).where(window).group_by("t"))).all()}
    start, end = since // 3600 * 3600, int(time.time() // 3600) * 3600
    return {
        "hours": hours,
        "status": ufw_metrics.ufw_state.status(),
        "summary": {"blocks": int(blocks or 0), "sources": int(sources or 0), "ports": int(ports or 0)},
        "top_sources": [{"src": s, "blocks": int(n), "ports": int(p or 0), "last": int(last)} for s, n, p, last in top_src],
        "top_ports": [{"proto": pr, "dport": d if d >= 0 else None, "blocks": int(n), "sources": int(srcs)}
                      for pr, d, n, srcs in top_ports],
        "hourly": [{"t": t, "blocks": found.get(t, 0)} for t in range(start, end + 1, 3600)],
    }
