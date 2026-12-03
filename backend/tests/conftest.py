import asyncio
import os

import pytest

# testes nunca herdam configuração do ambiente (ex.: KOI_SECRET_KEY_FILE da imagem)
for _key in [k for k in os.environ if k.startswith("KOI_")]:
    del os.environ[_key]

os.environ.setdefault("KOI_SECRET_KEY", "test-secret-key-0123456789abcdef0123456789")
os.environ["KOI_ENV"] = "dev"
os.environ["KOI_COOKIE_SECURE"] = "false"  # o TestClient usa http://testserver
os.environ["KOI_ALLOWED_ORIGINS"] = "http://testserver"
os.environ["KOI_AGENT_SOCKET"] = "/nonexistent/agent.sock"
os.environ["KOI_LOGIN_MAX_FAILURES"] = "3"
os.environ["KOI_RUN_POLLERS"] = "false"  # ver Settings.run_pollers

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.ratelimit import limiter  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.database.models import User  # noqa: E402
from app.database.session import dispose_db, init_db, sessionmaker  # noqa: E402

PASSWORD = "correct-horse-battery"
CSRF = {"X-Koi-CSRF": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/koi.db")
    get_settings.cache_clear()
    limiter.reset()

    async def seed():
        await init_db()
        async with sessionmaker()() as db:
            db.add(User(username="pedro", password_hash=hash_password(PASSWORD), role="admin"))
            await db.commit()
        await dispose_db()

    asyncio.run(seed())

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c
    get_settings.cache_clear()


def login(client, password=PASSWORD):
    return client.post("/api/auth/login", json={"username": "pedro", "password": password}, headers=CSRF)
