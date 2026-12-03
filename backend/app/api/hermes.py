"""Tela do Hermes: container (Docker), gateway, Telegram, modelo e atividade — sem conteúdo.

Tudo vem de dados já classificados (hermes_events) e do estado do Docker. Nada aqui
lê logs, nem toca na configuração ou no ciclo de vida do Hermes.
"""

import time

from fastapi import APIRouter, Depends
from sqlalchemy import Integer, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import Principal, require_role
from app.database.models import HermesEvent
from app.database.session import get_db
from app.services import docker_metrics, hermes_metrics

router = APIRouter(prefix="/api/hermes", tags=["hermes"])

LIFECYCLE = ("gateway_starting", "gateway_running", "gateway_shutdown")
TIMELINE_FIELDS = ("ts", "kind", "platform", "chars", "api_calls", "duration", "model", "provider", "count", "detail")


@router.get("")
async def overview(_: Principal = Depends(require_role("viewer")), db: AsyncSession = Depends(get_db)) -> dict:
    now = time.time()
    since = now - 86400
    name = get_settings().hermes_container
    ds = docker_metrics.docker_state
    c = next((x for x in ds.containers if x.get("name") == name), None) if ds.available else None
    container = None if c is None else {
        "name": name, "running": bool(c.get("running")), "state": c.get("state"), "health": c.get("health"),
        "started_at": c.get("started_at"), "restart_count": c.get("restart_count", 0),
        "stats": {k: (c.get("stats") or {}).get(k) for k in ("cpu_percent", "mem_used", "mem_limit")} if c.get("stats") else None,
    }

    last_life = (await db.execute(select(HermesEvent).where(HermesEvent.kind.in_(LIFECYCLE))
                                  .order_by(HermesEvent.ts.desc()).limit(1))).scalar()
    running_ev = (await db.execute(select(HermesEvent).where(HermesEvent.kind == "gateway_running")
                                   .order_by(HermesEvent.ts.desc()).limit(1))).scalar()
    gateway_state = {"gateway_running": "running", "gateway_starting": "starting",
                     "gateway_shutdown": "stopped"}.get(last_life.kind if last_life else "", "unknown")
    last_tg_error = (await db.execute(select(func.max(HermesEvent.ts)).where(HermesEvent.kind == "telegram_error"))).scalar()
    last_tg_ok = (await db.execute(select(func.max(HermesEvent.ts)).where(
        HermesEvent.kind.in_(("platform_connected", "message_received", "response_sent")),
        HermesEvent.platform == "telegram"))).scalar()

    window = HermesEvent.ts >= since
    received, responses, provider_errors, agent_errors, telegram_errors, avg_dur = (await db.execute(select(
        func.sum(case((HermesEvent.kind == "message_received", 1), else_=0)),
        func.sum(case((HermesEvent.kind == "response_sent", 1), else_=0)),
        func.sum(case((HermesEvent.kind.in_(("provider_rate_limit", "provider_error")), 1), else_=0)),
        func.sum(case((HermesEvent.kind == "agent_error", 1), else_=0)),
        func.sum(case((HermesEvent.kind == "telegram_error", 1), else_=0)),
        func.avg(case((HermesEvent.kind == "response_sent", HermesEvent.duration))),
    ).where(window))).one()
    last_activity = (await db.execute(select(func.max(HermesEvent.ts)).where(
        HermesEvent.kind.in_(("message_received", "response_sent"))))).scalar()

    bucket = (func.cast(HermesEvent.ts / 3600, Integer) * 3600).label("t")
    found = {int(t): (int(r or 0), int(s or 0), int(e or 0)) for t, r, s, e in (await db.execute(select(
        bucket,
        func.sum(case((HermesEvent.kind == "message_received", 1), else_=0)),
        func.sum(case((HermesEvent.kind == "response_sent", 1), else_=0)),
        func.sum(case((HermesEvent.kind.in_(("provider_rate_limit", "provider_error", "agent_error")), 1), else_=0)),
    ).where(window).group_by("t"))).all()}
    start, end = int(since // 3600) * 3600, int(now // 3600) * 3600
    hourly = [{"t": t, "received": found.get(t, (0, 0, 0))[0], "responses": found.get(t, (0, 0, 0))[1],
               "errors": found.get(t, (0, 0, 0))[2]} for t in range(start, end + 1, 3600)]

    restarts = (await db.execute(select(HermesEvent.ts).where(HermesEvent.kind == "gateway_starting")
                                 .order_by(HermesEvent.ts.desc()).limit(10))).scalars().all()
    timeline = (await db.execute(select(HermesEvent).order_by(HermesEvent.ts.desc()).limit(50))).scalars().all()
    st = hermes_metrics.hermes_state
    return {
        "status": st.status(),
        "container": container,
        "gateway": {"state": gateway_state, "since": last_life.ts if last_life else None,
                    "platforms": running_ev.count if running_ev else None},
        "telegram": {"last_ok": last_tg_ok, "last_error": last_tg_error,
                     "degraded": bool(last_tg_error and (not last_tg_ok or last_tg_error > last_tg_ok))},
        "model": st.model,
        "provider": st.provider,
        "last_activity": last_activity,
        "activity_24h": {"received": int(received or 0), "responses": int(responses or 0),
                         "provider_errors": int(provider_errors or 0), "agent_errors": int(agent_errors or 0),
                         "telegram_errors": int(telegram_errors or 0),
                         "avg_response_seconds": round(avg_dur, 1) if avg_dur is not None else None},
        "hourly": hourly,
        "restarts": [{"ts": ts} for ts in restarts],
        "timeline": [{k: getattr(e, k) for k in TIMELINE_FIELDS} for e in timeline],
    }
