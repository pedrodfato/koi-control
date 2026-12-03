"""Guardas de deploy do leitor do journal: quem recebe qual grupo e o endurecimento da unit."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
AGENT = "deployment/systemd/koi-agent.service"
DOCKER_READER = "deployment/systemd/koi-docker-reader.service"
JOURNAL_READER = "deployment/systemd/koi-journal-reader.service"


def text(rel):
    return (ROOT / rel).read_text()


def groups(rel):
    out = set()
    for line in text(rel).splitlines():
        if line.startswith(("SupplementaryGroups=", "Group=")):
            out.update(line.split("=", 1)[1].split())
    return out


def directive(rel, key):
    return [line.split("=", 1)[1] for line in text(rel).splitlines() if line.startswith(f"{key}=")]


def test_only_the_journal_reader_gets_systemd_journal():
    assert "systemd-journal" in groups(JOURNAL_READER)
    for rel in (AGENT, DOCKER_READER):
        assert not {"systemd-journal", "adm"} & groups(rel), rel
    assert not {"docker", "adm"} & groups(JOURNAL_READER)


def test_agent_reaches_both_readers_through_their_socket_groups():
    assert {"koi-reader", "koi-jreader"} <= groups(AGENT)
    assert "Environment=KOI_AGENT_JOURNAL_READER_SOCKET=/run/koi-journal/reader.sock" in text(AGENT)


def test_journal_reader_identity_and_socket():
    assert directive(JOURNAL_READER, "User") == ["koi-journalro"]
    assert directive(JOURNAL_READER, "Group") == ["koi-jreader"]
    assert directive(JOURNAL_READER, "RuntimeDirectory") == ["koi-journal"]
    assert directive(JOURNAL_READER, "ReadWritePaths") == ["/run/koi-journal"]
    env = "\n".join(directive(JOURNAL_READER, "Environment"))
    assert "KOI_JOURNAL_READER_ALLOWED_USERS=koi-agent" in env
    assert "KOI_JOURNAL_READER_SOCKET_GROUP=koi-jreader" in env
    assert directive(JOURNAL_READER, "Description") == ["koi-control journal reader (journal somente leitura, operações tipadas)"]


@pytest.mark.parametrize("key,value", [
    ("CapabilityBoundingSet", ""), ("AmbientCapabilities", ""), ("NoNewPrivileges", "yes"),
    ("ProtectSystem", "strict"), ("ProtectHome", "yes"), ("PrivateTmp", "yes"), ("PrivateDevices", "yes"),
    ("RestrictAddressFamilies", "AF_UNIX"), ("IPAddressDeny", "any"), ("MemoryDenyWriteExecute", "yes"),
    ("RestrictSUIDSGID", "yes"), ("SystemCallArchitectures", "native"), ("MemoryMax", "128M"),
])
def test_journal_reader_hardening_matches_docker_reader(key, value):
    assert directive(JOURNAL_READER, key) == [value]
    assert directive(DOCKER_READER, key) == [value]


def test_syscall_filters_match_docker_reader():
    assert directive(JOURNAL_READER, "SystemCallFilter") == directive(DOCKER_READER, "SystemCallFilter")
    assert not re.search(r"^PrivateUsers=", text(JOURNAL_READER), re.M)


def test_compose_never_mounts_journal_or_reader_dir():
    code = "\n".join(l.split("#", 1)[0] for l in text("deployment/compose.yaml").splitlines())
    assert "/run/koi-journal" not in code and "/var/log/journal" not in code


@pytest.mark.parametrize("script", ["precheck-journal-module.sh", "rollback-journal-module.sh", "rollback.sh",
                                    "fingerprint.sh"])
def test_scripts_are_valid_bash(script):
    subprocess.run(["bash", "-n", str(ROOT / "deployment/scripts" / script)], check=True)


def test_fingerprint_watches_journal_groups():
    fp = text("deployment/scripts/fingerprint.sh")
    assert "getent group systemd-journal" in fp and "getent group adm" in fp
