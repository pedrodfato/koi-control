"""Guardas de deploy do leitor do Hermes: só a pasta de logs, só leitura, sem grupos extras."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNIT = "deployment/systemd/koi-hermes-reader.service"
AGENT = "deployment/systemd/koi-agent.service"


def text(rel):
    return (ROOT / rel).read_text()


def directive(rel, key):
    return [line.split("=", 1)[1] for line in text(rel).splitlines() if line.startswith(f"{key}=")]


def test_reader_sees_only_hermes_logs_read_only():
    assert directive(UNIT, "BindReadOnlyPaths") == ["/home/pedro/.hermes/logs:/run/koi-hermes-logs"]
    assert directive(UNIT, "ProtectHome") == ["yes"]
    assert not directive(UNIT, "BindPaths")  # nada com escrita
    assert directive(UNIT, "ReadWritePaths") == ["/run/koi-hermes"]


def test_reader_has_no_extra_groups_and_agent_never_reads_hermes_files():
    assert directive(UNIT, "SupplementaryGroups") == []
    assert (directive(UNIT, "User"), directive(UNIT, "Group")) == (["koi-hermesro"], ["koi-hreader"])
    agent_groups = directive(AGENT, "SupplementaryGroups")[0].split()
    assert "koi-hreader" in agent_groups and not {"docker", "systemd-journal", "adm"} & set(agent_groups)
    assert "/home/pedro/.hermes" not in text(AGENT)


@pytest.mark.parametrize("key,value", [
    ("CapabilityBoundingSet", ""), ("NoNewPrivileges", "yes"), ("ProtectSystem", "strict"),
    ("RestrictAddressFamilies", "AF_UNIX"), ("IPAddressDeny", "any"), ("MemoryMax", "128M"),
])
def test_hardening(key, value):
    assert directive(UNIT, key) == [value]


def test_identity_env():
    env = "\n".join(directive(UNIT, "Environment"))
    assert "KOI_HERMES_READER_ALLOWED_USERS=koi-agent" in env and "KOI_HERMES_READER_LOGS_DIR=/run/koi-hermes-logs" in env
    assert "Environment=KOI_AGENT_HERMES_READER_SOCKET=/run/koi-hermes/reader.sock" in text(AGENT)


def test_compose_never_mounts_reader_dirs():
    code = "\n".join(l.split("#", 1)[0] for l in text("deployment/compose.yaml").splitlines())
    assert "/run/koi-hermes" not in code and ".hermes" not in code


@pytest.mark.parametrize("script", ["precheck-hermes-module.sh", "rollback-hermes-module.sh", "rollback.sh"])
def test_scripts_are_valid_bash(script):
    subprocess.run(["bash", "-n", str(ROOT / "deployment/scripts" / script)], check=True)


def test_only_hermes_reader_reads_hermes_logs():
    pattern = re.compile(r"koi-hermes-logs|\.hermes/logs")
    offenders = []
    for area in ("host-agent/koi_agent", "host-agent/koi_docker_reader", "host-agent/koi_journal_reader", "backend/app"):
        for p in (ROOT / area).rglob("*.py"):
            if "__pycache__" not in p.parts and pattern.search(p.read_text()):
                offenders.append(str(p.relative_to(ROOT)))
    assert offenders == []
