"""Notificações no Telegram: política, texto, fila, envio, token protegido e rotas."""

import asyncio
import json
import time

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import hash_password
from app.database.models import Alert, AuditLog, Notification, User
from app.database.session import dispose_db, sessionmaker
from app.services import notifier as notifier_mod
from app.services.alert_engine import AlertEngine
from app.services.alert_rules import Context, Observation, Rule
from app.services.notifier import DEFAULT_POLICY, Notifier, redact, validate_policy
from tests.conftest import CSRF, PASSWORD, login

TOKEN = "123456789:AAH-segredoDoBot_abcdefghijklmnopqrstu"


def run(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


@pytest.fixture
def bot(tmp_path, monkeypatch):
    f = tmp_path / "token"
    f.write_text(TOKEN)
    f.chmod(0o440)
    monkeypatch.setenv("KOI_TELEGRAM_BOT_TOKEN_FILE", str(f))
    monkeypatch.setenv("KOI_TELEGRAM_CHAT_ID", "987654321")
    get_settings.cache_clear()
    fresh = Notifier()
    fresh.host = "vps-exemplo"
    monkeypatch.setattr(notifier_mod, "notifier", fresh)
    import app.api.notifications as api_mod
    import app.services.alert_engine as engine_mod
    monkeypatch.setattr(engine_mod, "notifier", fresh)
    monkeypatch.setattr(api_mod, "notifier", fresh)
    yield fresh
    get_settings.cache_clear()


def alert(**kw):
    base = dict(id=7, dedup_key="ssh_bruteforce:45.12.0.9", rule="ssh_bruteforce", category="security", severity="high",
                asset="45.12.0.9", title="Força bruta no SSH", description="14 falha(s) de SSH em 5 min vindas de 45.12.0.9",
                state="open", evidence=json.dumps({"segredo_da_evidencia": "x"}), occurrences=1, opened_at=1, last_seen_at=1)
    return Alert(**{**base, **kw})


# ---------- política e texto ----------

def test_default_policy():
    assert DEFAULT_POLICY["min_severity"] == "high" and DEFAULT_POLICY["notify_resolved"] is True
    n = Notifier()
    assert n.wants(alert(severity="critical")) and n.wants(alert(severity="high"))
    assert not n.wants(alert(severity="warning"))


@pytest.mark.parametrize("update", [{}, {"min_severity": "urgent"}, {"categories": []}, {"categories": ["x"]},
                                    {"enabled": "sim"}, {"token": "x"}])
def test_policy_validation(update):
    with pytest.raises(ValueError):
        validate_policy(DEFAULT_POLICY, update)


def test_text_is_plain_and_has_no_evidence():
    n = Notifier()
    n.host = "vps-exemplo"
    text = n.format(alert(), "open", 1796330528.0)
    assert text.splitlines()[:4] == ["KOI CONTROL", "HIGH · SECURITY ALERT · 20:42:08 UTC", "", "Força bruta no SSH"]
    assert "Host: vps-exemplo" in text and "Estado: aberto" in text and "14 falha(s)" in text
    assert "segredo_da_evidencia" not in text and "<" not in text


def test_redact_removes_token(bot):
    assert TOKEN not in redact(f"falhou em https://api.telegram.org/bot{TOKEN}/sendMessage")
    assert "[token]" in redact("bot999999:qualquer-coisa")


# ---------- enfileiramento pelo motor ----------

class Switch:
    def __init__(self, sev="high"):
        self.state, self.sev = {}, sev

    def observe(self, ctx):
        return [Observation(a, f, c, self.sev, f"{a} resumo", {"x": 1}) for a, (f, c) in self.state.items()]


def engine_with(sw, category="security"):
    return AlertEngine([Rule("r", category, "Regra", sw.sev, 0, 0, "x", sw.observe)])


def ctx(now):
    return Context(now=now, system=None, agent_ok=True, docker=None, services=None)


async def queued():
    async with sessionmaker()() as db:
        return [(n.kind, n.status) for n in (await db.execute(select(Notification).order_by(Notification.id))).scalars()]


def test_open_reopen_and_resolved_are_queued(client, bot):
    sw = Switch()
    eng = engine_with(sw)

    async def scenario():
        sw.state = {"a": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = {"a": (False, True)}
        await eng.evaluate(ctx(10))
        sw.state = {"a": (True, False)}
        await eng.evaluate(ctx(20))
        return await queued()

    assert run(scenario) == [("open", "pending"), ("resolved", "pending"), ("reopen", "pending")]


def test_policy_filters_severity_category_and_resolved(client, bot):
    sw = Switch(sev="warning")
    eng = engine_with(sw)

    async def scenario():
        sw.state = {"a": (True, False)}
        await eng.evaluate(ctx(0))
        sw.state = {"a": (False, True)}
        await eng.evaluate(ctx(10))  # nunca foi notificado: o "resolvido" também não sai
        return await queued()

    assert run(scenario) == []
    bot.policy = validate_policy(DEFAULT_POLICY, {"categories": ["docker"]})
    sw2 = Switch(sev="critical")
    eng2 = engine_with(sw2, category="security")

    async def scenario2():
        sw2.state = {"b": (True, False)}
        await eng2.evaluate(ctx(30))
        return await queued()

    assert run(scenario2) == []


def test_nothing_is_queued_without_bot(client):
    sw = Switch()
    eng = engine_with(sw)

    async def scenario():
        sw.state = {"a": (True, False)}
        await eng.evaluate(ctx(0))
        return await queued()

    assert run(scenario) == []


# ---------- envio ----------

def seed_pending():
    async def inner():
        async with sessionmaker()() as db:
            db.add(alert(id=None, dedup_key="r:a"))
            await db.flush()
            a = (await db.execute(select(Alert))).scalar_one()
            db.add(Notification(alert_id=a.id, kind="open", severity="high", title="t", text="KOI CONTROL\n…",
                                status="pending", created_at=0, next_try_at=0, attempts=0))
            await db.commit()
    run(inner)


def notif():
    async def inner():
        async with sessionmaker()() as db:
            n = (await db.execute(select(Notification))).scalar_one()
            a = await db.get(Alert, n.alert_id)
            return n, a
    return run(inner)


def test_send_success_marks_sent_and_alert(client, bot):
    seed_pending()
    texts = []
    assert run(lambda: bot.send_pending(1000.0, transport=lambda t: (texts.append(t) or (True, None)))) == 1
    n, a = notif()
    assert (n.status, n.sent_at, n.attempts, a.last_notified_at) == ("sent", 1000, 1, 1000)
    assert texts == ["KOI CONTROL\n…"]


def test_send_failure_backs_off_redacts_and_gives_up(client, bot):
    seed_pending()
    fail = lambda t: (False, f"URLError: https://api.telegram.org/bot{TOKEN}/x recusado")  # noqa: E731
    run(lambda: bot.send_pending(1000.0, transport=fail))
    n, _ = notif()
    assert (n.status, n.attempts, n.next_try_at) == ("pending", 1, 1030)
    assert TOKEN not in n.last_error and "[token]" in n.last_error
    assert run(lambda: bot.send_pending(1010.0, transport=fail)) == 0  # ainda esperando
    for t in range(6):
        run(lambda: bot.send_pending(10_000.0 * (t + 2), transport=fail))
    n, _ = notif()
    assert n.status == "failed" and n.attempts == 6


def test_rate_limit(client, bot):
    async def inner():
        async with sessionmaker()() as db:
            db.add_all(Notification(kind="test", title="t", text="x", status="pending", created_at=0, next_try_at=0,
                                    attempts=0) for _ in range(25))
            await db.commit()
    run(inner)
    assert run(lambda: bot.send_pending(1000.0, transport=lambda t: (True, None))) == 20
    assert run(lambda: bot.send_pending(1001.0, transport=lambda t: (True, None))) == 0
    assert run(lambda: bot.send_pending(1061.0, transport=lambda t: (True, None))) == 5


# ---------- rotas ----------

def test_routes_admin_only(client):
    assert client.get("/api/notifications").status_code == 401

    async def seed():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    run(seed)
    client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF)
    assert client.get("/api/notifications").status_code == 403
    assert client.post("/api/notifications/test", headers=CSRF).status_code == 403


def test_state_never_exposes_token(client, bot):
    login(client)
    body = client.get("/api/notifications").json()
    assert body["configured"] is True and body["chat"] == "…4321"
    assert TOKEN not in json.dumps(body) and "987654321" not in json.dumps(body)


def test_test_message_requires_bot_and_is_audited(client, bot):
    login(client)
    r = client.post("/api/notifications/test", headers=CSRF)
    assert r.status_code == 202
    assert run(queued) == [("test", "pending")]

    async def audit_rows():
        async with sessionmaker()() as db:
            return list((await db.execute(select(AuditLog).where(AuditLog.action == "notify.test"))).scalars())
    assert len(run(audit_rows)) == 1


def test_test_message_409_without_bot(client):
    login(client)
    assert client.post("/api/notifications/test", headers=CSRF).status_code == 409


def test_policy_update_validated_and_audited(client, bot):
    login(client)
    r = client.put("/api/notifications/policy", json={"min_severity": "critical", "notify_resolved": False}, headers=CSRF)
    assert r.status_code == 200 and bot.policy["min_severity"] == "critical"
    assert client.put("/api/notifications/policy", json={"min_severity": "x"}, headers=CSRF).status_code == 422
    assert client.put("/api/notifications/policy", json={"min_severity": "high"}).status_code == 403  # sem CSRF


def test_token_file_must_not_be_world_readable(tmp_path, monkeypatch):
    f = tmp_path / "token"
    f.write_text(TOKEN)
    f.chmod(0o444)
    monkeypatch.setenv("KOI_TELEGRAM_BOT_TOKEN_FILE", str(f))
    get_settings.cache_clear()
    try:
        assert get_settings().telegram_token() is None
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("chat", ["abc", "12 34", "1" * 21])
def test_invalid_chat_id_rejected(monkeypatch, chat):
    from pydantic import ValidationError

    from app.core.config import Settings
    monkeypatch.setenv("KOI_TELEGRAM_CHAT_ID", chat)
    with pytest.raises(ValidationError):
        Settings()


def test_engine_queues_with_real_clock(client, bot):
    sw = Switch()
    eng = engine_with(sw)
    sw.state = {"a": (True, False)}
    run(lambda: eng.evaluate(ctx(time.time())))
    assert run(queued) == [("open", "pending")]
