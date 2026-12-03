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
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import case, delete, func, select

from app.core.config import get_settings
from app.database.models import (
    Alert,
    AlertRuleSetting,
    AlertTransition,
    AuditLog,
    SecurityEvent,
    SecurityEventTransition,
    HermesEvent,
    SshEvent,
    UfwBlockMinute,
)
from app.database.session import sessionmaker
from app.services.alert_rules import Context, Observation, Rule, Tracker, build_rules
from app.services.notifier import notifier

log = logging.getLogger("koi.alerts")

EVAL_SECONDS = 10.0
COOLDOWN = 600
TOUCH_SECONDS = 60
STALE_SNAPSHOT = 30
RETENTION_DAYS = 90
MAX_EVIDENCE = 2000
SYSTEM_ACTOR = "sistema"
ACTIVE = ("open", "acknowledged")
SECURITY_OPEN = ("new", "investigating")
AUTH_FAILURE_ACTIONS = ("auth.login", "auth.refresh_reuse")
SSH_FAILURE_KINDS = ("failed", "invalid_user", "max_auth")
NEW_IP_LOOKBACK = 30 * 86400


def _evidence(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, default=str)
    return raw if len(raw) <= MAX_EVIDENCE else json.dumps({"truncated": True})


class AlertEngine:
    def __init__(self, rules: list[Rule], factory: Callable[[dict], list[Rule]] | None = None) -> None:
        self.rules = {r.id: r for r in rules}
        self._factory = factory  # reconstrói as regras com limites editados
        self.overrides: dict[str, dict] = {}
        self.trackers: dict[str, Tracker] = {}
        self.last_obs: dict[str, Observation] = {}
        self._touched: dict[str, float] = {}
        # o WebSocket lê daqui (nunca consulta o banco dentro do handler)
        self.cached_summary: dict = {"active": 0, "by_severity": {}, "by_category": {}}

    async def restore(self) -> None:
        async with sessionmaker()() as db:
            keys = (await db.execute(select(Alert.dedup_key).where(Alert.state.in_(ACTIVE)))).scalars().all()
            rows = (await db.execute(select(AlertRuleSetting))).scalars().all()
        for key in keys:
            self.trackers[key] = Tracker(firing=True)
        for row in rows:
            try:
                self.overrides[row.rule] = json.loads(row.params)
            except json.JSONDecodeError:
                log.warning("limites inválidos no banco para %s; usando os padrões", row.rule)
        self._rebuild()

    def _rebuild(self) -> None:
        if self._factory is not None:
            self.rules = {r.id: r for r in self._factory(self.overrides)}

    def apply_overrides(self, rule_id: str, params: dict) -> None:
        """Limites novos valem a partir da próxima avaliação (janelas em curso seguem)."""
        self.overrides[rule_id] = params
        self._rebuild()

    async def load_auth(self, now: float) -> dict[str, dict] | None:
        """Falhas de login no koi-control por IP, na janela da regra auth_failures."""
        rule = self.rules.get("auth_failures")
        if rule is None or not rule.enabled:
            return None
        since = datetime.fromtimestamp(now - rule.params["window"], UTC)
        async with sessionmaker()() as db:
            rows = (await db.execute(
                select(AuditLog.ip, AuditLog.action, AuditLog.actor, AuditLog.detail)
                .where(AuditLog.action.in_(AUTH_FAILURE_ACTIONS), AuditLog.success.is_(False), AuditLog.ts >= since)
            )).all()
        out: dict[str, dict] = {}
        users: dict[str, set[str]] = {}
        for ip, action, actor, detail in rows:
            key = ip or "desconhecido"
            entry = out.setdefault(key, {"count": 0, "reasons": Counter()})
            entry["count"] += 1
            reason = "refresh_reuse" if action == "auth.refresh_reuse" else "bad_credentials"
            try:
                reason = json.loads(detail).get("reason", reason) if detail and action == "auth.login" else reason
            except (json.JSONDecodeError, AttributeError):
                pass
            entry["reasons"][str(reason)[:32]] += 1
            users.setdefault(key, set()).add(actor)
        for key, entry in out.items():
            entry["reasons"] = dict(entry["reasons"])
            entry["distinct_usernames"] = len(users[key])
        return out

    def condition_active(self, key: str) -> bool:
        obs = self.last_obs.get(key)
        return bool(obs and obs.fire)

    def forget(self, key: str) -> None:
        """Resolução manual: a regra precisa disparar de novo para reabrir."""
        self.trackers.pop(key, None)

    async def load_ssh(self, now: float) -> dict | None:
        """Agregados de SSH por IP nas janelas das regras ssh_* (lidos de ssh_events)."""
        rules = {rid: self.rules.get(rid) for rid in ("ssh_bruteforce", "ssh_invalid_users", "ssh_new_ip_login")}
        if not any(r and r.enabled for r in rules.values()):
            return None
        bf_window = rules["ssh_bruteforce"].params["window"] if rules["ssh_bruteforce"] else 300
        inv_window = rules["ssh_invalid_users"].params["window"] if rules["ssh_invalid_users"] else 600
        new_window = rules["ssh_new_ip_login"].params["window"] if rules["ssh_new_ip_login"] else 900
        async with sessionmaker()() as db:
            recent = (await db.execute(
                select(SshEvent.ip, SshEvent.kind, SshEvent.user, SshEvent.user_valid, SshEvent.ts)
                .where(SshEvent.ts >= now - max(bf_window, inv_window), SshEvent.kind.in_(SSH_FAILURE_KINDS)))).all()
            accepted = (await db.execute(
                select(SshEvent.ip, SshEvent.user, SshEvent.method, SshEvent.ts)
                .where(SshEvent.kind == "accepted", SshEvent.ts >= now - NEW_IP_LOOKBACK - new_window)
                .order_by(SshEvent.ts))).all()
        by_ip: dict[str, dict] = {}
        invalid: dict[str, set[str]] = {}
        for ip, kind, user, valid, ts in recent:
            entry = by_ip.setdefault(ip, {"failures": 0, "invalid_users": 0, "sample": []})
            if ts >= now - bf_window:
                entry["failures"] += 1
            if ts >= now - inv_window and valid is False and user:
                invalid.setdefault(ip, set()).add(user)
        for ip, names in invalid.items():
            by_ip[ip]["invalid_users"] = len(names)
            by_ip[ip]["sample"] = sorted(names)[:5]
        # IP novo: primeiro login aceito dele cai na janela e não há outro nos 30 dias anteriores
        first: dict[str, tuple] = {}
        for ip, user, method, ts in accepted:
            first.setdefault(ip, (ts, user, method))
        new_logins = {ip: {"user": user, "method": method, "ts": ts}
                      for ip, (ts, user, method) in first.items() if ts >= now - new_window}
        return {"by_ip": by_ip, "new_logins": new_logins}

    async def load_ufw(self, now: float) -> dict | None:
        """Portas distintas e bloqueios por origem na janela de port_scan (só se a regra estiver ligada)."""
        rule = self.rules.get("port_scan")
        if rule is None or not rule.enabled:
            return None
        since = int(now - rule.params["window"]) // 60 * 60
        async with sessionmaker()() as db:
            rows = (await db.execute(
                select(UfwBlockMinute.src,
                       func.count(func.distinct(case((UfwBlockMinute.dport >= 0, UfwBlockMinute.dport)))),
                       func.sum(UfwBlockMinute.count))
                .where(UfwBlockMinute.minute >= since).group_by(UfwBlockMinute.src))).all()
        return {src: {"ports": int(ports or 0), "blocks": int(blocks or 0)} for src, ports, blocks in rows}

    async def load_hermes(self, now: float) -> dict | None:
        """Falhas do provedor e do Telegram nas janelas das regras hermes_*."""
        rp, rt = self.rules.get("hermes_provider_errors"), self.rules.get("hermes_telegram_errors")
        if not any(r and r.enabled for r in (rp, rt)):
            return None
        wp = rp.params["window"] if rp else 900
        wt = rt.params["window"] if rt else 600
        async with sessionmaker()() as db:
            provider = (await db.execute(select(func.count()).where(
                HermesEvent.kind.in_(("provider_rate_limit", "provider_error")), HermesEvent.ts >= now - wp))).scalar()
            telegram = (await db.execute(select(func.count()).where(
                HermesEvent.kind == "telegram_error", HermesEvent.ts >= now - wt))).scalar()
        return {"provider_errors": int(provider or 0), "telegram_errors": int(telegram or 0)}

    async def evaluate(self, ctx: Context) -> None:
        now = int(ctx.now)
        for rule in self.rules.values():
            if not rule.enabled:
                await self._drop_rule(rule.id, now)
                continue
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

    async def _drop_rule(self, rule_id: str, now: int) -> None:
        prefix = f"{rule_id}:"
        for key in [k for k in self.trackers if k.startswith(prefix)]:
            if self.trackers.pop(key).firing:
                await self._clear(key, now, "regra desativada")
            self.last_obs.pop(key, None)

    async def _security_event(self, db, rule: Rule, key: str, obs: Observation, now: int, alert_id: int) -> None:
        sec = rule.security or {}
        event = (await db.execute(select(SecurityEvent).where(
            SecurityEvent.dedup_key == key, SecurityEvent.state.in_(SECURITY_OPEN)))).scalar()
        if event is not None:  # mesma origem ainda em triagem: o evento cresce, não duplica
            event.last_seen, event.occurrences, event.alert_id = now, event.occurrences + 1, alert_id
            event.evidence, event.description, event.severity = _evidence(obs.evidence), obs.summary[:512], obs.severity
            return
        event = SecurityEvent(dedup_key=key, source=sec.get("source", "koi-control"), type=sec.get("type", rule.id),
                              severity=obs.severity, asset=obs.asset[:256], title=rule.title,
                              description=obs.summary[:512], evidence=_evidence(obs.evidence), rule=rule.id,
                              state="new", first_seen=now, last_seen=now, occurrences=1, alert_id=alert_id)
        db.add(event)
        await db.flush()
        db.add(SecurityEventTransition(event_id=event.id, ts=now, actor=SYSTEM_ACTOR, from_state=None, to_state="new"))
        log.warning("evento de segurança: %s (%s)", key, obs.summary)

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
                alert_id = recent.id
                await notifier.enqueue_for_alert(db, recent, "reopen", now)
            else:
                alert = Alert(dedup_key=key, rule=rule.id, category=rule.category, severity=obs.severity,
                              asset=obs.asset[:256], title=rule.title, description=obs.summary[:512], state="open",
                              evidence=_evidence(obs.evidence), occurrences=1, opened_at=now, last_seen_at=now)
                db.add(alert)
                await db.flush()
                db.add(AlertTransition(alert_id=alert.id, ts=now, actor=SYSTEM_ACTOR, from_state=None, to_state="open"))
                log.warning("alerta aberto: %s (%s)", key, obs.summary)
                alert_id = alert.id
                await notifier.enqueue_for_alert(db, alert, "open", now)
            if rule.security:
                await self._security_event(db, rule, key, obs, now, alert_id)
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
            await notifier.enqueue_for_alert(db, alert, "resolved", now)
            await db.commit()
        log.info("alerta resolvido: %s", key)

    async def _touch(self, key: str, obs: Observation, now: int) -> None:
        self._touched[key] = now
        async with sessionmaker()() as db:
            alert = (await db.execute(select(Alert).where(Alert.dedup_key == key, Alert.state.in_(ACTIVE)))).scalar()
            if alert is not None:
                alert.last_seen_at, alert.evidence = now, _evidence(obs.evidence)
                alert.description, alert.severity = obs.summary[:512], obs.severity
                event = (await db.execute(select(SecurityEvent).where(
                    SecurityEvent.dedup_key == key, SecurityEvent.state.in_(SECURITY_OPEN)))).scalar()
                if event is not None:
                    event.last_seen, event.evidence = now, _evidence(obs.evidence)
                    event.description = obs.summary[:512]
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
            await db.execute(delete(SecurityEvent).where(SecurityEvent.state.not_in(SECURITY_OPEN),
                                                         SecurityEvent.last_seen < cutoff))
            await db.commit()


_engine: AlertEngine | None = None


def get_engine() -> AlertEngine:
    global _engine
    if _engine is None:
        s = get_settings()

        def factory(overrides: dict) -> list[Rule]:
            return build_rules(s.hermes_container, set(s.alert_container_exclude), overrides)

        _engine = AlertEngine(factory({}), factory)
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
            ctx = current_context(now)
            ctx.auth = await engine.load_auth(now)
            from app.services.ssh_metrics import ssh_state

            ctx.ssh = await engine.load_ssh(now) if ssh_state.available else None
            from app.services.ufw_metrics import ufw_state

            ctx.ufw = await engine.load_ufw(now) if ufw_state.available else None
            from app.services.hermes_metrics import hermes_state

            ctx.hermes = await engine.load_hermes(now) if hermes_state.available else None
            await engine.evaluate(ctx)
            if await engine.refresh_summary():
                hub.publish({"type": "alerts", "data": engine.cached_summary})
            if started - last_prune >= 3600:
                last_prune = started
                await engine.prune(now)
        except Exception:
            log.exception("falha no ciclo do motor de alertas")
        await asyncio.sleep(max(EVAL_SECONDS - (time.monotonic() - started), 1.0))
