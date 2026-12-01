import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import AuditLog


async def record(
    db: AsyncSession,
    *,
    actor: str,
    action: str,
    success: bool,
    target: str | None = None,
    ip: str | None = None,
    detail: dict[str, Any] | None = None,
    commit: bool = True,
) -> None:
    db.add(
        AuditLog(
            actor=actor[:32],
            action=action,
            target=target,
            success=success,
            ip=ip,
            detail=json.dumps(detail, ensure_ascii=False) if detail else None,
        )
    )
    if commit:
        await db.commit()
