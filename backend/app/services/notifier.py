"""Notificações de alertas no Telegram, por um bot PRÓPRIO do koi-control.

- Só alertas que passam pela política (ligado, severidade mínima, categorias) viram mensagem;
  "resolvido" só sai para alertas que já tinham sido notificados.
- Texto puro (sem parse_mode): nada do conteúdo pode virar marcação. Vão título, resumo,
  host, origem e estado; nunca evidências, logs ou qualquer coisa do Hermes.
- Fila no banco com tentativas e espera crescente; teto de 20 envios por minuto. O motor de
  alertas só enfileira: o Telegram fora do ar nunca atrasa uma avaliação.
- O token é lido do arquivo a cada envio e é removido de qualquer mensagem de erro.
"""

import asyncio
import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.models import Alert, Notification, NotificationSetting
from app.database.session import sessionmaker

log = logging.getLogger("koi.notify")

API = "https://api.telegram.org"
SEND_SECONDS = 5.0
MAX_PER_MINUTE = 20
MAX_ATTEMPTS = 6
SEVERITY_RANK = {"info": 0, "warning": 1, "high": 2, "critical": 3}
CATEGORIES = ["infrastructure", "docker", "services", "security", "hermes", "system"]
DEFAULT_POLICY = {"enabled": True, "min_severity": "high", "categories": CATEGORIES, "notify_resolved": True}
CATEGORY_LABEL = {"infrastructure": "INFRASTRUCTURE", "docker": "DOCKER", "services": "SERVICES",
                  "security": "SECURITY", "hermes": "HERMES", "system": "SYSTEM"}
STATE_LABEL = {"open": "aberto", "reopen": "reaberto", "resolved": "resolvido"}
_TOKEN_LIKE = re.compile(r"bot\d{5,20}:[A-Za-z0-9_-]+|\d{5,20}:[A-Za-z0-9_-]{30,64}")


def validate_policy(current: dict, update: dict) -> dict:
    allowed = set(DEFAULT_POLICY)
    if not update or set(update) - allowed:
        raise ValueError(f"campos aceitos: {sorted(allowed)}")
    out = dict(current)
    for key, value in update.items():
        if key in ("enabled", "notify_resolved"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} deve ser true ou false")
        elif key == "min_severity":
            if value not in SEVERITY_RANK:
                raise ValueError(f"min_severity deve ser um de {list(SEVERITY_RANK)}")
        elif key == "categories":
            if not isinstance(value, list) or not value or any(c not in CATEGORIES for c in value):
                raise ValueError(f"categories deve ser uma lista não vazia de {CATEGORIES}")
            value = sorted(set(value), key=CATEGORIES.index)
        out[key] = value
    return out


def configured() -> bool:
    s = get_settings()
    return bool(s.telegram_chat_id and s.telegram_token())


def redact(text: str) -> str:
    token = get_settings().telegram_token()
    if token:
        text = text.replace(token, "[token]")
    return _TOKEN_LIKE.sub("[token]", text)


class Notifier:
    def __init__(self) -> None:
        self.policy: dict = dict(DEFAULT_POLICY)
        self.host = "koi-control"
        self._sent: deque[float] = deque()

    async def load(self) -> None:
        async with sessionmaker()() as db:
            row = await db.get(NotificationSetting, 1)
        if row is not None:
            try:
                self.policy = {**DEFAULT_POLICY, **json.loads(row.policy)}
            except json.JSONDecodeError:
                log.warning("política de notificação inválida no banco; usando a padrão")

    def wants(self, alert: Alert) -> bool:
        p = self.policy
        return (p["enabled"] and alert.category in p["categories"]
                and SEVERITY_RANK.get(alert.severity, 0) >= SEVERITY_RANK[p["min_severity"]])

    def format(self, alert: Alert, kind: str, now: float) -> str:
        hhmmss = datetime.fromtimestamp(now, UTC).strftime("%H:%M:%S UTC")
        lines = ["KOI CONTROL", f"{alert.severity.upper()} · {CATEGORY_LABEL.get(alert.category, 'ALERT')} ALERT · {hhmmss}",
                 "", alert.title]
        if kind != "resolved":
            lines.append(alert.description)
        lines += ["", f"Host: {self.host}", f"Ativo: {alert.asset}", f"Regra: {alert.rule}",
                  f"Estado: {STATE_LABEL.get(kind, kind)}"]
        if alert.occurrences > 1 and kind == "reopen":
            lines.append(f"Ocorrências: {alert.occurrences}")
        return "\n".join(lines)[:3500]

    async def enqueue_for_alert(self, db: AsyncSession, alert: Alert, kind: str, now: float) -> bool:
        """Chamado pelo motor dentro da transação dele. Devolve True se enfileirou."""
        if not configured() or not self.wants(alert):
            return False
        if kind == "resolved":
            if not self.policy["notify_resolved"]:
                return False
            notified = (await db.execute(select(Notification.id).where(
                Notification.alert_id == alert.id, Notification.kind.in_(("open", "reopen"))).limit(1))).scalar()
            if notified is None:
                return False
        db.add(Notification(alert_id=alert.id, kind=kind, severity=alert.severity, title=alert.title[:128],
                            text=self.format(alert, kind, now), status="pending", created_at=int(now),
                            next_try_at=int(now), attempts=0))
        return True

    async def enqueue_test(self, db: AsyncSession, actor: str, now: float) -> Notification:
        stamp = datetime.fromtimestamp(now, UTC).strftime("%H:%M:%S UTC")
        n = Notification(alert_id=None, kind="test", severity=None, title="Mensagem de teste",
                         text=f"KOI CONTROL\nTESTE · {stamp}\n\nNotificações configuradas.\nHost: {self.host}\nPedido por: {actor}",
                         status="pending", created_at=int(now), next_try_at=int(now), attempts=0)
        db.add(n)
        await db.flush()
        return n

    def _rate_ok(self, now: float) -> bool:
        while self._sent and self._sent[0] < now - 60:
            self._sent.popleft()
        return len(self._sent) < MAX_PER_MINUTE

    async def send_pending(self, now: float, transport=None) -> int:
        transport = transport or send_telegram
        sent = 0
        async with sessionmaker()() as db:
            pending = (await db.execute(select(Notification).where(
                Notification.status == "pending", Notification.next_try_at <= int(now))
                .order_by(Notification.id).limit(MAX_PER_MINUTE))).scalars().all()
            for n in pending:
                if not self._rate_ok(now):
                    break
                ok, error = await asyncio.to_thread(transport, n.text)
                n.attempts += 1
                if ok:
                    self._sent.append(now)
                    n.status, n.sent_at, n.last_error = "sent", int(now), None
                    if n.alert_id:
                        alert = await db.get(Alert, n.alert_id)
                        if alert is not None:
                            alert.last_notified_at = int(now)
                    sent += 1
                else:
                    n.last_error = redact(error or "erro desconhecido")[:256]
                    if n.attempts >= MAX_ATTEMPTS:
                        n.status = "failed"
                        log.warning("notificação %s desistida após %d tentativas: %s", n.id, n.attempts, n.last_error)
                    else:
                        n.next_try_at = int(now) + min(30 * 2 ** (n.attempts - 1), 3600)
            await db.commit()
        return sent


def send_telegram(text: str) -> tuple[bool, str | None]:
    """POST sendMessage em texto puro. Devolve (ok, erro sem o token)."""
    s = get_settings()
    token, chat = s.telegram_token(), s.telegram_chat_id
    if not token or not chat:
        return False, "notificações não configuradas"
    body = json.dumps({"chat_id": chat, "text": text, "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"{API}/bot{token}/sendMessage", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 (URL fixa https)
            data = json.loads(resp.read(65536) or b"{}")
        return (True, None) if data.get("ok") else (False, redact(str(data.get("description", "resposta inválida"))))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read(4096) or b"{}").get("description", "")
        except (json.JSONDecodeError, OSError):
            detail = ""
        return False, redact(f"HTTP {exc.code} {detail}".strip())
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return False, redact(f"{type(exc).__name__}: {exc}")


notifier = Notifier()


async def send_forever() -> None:
    from app.services.agent_client import AgentError, get_agent

    await notifier.load()
    while True:
        started = time.monotonic()
        try:
            if notifier.host == "koi-control":
                try:  # nome do host da VPS (o container tem outro hostname)
                    info = await get_agent().call("system.info")
                    if isinstance(info, dict) and re.fullmatch(r"[A-Za-z0-9.-]{1,64}", str(info.get("hostname", ""))):
                        notifier.host = info["hostname"]
                except AgentError:
                    pass
            await notifier.send_pending(time.time())
        except Exception:
            log.exception("falha no ciclo de notificações")
        await asyncio.sleep(max(SEND_SECONDS - (time.monotonic() - started), 1.0))
