import pytest
from koi_shared.validators import ContainerRef, Pid, SystemdUnit
from pydantic import TypeAdapter, ValidationError

unit = TypeAdapter(SystemdUnit)
container = TypeAdapter(ContainerRef)
pid = TypeAdapter(Pid)


@pytest.mark.parametrize("value", ["nginx.service", "getty@tty1.service", "systemd-journald.socket", "apt-daily.timer"])
def test_unit_ok(value):
    assert unit.validate_python(value) == value


@pytest.mark.parametrize(
    "value",
    ["nginx", "-H.service", "nginx.service; reboot", "../x.service", "a b.service", "x\\y.service", "$(id).service"],
)
def test_unit_rejected(value):
    with pytest.raises(ValidationError):
        unit.validate_python(value)


@pytest.mark.parametrize("value", ["hermes", "3f2a1b", "my_app.1"])
def test_container_ok(value):
    assert container.validate_python(value) == value


@pytest.mark.parametrize("value", ["-f", "a;b", "a/b", "", "a" * 200, "`id`"])
def test_container_rejected(value):
    with pytest.raises(ValidationError):
        container.validate_python(value)


@pytest.mark.parametrize("value", [0, 1, -5, 10**9, "1; kill"])
def test_pid_rejected(value):
    with pytest.raises(ValidationError):
        pid.validate_python(value)
