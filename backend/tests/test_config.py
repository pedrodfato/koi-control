import os

import pytest
from pydantic import ValidationError

from app.core.config import Settings

SECRET = "s" * 48


@pytest.fixture
def clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("KOI_"):
            monkeypatch.delenv(key)


def _secret_file(tmp_path, mode=0o440, content=SECRET + "\n"):
    path = tmp_path / "koi_secret_key"
    path.write_text(content)
    path.chmod(mode)
    return path


def test_reads_secret_from_file(clean_env, tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_SECRET_KEY_FILE", str(_secret_file(tmp_path)))
    s = Settings(_env_file=None)
    assert s.secret_key.get_secret_value() == SECRET  # newline final removido


def test_prod_rejects_env_secret(clean_env, monkeypatch):
    monkeypatch.setenv("KOI_ENV", "prod")
    monkeypatch.setenv("KOI_SECRET_KEY", SECRET)
    with pytest.raises(ValidationError, match="KOI_SECRET_KEY_FILE"):
        Settings(_env_file=None)


def test_dev_accepts_env_secret(clean_env, monkeypatch):
    monkeypatch.setenv("KOI_ENV", "dev")
    monkeypatch.setenv("KOI_SECRET_KEY", SECRET)
    assert Settings(_env_file=None).secret_key.get_secret_value() == SECRET


def test_rejects_both_sources(clean_env, tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_ENV", "dev")
    monkeypatch.setenv("KOI_SECRET_KEY", SECRET)
    monkeypatch.setenv("KOI_SECRET_KEY_FILE", str(_secret_file(tmp_path)))
    with pytest.raises(ValidationError, match="não os dois"):
        Settings(_env_file=None)


@pytest.mark.parametrize("mode", [0o444, 0o644, 0o606, 0o401])
def test_rejects_world_accessible_file(clean_env, tmp_path, monkeypatch, mode):
    monkeypatch.setenv("KOI_SECRET_KEY_FILE", str(_secret_file(tmp_path, mode=mode)))
    with pytest.raises(ValidationError, match="outros usuários"):
        Settings(_env_file=None)


def test_rejects_short_secret(clean_env, tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_SECRET_KEY_FILE", str(_secret_file(tmp_path, content="curto")))
    with pytest.raises(ValidationError, match="32 caracteres"):
        Settings(_env_file=None)


def test_missing_file_fails(clean_env, tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_SECRET_KEY_FILE", str(tmp_path / "nao-existe"))
    with pytest.raises(ValidationError, match="não foi possível ler"):
        Settings(_env_file=None)


def test_prod_without_any_secret_fails(clean_env):
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_empty_secret_file_var_is_ignored(clean_env, monkeypatch):
    monkeypatch.setenv("KOI_ENV", "prod")
    monkeypatch.setenv("KOI_SECRET_KEY_FILE", "")
    monkeypatch.setenv("KOI_SECRET_KEY", SECRET)
    with pytest.raises(ValidationError, match="em produção o segredo deve vir de KOI_SECRET_KEY_FILE"):
        Settings(_env_file=None)


def test_pollers_run_by_default_and_tests_disable_them(monkeypatch):
    from app.core.config import Settings
    monkeypatch.delenv("KOI_RUN_POLLERS", raising=False)
    assert Settings(secret_key="x" * 40, env="dev").run_pollers is True
    monkeypatch.setenv("KOI_RUN_POLLERS", "false")
    assert Settings(secret_key="x" * 40, env="dev").run_pollers is False
