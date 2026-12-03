import asyncio
import json

import pytest
from sqlalchemy import select

from app.api import services as services_api
from app.core.security import hash_password
from app.database.models import AuditLog, User
from app.database.session import dispose_db, sessionmaker
from app.services.agent_client import AgentError
from tests.conftest import CSRF, PASSWORD, login

LOG_TEXT = "Failed password for invalid user admin from 203.0.113.9"
SECRET = "SEGREDO-DO-JOURNAL-58"
URL = "/api/services/ssh.service/logs"


def reply(entries=None, **extra):
    return {"unit": "ssh.service", "lines": 200, "since_seconds": 0, "truncated": False,
            "entries": entries if entries is not None else
            [{"ts": 1796255673.1, "priority": 6, "pid": 42, "ident": "sshd-session", "text": LOG_TEXT}], **extra}


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.reply = reply()

    async def call(self, op, params=None):
        self.calls.append((op, params))
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent()
    monkeypatch.setattr(services_api, "get_agent", lambda: fake)
    return fake


def audit_rows():
    async def inner():
        async with sessionmaker()() as db:
            return list((await db.execute(select(AuditLog).where(AuditLog.action == "journal.logs.read"))).scalars())
    try:
        return asyncio.run(inner())
    finally:
        asyncio.run(dispose_db())


def test_anonymous_gets_401(client, agent):
    assert client.get(URL).status_code == 401 and agent.calls == []


def test_viewer_gets_403(client, agent):
    async def seed():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    asyncio.run(seed())
    asyncio.run(dispose_db())
    assert client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF).status_code == 200
    assert client.get(URL).status_code == 403 and agent.calls == []


def test_admin_reads_logs_and_access_is_audited_without_content(client, agent):
    login(client)
    r = client.get(f"{URL}?lines=50&since_seconds=3600")
    assert r.status_code == 200 and r.json()["entries"][0]["text"] == LOG_TEXT
    assert agent.calls == [("journal.unit_logs", {"unit": "ssh.service", "lines": 50, "since_seconds": 3600})]
    [entry] = audit_rows()
    assert (entry.actor, entry.target, entry.success) == ("pedro", "ssh.service", True)
    assert json.loads(entry.detail) == {"lines": 50, "since_seconds": 3600, "returned": 1, "truncated": False}
    assert LOG_TEXT not in (entry.detail or "")


def test_extra_fields_are_dropped(client, agent):
    agent.reply = reply([{"ts": 1.0, "priority": 3, "pid": 1, "ident": "x", "text": "ok", "_CMDLINE": SECRET}],
                        raw=SECRET)
    login(client)
    body = client.get(URL).text
    assert SECRET not in body and '"text":"ok"' in body


def test_invalid_reply_is_502_and_audited(client, agent):
    agent.reply = reply([{"ts": 1.0, "text": "x" * 2001}])
    login(client)
    assert client.get(URL).status_code == 502
    [entry] = audit_rows()
    assert entry.success is True and json.loads(entry.detail)["returned"] == 0


@pytest.mark.parametrize("code,http", [
    ("journal_unavailable", 503), ("journal_timeout", 503), ("journal_busy", 503), ("unavailable", 503),
    ("timeout", 503), ("invalid_params", 422), ("journal_bad_response", 502), ("journal_error", 502),
])
def test_error_mapping_and_failed_reads_are_audited(client, agent, code, http):
    agent.reply = AgentError(code, "falhou")
    login(client)
    assert client.get(URL).status_code == http
    [entry] = audit_rows()
    assert entry.success is False and json.loads(entry.detail)["reason"] == code


@pytest.mark.parametrize("url", [
    "/api/services/-rf.service/logs", "/api/services/x.mount/logs", "/api/services/a%20b.service/logs",
    f"{URL}?lines=0", f"{URL}?lines=501", f"{URL}?since_seconds=-1", f"{URL}?since_seconds=604801",
    f"{URL}?lines=abc",
])
def test_validation_never_reaches_agent(client, agent, url):
    login(client)
    assert client.get(url).status_code == 422 and agent.calls == []


def test_path_traversal_never_reaches_agent(client, agent):
    login(client)
    assert client.get("/api/services/..%2f..%2fauth%2fme/logs").status_code in (404, 422)
    assert agent.calls == []


def test_rate_limited(client, agent):
    login(client)
    codes = [client.get(URL).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429
