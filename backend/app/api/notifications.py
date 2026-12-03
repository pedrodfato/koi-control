"""Notificações no Telegram: estado, política e mensagem de teste. Só admin; mudanças auditadas.

O token nunca sai daqui (nem mascarado): a tela só sabe se está configurado e os 4 últimos
dígitos do chat de destino.
"""

import json
import time
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import Principal, client_ip, require_role
from app.core.ratelimit import limiter
from app.database.models import Notification, NotificationSetting
from app.database.session import get_db
from app.services import audit
from app.services.notifier import configured, notifier, validate_policy

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _recent_row(n: Notification) -> dict:
    return {"id": n.id, "kind": n.kind, "severity": n.severity, "title": n.title, "status": n.status,
            "created_at": n.created_at, "sent_at": n.sent_at, "attempts": n.attempts, "last_error": n.last_error}


@router.get("")
async def state(_: Principal = Depends(require_role("admin")), db: AsyncSession = Depends(get_db)) -> dict:
    chat = get_settings().telegram_chat_id
    recent = (await db.execute(select(Notification).order_by(Notification.id.desc()).limit(30))).scalars()
    return {"configured": configured(), "chat": f"…{chat[-4:]}" if chat else None, "policy": notifier.policy,
            "recent": [_recent_row(n) for n in recent]}


@router.put("/policy")
async def update_policy(request: Request, body: dict[str, Any] = Body(...),
                        principal: Principal = Depends(require_role("admin")),
                        db: AsyncSession = Depends(get_db)) -> dict:
    before = dict(notifier.policy)
    try:
        after = validate_policy(before, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row = await db.get(NotificationSetting, 1)
    if row is None:
        row = NotificationSetting(id=1)
        db.add(row)
    row.policy, row.updated_at, row.updated_by = json.dumps(after), int(time.time()), principal.username[:32]
    await audit.record(db, actor=principal.username, action="notify.policy.update", success=True,
                       ip=client_ip(request), detail={"before": before, "after": after})
    notifier.policy = after
    return after


@router.post("/test", status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("5/minute")
async def send_test(request: Request, principal: Principal = Depends(require_role("admin")),
                    db: AsyncSession = Depends(get_db)) -> dict:
    if not configured():
        raise HTTPException(status.HTTP_409_CONFLICT, "bot do Telegram não configurado (token e chat_id)")
    n = await notifier.enqueue_test(db, principal.username, time.time())
    await audit.record(db, actor=principal.username, action="notify.test", success=True, ip=client_ip(request),
                       target=str(n.id))
    return {"id": n.id, "status": n.status}
