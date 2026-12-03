"""Coletor de serviços: argv fixo do systemctl, parsing e texto hostil."""

import json
import shutil
import subprocess

import pytest
from koi_shared import OPS

from koi_agent.collectors import services
from koi_agent.collectors.services import (
    EXTRA_UNITS,
    FIELDS,
    MAX_SERVICES,
    PROPS,
    SYSTEMCTL,
    ServiceCollector,
    parse_show,
    run_systemctl,
)
from koi_agent.operations.registry import OpError, Registry

SHOW_ARGV = [SYSTEMCTL, "show", "--all", "--timestamp=unix", "--no-pager", "-p", ",".join(PROPS), "--",
             "*.service", *EXTRA_UNITS]
FILES_ARGV = [SYSTEMCTL, "list-unit-files", "--type=service", "--no-pager", "-o", "json"]


def block(unit="ssh.service", **over):
    props = {"Id": unit, "Description": "OpenBSD Secure Shell server", "LoadState": "loaded",
             "ActiveState": "active", "SubState": "running", "UnitFileState": "disabled", "MainPID": "21375",
             "ExecMainCode": "0", "ExecMainStatus": "0", "Result": "success", "NRestarts": "0",
             "ActiveEnterTimestamp": "@1796130487", "InactiveEnterTimestamp": "", "TriggeredBy": "ssh.socket"}
    props.update(over)
    return "\n".join(f"{k}={v}" for k, v in props.items() if v is not None)


class FakeSystemctl:
    def __init__(self, blocks=None, files=None):
        self.blocks = blocks if blocks is not None else [block()]
        self.files = files if files is not None else [{"unit_file": "ssh.service", "state": "disabled", "preset": "enabled"}]
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv == SHOW_ARGV:
            return "\n\n".join(self.blocks) + "\n"
        if argv == FILES_ARGV:
            return json.dumps(self.files)
        raise AssertionError(f"argv inesperado: {argv}")


def collect(fake=None):
    fake = fake or FakeSystemctl()
    return ServiceCollector(run=fake).list(), fake


def by_unit(result, unit):
    return next(s for s in result["services"] if s["unit"] == unit)


def test_only_the_two_fixed_commands_are_run():
    _, fake = collect()
    assert fake.calls == [SHOW_ARGV, FILES_ARGV]


def test_row_fields_and_types():
    result, _ = collect()
    row = by_unit(result, "ssh.service")
    assert set(row) == set(FIELDS)
    assert row == {"unit": "ssh.service", "description": "OpenBSD Secure Shell server", "load": "loaded",
                   "active": "active", "sub": "running", "enabled": "disabled", "main_pid": 21375,
                   "exit_code": None, "exit_status": 0, "result": "success", "restarts": 0,
                   "active_since": 1796130487.0, "inactive_since": None, "triggered_by": ["ssh.socket"]}


def test_failed_service_exit_code_and_restarts():
    fake = FakeSystemctl([block("app.service", ActiveState="failed", SubState="failed", MainPID="0",
                                ExecMainCode="1", ExecMainStatus="203", Result="exit-code", NRestarts="5",
                                InactiveEnterTimestamp="@1796200000", TriggeredBy="")])
    row = by_unit(collect(fake)[0], "app.service")
    assert (row["active"], row["main_pid"], row["exit_code"], row["exit_status"], row["result"], row["restarts"]) == \
        ("failed", None, "exited", 203, "exit-code", 5)
    assert row["inactive_since"] == 1796200000.0 and row["triggered_by"] == []


def test_socket_without_service_properties():
    fake = FakeSystemctl([block("ssh.socket", MainPID=None, ExecMainCode=None, ExecMainStatus=None,
                                NRestarts=None, TriggeredBy="", UnitFileState="enabled")])
    row = by_unit(collect(fake)[0], "ssh.socket")
    assert row["restarts"] is None and row["main_pid"] is None and row["exit_status"] is None


def test_not_found_units_are_dropped():
    fake = FakeSystemctl([block(), block("docker.socket", LoadState="not-found", ActiveState="inactive")])
    assert [s["unit"] for s in collect(fake)[0]["services"]] == ["ssh.service"]


def test_unit_files_not_loaded_are_listed_and_templates_skipped():
    fake = FakeSystemctl(files=[{"unit_file": "ssh.service", "state": "disabled", "preset": None},
                                {"unit_file": "old.service", "state": "disabled", "preset": None},
                                {"unit_file": "getty@.service", "state": "enabled", "preset": None}])
    result, _ = collect(fake)
    assert [s["unit"] for s in result["services"]] == ["old.service", "ssh.service"]
    old = by_unit(result, "old.service")
    assert (old["load"], old["active"], old["sub"], old["enabled"]) == ("not-loaded", "inactive", "dead", "disabled")
    assert set(old) == set(FIELDS)


def test_loaded_unit_without_unit_file_state_uses_unit_file():
    fake = FakeSystemctl([block(UnitFileState="")], files=[{"unit_file": "ssh.service", "state": "enabled"}])
    assert by_unit(collect(fake)[0], "ssh.service")["enabled"] == "enabled"


def test_hostile_description_is_cleaned():
    fake = FakeSystemctl([block(Description="\x1b[31mvermelho\x1b[0m\x07" + "a" * 200)])
    desc = by_unit(collect(fake)[0], "ssh.service")["description"]
    assert desc == "vermelho" + "a" * 120 and len(desc) == 128


def test_invalid_unit_names_are_dropped():
    fake = FakeSystemctl([block("-rf.service"), block("../etc.service"), block("x.mount"),
                          block("ok.service", TriggeredBy="ssh.socket -evil.socket a/b.socket")],
                         files=[{"unit_file": "../x.service", "state": "enabled"}])
    result, _ = collect(fake)
    assert [s["unit"] for s in result["services"]] == ["ok.service"]
    assert result["services"][0]["triggered_by"] == ["ssh.socket"]


def test_alphabetical_order_ignores_case():
    fake = FakeSystemctl([block("NetworkManager.service"), block("accounts.service"), block("zz.service")], files=[])
    assert [s["unit"] for s in collect(fake)[0]["services"]] == ["accounts.service", "NetworkManager.service", "zz.service"]


def test_cap_and_truncated():
    fake = FakeSystemctl([block(f"s{i:04d}.service") for i in range(MAX_SERVICES + 1)], files=[])
    result, _ = collect(fake)
    assert result["truncated"] is True and len(result["services"]) == MAX_SERVICES


def test_parse_show_ignores_lines_without_equals_and_keeps_equals_in_values():
    rows = parse_show("Id=a.service\nDescription=x=y\nlixo\n\nId=b.service\n")
    assert rows == [{"Id": "a.service", "Description": "x=y"}, {"Id": "b.service"}]


def test_invalid_json_from_unit_files_is_an_error():
    class Broken(FakeSystemctl):
        def __call__(self, argv):
            return "não é json" if argv == FILES_ARGV else super().__call__(argv)

    with pytest.raises(OpError) as exc:
        ServiceCollector(run=Broken()).list()
    assert exc.value.code == "systemd_unavailable"


# ---------- run_systemctl: como o processo é criado ----------

def test_run_systemctl_uses_clean_env_no_shell_and_timeout(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return subprocess.CompletedProcess(argv, 0, stdout=b"Id=a.service\n", stderr=b"")

    monkeypatch.setattr(services.subprocess, "run", fake_run)
    assert run_systemctl(FILES_ARGV) == "Id=a.service\n"
    kw = seen["kwargs"]
    assert kw.get("shell", False) is False and kw["timeout"] == services.TIMEOUT
    assert kw["stdin"] is subprocess.DEVNULL and kw["check"] is False
    assert kw["env"] == {"LANG": "C", "LC_ALL": "C", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": ""}


@pytest.mark.parametrize("behavior", ["missing", "timeout", "rc", "huge"])
def test_run_systemctl_failures(monkeypatch, behavior):
    def fake_run(argv, **kwargs):
        if behavior == "missing":
            raise FileNotFoundError(argv[0])
        if behavior == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if behavior == "rc":
            return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"Failed to connect to bus")
        return subprocess.CompletedProcess(argv, 0, stdout=b"x" * (services.MAX_OUTPUT + 1), stderr=b"")

    monkeypatch.setattr(services.subprocess, "run", fake_run)
    with pytest.raises(OpError) as exc:
        run_systemctl(FILES_ARGV)
    assert exc.value.code == "systemd_unavailable"


# ---------- contrato e sistema real ----------

def test_contract_entry_is_read_only_viewer_agent():
    spec = OPS["services.list"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "viewer", "agent")


def test_registry_rejects_params():
    with pytest.raises(OpError) as exc:
        Registry("/nonexistent/reader.sock").resolve("services.list", {"unit": "ssh.service"})
    assert exc.value.code == "invalid_params"


@pytest.mark.skipif(not shutil.which("systemctl") or SYSTEMCTL != shutil.which("systemctl"), reason="sem systemctl")
def test_real_systemctl():
    result = ServiceCollector().list()
    assert result["services"] and all(set(s) == set(FIELDS) for s in result["services"])
    assert any(s["active"] == "active" for s in result["services"])
