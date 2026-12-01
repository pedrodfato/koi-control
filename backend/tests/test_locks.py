"""Garante que os locks de deploy cobrem as dependências declaradas nos pyproject."""

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOCAL_PACKAGES = {"koi-shared", "koi-api", "koi-agent"}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared(*pyprojects: str) -> set[str]:
    names = set()
    for rel in pyprojects:
        deps = tomllib.loads((ROOT / rel).read_text())["project"]["dependencies"]
        for dep in deps:
            names.add(_norm(re.match(r"[A-Za-z0-9_.-]+", dep).group(0)))
    return names - LOCAL_PACKAGES


def _locked(rel: str) -> dict[str, list[str]]:
    text = (ROOT / rel).read_text()
    entries = {}
    for block in re.split(r"\n(?=[a-z])", text):
        m = re.match(r"([A-Za-z0-9_.-]+)==\S+", block)
        if m:
            entries[_norm(m.group(1))] = re.findall(r"--hash=sha256:[0-9a-f]{64}", block)
    return entries


@pytest.mark.parametrize(
    "lock,pyprojects",
    [
        ("deployment/requirements/api.lock", ["backend/pyproject.toml", "shared/pyproject.toml"]),
        ("deployment/requirements/agent.lock", ["host-agent/pyproject.toml", "shared/pyproject.toml"]),
    ],
)
def test_lock_covers_pyproject(lock, pyprojects):
    locked = _locked(lock)
    missing = _declared(*pyprojects) - set(locked)
    assert not missing, f"{lock} não tem: {sorted(missing)} (rode deployment/requirements/lock.sh)"
    assert "setuptools" in locked, "setuptools precisa estar travado (build sem isolamento)"
    assert not LOCAL_PACKAGES & set(locked), "pacote local nunca pode vir do PyPI"
    unhashed = [name for name, hashes in locked.items() if not hashes]
    assert not unhashed, f"sem hash: {unhashed}"
