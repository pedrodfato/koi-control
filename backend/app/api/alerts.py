"""Central de alertas. Leitura para viewer; reconhecer e resolver só admin, com auditoria.

Resolver à mão só vale quando a condição de disparo não está ativa agora: um alerta
cuja causa continua presente não some por um clique.
"""

import json
import time
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, client_ip, require_role
from app.database.models import Alert, AlertRuleSetting, AlertTransition
from app.database.session import get_db
from app.schemas.alerts import (
    AlertActionIn,
    AlertDetailOut,
    AlertOut,
    AlertSummaryOut,
    AlertTransitionOut,
    Category,
    RuleOut,
)
from app.services import alert_engine, audit
from app.services.alert_engine import ACTIVE
from app.services.alert_rules import DEFAULTS, Rule, validate_update
from app.services.metrics import hub

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@router.get("", response_model=list[AlertOut])
async def list_alerts(
    state: Literal["active", "resolved", "all"] = Query("active"),
    category: Category | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    _: Principal = Depends(require_role("viewer")),
    db: AsyncSession = Depends(get_db),
) -> list[Alert]:
    stmt = select(Alert).order_by(Alert.last_seen_at.desc(), Alert.id.desc()).limit(limit)
    if state == "active":
        stmt = stmt.where(Alert.state.in_(ACTIVE))
    elif state == "resolved":
        stmt = stmt.where(Alert.state == "resolved")
    if category:
        stmt = stmt.where(Alert.category == category)
    return list((await db.execute(stmt)).scalars())


@router.get("/summary", response_model=AlertSummaryOut)
async def summary(_: Principal = Depends(require_role("viewer"))) -> dict:
    engine = alert_engine.get_engine()
    await engine.refresh_summary()
    return engine.cached_summary


def _rule_out(rule: Rule) -> dict:
    out = RuleOut.model_validate(rule).model_dump()
    out["editable"] = sorted(DEFAULTS.get(rule.id, {}))
    return out


@router.get("/rules", response_model=list[RuleOut])
async def rules(_: Principal = Depends(require_role("viewer"))) -> list:
    return [_rule_out(r) for r in alert_engine.get_engine().rules.values()]


@router.put("/rules/{rule_id}", response_model=RuleOut)
async def update_rule(
    rule_id: str,
    request: Request,
    body: dict[str, Any] = Body(...),
    principal: Principal = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    engine = alert_engine.get_engine()
    rule = engine.rules.get(rule_id)
    if rule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "regra não encontrada")
    if not body or len(body) > len(DEFAULTS[rule_id]):
        raise HTTPException(422, "informe só os campos a alterar")
    before = dict(rule.params)
    try:
        after = validate_update(rule_id, before, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row = await db.get(AlertRuleSetting, rule_id)
    if row is None:
        row = AlertRuleSetting(rule=rule_id)
        db.add(row)
    row.params, row.updated_at, row.updated_by = json.dumps(after), int(time.time()), principal.username[:32]
    await audit.record(db, actor=principal.username, action="alert.rule.update", target=rule_id, success=True,
                       ip=client_ip(request), detail={"before": before, "after": after})
    engine.apply_overrides(rule_id, after)
    return _rule_out(engine.rules[rule_id])


async def _detail(db: AsyncSession, alert: Alert) -> dict:
    trans = (await db.execute(select(AlertTransition).where(AlertTransition.alert_id == alert.id)
                              .order_by(AlertTransition.id))).scalars()
    out = AlertDetailOut.model_validate(alert).model_dump()
    out["condition_active"] = alert_engine.get_engine().condition_active(alert.dedup_key)
    out["transitions"] = [AlertTransitionOut.model_validate(t).model_dump() for t in trans]
    return out


async def _get(db: AsyncSession, alert_id: int) -> Alert:
    alert = await db.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alerta não encontrado")
    return alert


@router.get("/{alert_id}", response_model=AlertDetailOut)
async def detail(alert_id: int, _: Principal = Depends(require_role("viewer")),
                 db: AsyncSession = Depends(get_db)) -> dict:
    return await _detail(db, await _get(db, alert_id))


async def _transition(db: AsyncSession, request: Request, principal: Principal, alert: Alert, to_state: str,
                      note: str | None, action: str) -> dict:
    now = int(time.time())
    db.add(AlertTransition(alert_id=alert.id, ts=now, actor=principal.username[:32], from_state=alert.state,
                           to_state=to_state, note=note))
    alert.state = to_state
    if to_state == "acknowledged":
        alert.acknowledged_at, alert.acknowledged_by = now, principal.username[:32]
    else:
        alert.resolved_at, alert.resolved_by = now, principal.username[:32]
    await audit.record(db, actor=principal.username, action=action, target=str(alert.id), success=True,
                       ip=client_ip(request), detail={"note": note, "rule": alert.rule, "asset": alert.asset})
    await db.refresh(alert)
    engine = alert_engine.get_engine()
    if await engine.refresh_summary():  # o contador da barra lateral muda na hora
        hub.publish({"type": "alerts", "data": engine.cached_summary})
    return await _detail(db, alert)


@router.post("/{alert_id}/ack", response_model=AlertDetailOut)
async def acknowledge(alert_id: int, request: Request, body: AlertActionIn,
                      principal: Principal = Depends(require_role("admin")),
                      db: AsyncSession = Depends(get_db)) -> dict:
    alert = await _get(db, alert_id)
    if alert.state != "open":
        raise HTTPException(status.HTTP_409_CONFLICT, f"alerta está {alert.state}; só alertas abertos são reconhecidos")
    return await _transition(db, request, principal, alert, "acknowledged", body.note, "alert.ack")


@router.post("/{alert_id}/resolve", response_model=AlertDetailOut)
async def resolve(alert_id: int, request: Request, body: AlertActionIn,
                  principal: Principal = Depends(require_role("admin")),
                  db: AsyncSession = Depends(get_db)) -> dict:
    alert = await _get(db, alert_id)
    if alert.state not in ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "alerta já resolvido")
    engine = alert_engine.get_engine()
    if engine.condition_active(alert.dedup_key):
        raise HTTPException(status.HTTP_409_CONFLICT, "a condição ainda está ativa; reconheça o alerta em vez de resolver")
    engine.forget(alert.dedup_key)
    return await _transition(db, request, principal, alert, "resolved", body.note, "alert.resolve")
