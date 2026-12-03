"""Motor de alertas: aplica as regras ao estado em memória e mantém a tabela ``alerts``.

Roda a cada 10 s na API. Não fala com o agent: só lê o que os pollers já coletaram.
Deduplicação por ``regra:ativo``; um disparo até ``COOLDOWN`` segundos depois de
resolvido reabre o mesmo alerta. Depois de um reinício, os alertas ativos do banco
voltam como "disparados" (as janelas, essas, recomeçam do zero).
"""

import asyncio
import json
import logging
import time

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.database.models import Alert, AlertTransition
from app.database.session import sessionmaker
from app.services.alert_rules import Context, Observation, Rule, Tracker, build_rules

log = logging.getLogger("koi.alerts")

EVAL_SECONDS = 10.0
COOLDOWN = 600
TOUCH_SECONDS = 60
STALE_SNAPSHOT = 30
RETENTION_DAYS = 90
MAX_EVIDENCE = 2000
SYSTEM_ACTOR = "sistema"
ACTIVE = ("open", "acknowledged")


def _evidence(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, default=str)
    return raw if len(raw) <= MAX_EVIDENCE else json.dumps({"truncated": True})


class AlertEngine:
    def __init__(self, rules: list[Rule]) -> None:
        self.rules = {r.id: r for r in rules}
        self.trackers: dict[str, Tracker] = {}
        self.last_obs: dict[str, Observation] = {}
        self._touched: dict[str, float] = {}
        # o WebSocket lê daqui (nunca consulta o banco dentro do handler)
        self.cached_summary: dict = {"active": 0, "by_severity": {}, "by_category": {}}

    async def restore(self) -> None:
        async with sessionmaker()() as db:
            keys = (await db.execute(select(Alert.dedup_key).where(Alert.state.in_(ACTIVE)))).scalars().all()
        for key in keys:
            self.trackers[key] = Tracker(firing=True)

    def condition_active(self, key: str) -> bool:
        obs = self.last_obs.get(key)
        return bool(obs and obs.fire)

    def forget(self, key: str) -> None:
        """Resolução manual: a regra precisa disparar de novo para reabrir."""
        self.trackers.pop(key, None)

    async def evaluate(self, ctx: Context) -> None:
        now = int(ctx.now)
        for rule in self.rules.values():
            observed = rule.observe(ctx)
            if observed is None:
                continue  # fonte indisponível: nada abre e nada fecha
            seen = set()
            for obs in observed:
                key = f"{rule.id}:{obs.asset}"
                seen.add(key)
                self.last_obs[key] = obs
                tracker = self.trackers.setdefault(key, Tracker())
                action = tracker.update(ctx.now, obs.fire, obs.clear, rule.fire_after, rule.clear_after)
                if action == "fire":
                    await self._fire(rule, key, obs, now)
                elif action == "clear":
                    await self._clear(key, now, "condição normalizada")
                elif tracker.firing and ctx.now - self._touched.get(key, 0) >= TOUCH_SECONDS:
                    await self._touch(key, obs, now)
            prefix = f"{rule.id}:"
            for key in [k for k in self.trackers if k.startswith(prefix) and k not in seen]:
                if self.trackers.pop(key).firing:
                    await self._clear(key, now, "o ativo não aparece mais na fonte")
                self.last_obs.pop(key, None)

    async def _fire(self, rule: Rule, key: str, obs: Observation, now: int) -> None:
        self._touched[key] = now
        async with sessionmaker()() as db:
            active = (await db.execute(select(Alert).where(Alert.dedup_key == key, Alert.state.in_(ACTIVE)))).scalar()
            if active is not None:  # já aberto (ex.: corrida com reinício): só atualiza
                active.last_seen_at, active.evidence = now, _evidence(obs.evidence)
                await db.commit()
                return
            recent = (await db.execute(
                select(Alert).where(Alert.dedup_key == key, Alert.state == "resolved",
                                    Alert.resolved_at >= now - COOLDOWN)
                .order_by(Alert.id.desc()).limit(1))).scalar()
            if recent is not None:
                recent.state, recent.occurrences = "open", recent.occurrences + 1
                recent.resolved_at = recent.resolved_by = recent.acknowledged_at = recent.acknowledged_by = None
                recent.last_seen_at, recent.severity = now, obs.severity
                recent.description, recent.evidence = obs.summary[:512], _evidence(obs.evidence)
                db.add(AlertTransition(alert_id=recent.id, ts=now, actor=SYSTEM_ACTOR, from_state="resolved",
                                       to_state="open", note="reaberto dentro do cooldown"))
                log.warning("alerta reaberto: %s (%s)", key, obs.summary)
            else:
                alert = Alert(dedup_key=key, rule=rule.id, category=rule.category, severity=obs.severity,
                              asset=obs.asset[:256], title=rule.title, description=obs.summary[:512], state="open",
                              evidence=_evidence(obs.evidence), occurrences=1, opened_at=now, last_seen_at=now)
                db.add(alert)
                await db.flush()
                db.add(AlertTransition(alert_id=alert.id, ts=now, actor=SYSTEM_ACTOR, from_state=None, to_state="open"))
                log.warning("alerta aberto: %s (%s)", key, obs.summary)
            await db.commit()

    async def _clear(self, key: str, now: int, note: str) -> None:
        self._touched.pop(key, None)
        async with sessionmaker()() as db:
            alert = (await db.execute(select(Alert).where(Alert.dedup_key == key, Alert.state.in_(ACTIVE)))).scalar()
            if alert is None:
                return
            db.add(AlertTransition(alert_id=alert.id, ts=now, actor=SYSTEM_ACTOR, from_state=alert.state,
                                   to_state="resolved", note=note))
            alert.state, alert.resolved_at, alert.resolved_by, alert.last_seen_at = "resolved", now, SYSTEM_ACTOR, now
            await db.commit()
        log.info("alerta resolvido: %s", key)

    async def _touch(self, key: str, obs: Observation, now: int) -> None:
        self._touched[key] = now
        async with sessionmaker()() as db:
            alert = (await db.execute(select(Alert).where(Alert.dedup_key == key, Alert.state.in_(ACTIVE)))).scalar()
            if alert is not None:
                alert.last_seen_at, alert.evidence = now, _evidence(obs.evidence)
                alert.description, alert.severity = obs.summary[:512], obs.severity
                await db.commit()

    async def summary(self) -> dict:
        async with sessionmaker()() as db:
            rows = (await db.execute(select(Alert.severity, Alert.category, func.count())
                                     .where(Alert.state.in_(ACTIVE)).group_by(Alert.severity, Alert.category))).all()
        by_sev: dict[str, int] = {}
        by_cat: dict[str, int] = {}
        for sev, cat, n in rows:
            by_sev[sev] = by_sev.get(sev, 0) + n
            by_cat[cat] = by_cat.get(cat, 0) + n
        return {"active": sum(by_sev.values()), "by_severity": by_sev, "by_category": by_cat}

    async def refresh_summary(self) -> bool:
        """Recalcula o resumo; devolve True se mudou (para publicar no WebSocket)."""
        summary = await self.summary()
        changed = summary != self.cached_summary
        self.cached_summary = summary
        return changed

    async def prune(self, now: float) -> None:
        cutoff = int(now) - RETENTION_DAYS * 86400
        async with sessionmaker()() as db:
            await db.execute(delete(Alert).where(Alert.state == "resolved", Alert.resolved_at < cutoff))
            await db.commit()


_engine: AlertEngine | None = None


def get_engine() -> AlertEngine:
    global _engine
    if _engine is None:
        s = get_settings()
        _engine = AlertEngine(build_rules(s.hermes_container, set(s.alert_container_exclude)))
    return _engine


def current_context(now: float) -> Context:
    # imports locais: os pollers importam este módulo indiretamente pelo main
    from app.services import docker_metrics, service_metrics
    from app.services.metrics import hub

    snap = hub.latest if hub.agent_ok and hub.latest and now - float(hub.latest.get("ts", 0)) <= STALE_SNAPSHOT else None
    docker = docker_metrics.docker_state.containers if docker_metrics.docker_state.available else None
    svc = service_metrics.service_state
    services = svc.services if svc.available else None
    return Context(now=now, system=snap, agent_ok=hub.agent_ok, docker=docker, services=services,
                   highlights=set(get_settings().services_highlight))


async def poll_forever() -> None:
    from app.services.metrics import hub

    engine = get_engine()
    await engine.restore()
    last_prune = 0.0
    while True:
        started = time.monotonic()
        try:
            now = time.time()
            await engine.evaluate(current_context(now))
            if await engine.refresh_summary():
                hub.publish({"type": "alerts", "data": engine.cached_summary})
            if started - last_prune >= 3600:
                last_prune = started
                await engine.prune(now)
        except Exception:
            log.exception("falha no ciclo do motor de alertas")
        await asyncio.sleep(max(EVAL_SECONDS - (time.monotonic() - started), 1.0))
