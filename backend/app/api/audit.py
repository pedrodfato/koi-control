from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, require_role
from app.database.models import AuditLog
from app.database.session import get_db
from app.schemas.auth import AuditOut

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("", response_model=list[AuditOut])
async def list_audit(
    limit: int = Query(100, ge=1, le=500),
    before_id: int | None = Query(None, ge=1),
    _: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if before_id is not None:
        stmt = stmt.where(AuditLog.id < before_id)
    return list((await db.execute(stmt)).scalars())
