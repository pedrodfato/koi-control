"""Linha do tempo da plataforma. Três categorias, sempre rotuladas, nunca misturadas:

- operational: transições de serviços e ciclo de vida dos alertas;
- security:    eventos de segurança e a triagem deles (só admin);
- audit:       ações administrativas e de autenticação do audit_log (só admin).

Cada fonte é consultada separadamente (ts < before, mais recentes primeiro) e o
resultado é intercalado por horário. ``next_before`` pagina para trás.
"""

import json
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, require_role
from app.database.models import Alert, AlertTransition, AuditLog, SecurityEvent, SecurityEventTransition, ServiceEvent, User
from app.database.session import get_db
from app.schemas.security import ActivityPageOut

router = APIRouter(prefix="/api/activity", tags=["activity"])

UNKNOWN_USER = "(usuário inexistente)"


def _epoch(ts: datetime) -> float:
    return (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).timestamp()


async def _operational(db: AsyncSession, before: float, limit: int) -> list[dict]:
    svc = (await db.execute(select(ServiceEvent).where(ServiceEvent.ts < before)
                            .order_by(ServiceEvent.ts.desc(), ServiceEvent.id.desc()).limit(limit))).scalars()
    items = [{"ts": float(e.ts), "category": "operational", "source": "services", "kind": f"service.{e.kind}",
              "title": e.unit, "detail": e.detail, "ref": f"service:{e.unit}"} for e in svc]
    rows = (await db.execute(select(AlertTransition, Alert).join(Alert, Alert.id == AlertTransition.alert_id)
                             .where(AlertTransition.ts < before)
                             .order_by(AlertTransition.ts.desc(), AlertTransition.id.desc()).limit(limit))).all()
    items += [{"ts": float(t.ts), "category": "operational", "source": "alerts", "kind": f"alert.{t.to_state}",
               "title": f"{a.title} · {a.asset}", "detail": t.note, "actor": t.actor, "ref": f"alert:{a.id}"}
              for t, a in rows]
    return items


async def _security(db: AsyncSession, before: float, limit: int) -> list[dict]:
    rows = (await db.execute(select(SecurityEventTransition, SecurityEvent)
                             .join(SecurityEvent, SecurityEvent.id == SecurityEventTransition.event_id)
                             .where(SecurityEventTransition.ts < before)
                             .order_by(SecurityEventTransition.ts.desc(), SecurityEventTransition.id.desc())
                             .limit(limit))).all()
    return [{"ts": float(t.ts), "category": "security", "source": e.source, "kind": f"security.{t.to_state}",
             "title": f"{e.title} · {e.asset}", "detail": t.note, "actor": t.actor, "ref": f"security:{e.id}"}
            for t, e in rows]


async def _audit(db: AsyncSession, before: float, limit: int) -> list[dict]:
    known = set((await db.execute(select(User.username))).scalars())
    rows = (await db.execute(select(AuditLog).where(AuditLog.ts < datetime.fromtimestamp(before, UTC))
                             .order_by(AuditLog.ts.desc(), AuditLog.id.desc()).limit(limit))).scalars()
    items = []
    for r in rows:
        detail = None
        if r.detail:
            try:
                parsed = json.loads(r.detail)
                detail = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
                                   for k, v in parsed.items())[:300] if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                detail = None
        actor = r.actor if r.success or r.actor in known else UNKNOWN_USER
        # em auth.* o alvo é o id da sessão: não diz nada a quem lê a linha do tempo
        title = "koi-control" if r.action.startswith("auth.") else (r.target or r.action)
        items.append({"ts": _epoch(r.ts), "category": "audit", "source": "koi-control", "kind": r.action,
                      "title": title, "detail": " · ".join(x for x in (detail, r.ip) if x) or None,
                      "actor": actor, "success": r.success, "ref": f"audit:{r.id}"})
    return items


@router.get("", response_model=ActivityPageOut)
async def activity(
    category: str = Query("all", pattern="^(all|operational|security|audit)$"),
    before: float | None = Query(None, gt=0),
    limit: int = Query(100, ge=1, le=500),
    principal: Principal = Depends(require_role("viewer")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    admin = principal.role == "admin"
    if category in ("security", "audit") and not admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "permissão insuficiente")
    wanted = {"operational", "security", "audit"} if category == "all" else {category}
    if not admin:
        wanted = {"operational"}
    cutoff = before if before is not None else time.time() + 1
    items: list[dict] = []
    if "operational" in wanted:
        items += await _operational(db, cutoff, limit)
    if "security" in wanted:
        items += await _security(db, cutoff, limit)
    if "audit" in wanted:
        items += await _audit(db, cutoff, limit)
    items.sort(key=lambda i: i["ts"], reverse=True)
    page = items[:limit]
    return {"items": page, "next_before": page[-1]["ts"] if len(page) == limit else None}
