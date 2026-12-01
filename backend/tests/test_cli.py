import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import cli
from app.core.config import get_settings
from app.core.security import verify_password
from app.database.models import AuditLog, AuthSession, User
from app.database.session import dispose_db, init_db, sessionmaker

GOOD = "senha-nova-bem-longa-1"


@pytest.fixture
def db_url(tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/cli.db")
    get_settings.cache_clear()
    yield
    asyncio.run(dispose_db())
    get_settings.cache_clear()


def typed(monkeypatch, *answers):
    """Simula o que é digitado nos prompts do getpass."""
    it = iter(answers)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(it))


def run(command, username="pedro"):
    return asyncio.run(cli._run(argparse.Namespace(command=command, username=username)))


def query(fn):
    async def inner():
        async with sessionmaker()() as db:
            return await fn(db)

    try:
        return asyncio.run(inner())
    finally:
        asyncio.run(dispose_db())


def audit_rows():
    return query(lambda db: _all(db, select(AuditLog).order_by(AuditLog.id)))


async def _all(db, stmt):
    return list((await db.execute(stmt)).scalars())


def user():
    return query(lambda db: _first(db, select(User).where(User.username == "pedro")))


async def _first(db, stmt):
    return (await db.execute(stmt)).scalar_one_or_none()


def add_sessions(n):
    async def inner(db):
        u = (await db.execute(select(User))).scalar_one()
        for i in range(n):
            db.add(AuthSession(id=f"s{i}", user_id=u.id, current_refresh_jti=f"j{i}",
                               expires_at=datetime.now(UTC) + timedelta(hours=1)))
        await db.commit()

    query(inner)


def test_create_admin_is_audited(db_url, monkeypatch):
    typed(monkeypatch, GOOD, GOOD)
    assert run("create-admin") == 0
    assert verify_password(user().password_hash, GOOD)
    [entry] = audit_rows()
    assert (entry.actor, entry.action, entry.target, entry.success) == ("cli", "cli.create_admin", "pedro", True)


def test_second_admin_refused_and_audited(db_url, monkeypatch):
    typed(monkeypatch, GOOD, GOOD)
    run("create-admin")
    assert run("create-admin", username="outro") == 1
    entry = audit_rows()[-1]
    assert (entry.action, entry.target, entry.success) == ("cli.create_admin", "outro", False)
    assert "já existe um administrador" in json.loads(entry.detail)["reason"]
    assert len(query(lambda db: _all(db, select(User)))) == 1


@pytest.mark.parametrize(
    "answers,reason",
    [(("curta",), "senha curta demais"), ((GOOD, GOOD + "x"), "as senhas não conferem")],
)
def test_reset_refused_changes_nothing(db_url, monkeypatch, answers, reason):
    typed(monkeypatch, GOOD, GOOD)
    run("create-admin")
    add_sessions(2)
    old_hash = user().password_hash
    typed(monkeypatch, *answers)
    assert run("reset-password") == 1
    assert user().password_hash == old_hash  # senha antiga continua valendo
    active = query(lambda db: _all(db, select(AuthSession).where(AuthSession.revoked_at.is_(None))))
    assert len(active) == 2  # nenhuma sessão derrubada
    entry = audit_rows()[-1]
    assert (entry.action, entry.success, json.loads(entry.detail)["reason"]) == ("cli.reset_password", False, reason)


def test_reset_password_revokes_and_counts(db_url, monkeypatch):
    typed(monkeypatch, GOOD, GOOD)
    run("create-admin")
    add_sessions(3)
    query(lambda db: _set_failures(db))
    typed(monkeypatch, "outra-senha-longa-2", "outra-senha-longa-2")
    assert run("reset-password") == 0
    u = user()
    assert verify_password(u.password_hash, "outra-senha-longa-2")
    assert not verify_password(u.password_hash, GOOD)
    assert (u.failed_logins, u.locked_until) == (0, None)
    entry = audit_rows()[-1]
    assert (entry.action, entry.success, json.loads(entry.detail)) == ("cli.reset_password", True, {"sessions_revoked": 3})


async def _set_failures(db):
    u = (await db.execute(select(User))).scalar_one()
    u.failed_logins = 4
    u.locked_until = datetime.now(UTC) + timedelta(minutes=5)
    await db.commit()


def test_revoke_sessions_is_audited(db_url, monkeypatch):
    typed(monkeypatch, GOOD, GOOD)
    run("create-admin")
    add_sessions(2)
    assert run("revoke-sessions") == 0
    entry = audit_rows()[-1]
    assert (entry.action, entry.success, json.loads(entry.detail)) == ("cli.revoke_sessions", True, {"sessions_revoked": 2})
    assert run("revoke-sessions") == 0
    assert json.loads(audit_rows()[-1].detail) == {"sessions_revoked": 0}


def test_unknown_user_refused_and_audited(db_url):
    asyncio.run(init_db())
    asyncio.run(dispose_db())
    assert run("revoke-sessions", username="ninguem") == 1
    entry = audit_rows()[-1]
    assert (entry.action, entry.target, entry.success) == ("cli.revoke_sessions", "ninguem", False)
    assert json.loads(entry.detail)["reason"] == "usuário não encontrado"


def test_password_never_reaches_audit_log(db_url, monkeypatch):
    typed(monkeypatch, GOOD, GOOD)
    run("create-admin")
    typed(monkeypatch, GOOD, "diferente-mas-longa")
    run("reset-password")
    typed(monkeypatch, "terceira-senha-ok", "terceira-senha-ok")
    run("reset-password")
    dump = " ".join(f"{e.actor} {e.action} {e.target} {e.detail}" for e in audit_rows())
    for secret in (GOOD, "diferente-mas-longa", "terceira-senha-ok"):
        assert secret not in dump
