"""Regras de alerta: janela, histerese e observação de cada fonte."""

import pytest

from app.services.alert_rules import Context, Tracker, build_rules

RULES = {r.id: r for r in build_rules(hermes_container="hermes", container_exclude={"ignorado"})}


def ctx(now=1000.0, system=None, agent_ok=True, docker=None, services=None, highlights=(), auth=None):
    return Context(now=now, system=system, agent_ok=agent_ok, docker=docker, services=services,
                   highlights=set(highlights), auth=auth)


def system(cpu=10.0, mem=40.0, disk=50.0):
    return {"cpu": {"percent": cpu}, "memory": {"percent": mem, "used": 1, "total": 2},
            "disks": [{"mountpoint": "/", "percent": disk, "used": 1, "total": 2}, {"mountpoint": "/boot", "percent": 99.0}]}


def container(name, running=True, policy="unless-stopped", restarts=0):
    return {"name": name, "running": running, "state": "running" if running else "exited",
            "restart_policy": policy, "restart_count": restarts}


def svc(unit, active="active", load="loaded"):
    return {"unit": unit, "active": active, "load": load, "result": "exit-code" if active == "failed" else "success"}


def obs(rule_id, c):
    out = RULES[rule_id].observe(c)
    return None if out is None else {o.asset: o for o in out}


# ---------- Tracker ----------

def test_tracker_needs_sustained_condition_to_fire():
    t = Tracker()
    assert t.update(0, True, False, fire_after=300, clear_after=300) is None
    assert t.update(290, True, False, 300, 300) is None
    assert t.update(300, True, False, 300, 300) == "fire" and t.firing


def test_tracker_resets_window_when_condition_breaks():
    t = Tracker()
    t.update(0, True, False, 300, 300)
    t.update(200, False, False, 300, 300)   # uma amostra boa no meio zera a janela
    assert t.update(400, True, False, 300, 300) is None
    assert t.update(700, True, False, 300, 300) == "fire"


def test_tracker_hysteresis_dead_zone_keeps_state():
    t = Tracker(firing=True)
    assert t.update(0, False, False, 300, 300) is None      # entre 80 e 90%: nada muda
    assert t.update(1000, False, False, 300, 300) is None and t.firing
    assert t.update(1000, False, True, 300, 300) is None
    assert t.update(1300, False, True, 300, 300) == "clear" and not t.firing


def test_tracker_zero_windows_are_immediate():
    t = Tracker()
    assert t.update(5, True, False, 0, 0) == "fire"
    assert t.update(6, False, True, 0, 0) == "clear"


# ---------- sistema ----------

@pytest.mark.parametrize("rule_id,field,fire,dead,clear", [
    ("cpu_high", "cpu", 95.0, 85.0, 70.0),
    ("memory_high", "mem", 95.0, 87.0, 80.0),
    ("disk_high", "disk", 95.0, 87.0, 80.0),
])
def test_system_thresholds(rule_id, field, fire, dead, clear):
    def one(value):
        [o] = obs(rule_id, ctx(system=system(**{field: value}))).values()
        return o.fire, o.clear
    assert one(fire) == (True, False)
    assert one(dead) == (False, False)
    assert one(clear) == (False, True)


def test_disk_rule_watches_only_root():
    assert set(obs("disk_high", ctx(system=system(disk=10.0)))) == {"/"}


def test_system_rules_skip_without_snapshot():
    for rule_id in ("cpu_high", "memory_high", "disk_high"):
        assert obs(rule_id, ctx(system=None)) is None


def test_system_rule_windows_and_severity():
    assert (RULES["cpu_high"].fire_after, RULES["cpu_high"].clear_after, RULES["cpu_high"].severity) == (300, 300, "warning")
    assert RULES["disk_high"].severity == "critical" and RULES["disk_high"].clear_after == 60


# ---------- agent ----------

def test_agent_down_always_observes():
    [o] = obs("agent_down", ctx(agent_ok=False)).values()
    assert o.asset == "koi-agent" and o.fire and not o.clear
    [o] = obs("agent_down", ctx(agent_ok=True)).values()
    assert o.clear and not o.fire


# ---------- docker ----------

def test_container_down_only_for_always_on_policies():
    c = ctx(docker=[container("web", running=False), container("job", running=False, policy="no"),
                    container("hermes", running=False), container("ignorado", running=False),
                    container("db", running=True, policy="always")])
    out = obs("container_down", c)
    assert set(out) == {"web", "db"}
    assert out["web"].fire and out["db"].clear


def test_container_rules_skip_when_docker_unavailable():
    for rule_id in ("container_down", "container_restarting", "hermes_offline"):
        assert obs(rule_id, ctx(docker=None)) is None


def test_hermes_offline_when_stopped_or_missing():
    assert obs("hermes_offline", ctx(docker=[container("hermes", running=False)]))["hermes"].fire
    assert obs("hermes_offline", ctx(docker=[container("web")]))["hermes"].fire
    assert obs("hermes_offline", ctx(docker=[container("hermes")]))["hermes"].clear


def test_container_restarting_counts_within_window():
    rules = {r.id: r for r in build_rules(hermes_container="hermes", container_exclude=set())}
    rule = rules["container_restarting"]

    def at(now, restarts):
        [o] = rule.observe(ctx(now=now, docker=[container("web", restarts=restarts)]))
        return o

    assert at(0, 5).clear                 # primeira leitura: base
    assert not at(60, 7).fire             # 2 reinícios
    o = at(120, 8)
    assert o.fire and o.evidence["restarts_in_window"] == 3
    assert not at(500, 8).clear           # ainda dentro dos 10 min
    assert at(800, 8).clear               # 10 min sem reinício


# ---------- serviços ----------

def test_service_failed_severity_depends_on_highlight():
    c = ctx(services=[svc("app.service", "failed"), svc("ssh.service", "failed"), svc("ok.service")],
            highlights={"ssh.service"})
    out = obs("service_failed", c)
    assert out["app.service"].fire and out["app.service"].severity == "high"
    assert out["ssh.service"].severity == "critical" and out["ok.service"].clear


def test_service_failed_ignores_not_loaded_units():
    assert "x.service" not in obs("service_failed", ctx(services=[svc("x.service", "inactive", "not-loaded")]))


def test_ssh_unavailable():
    down = ctx(services=[svc("ssh.socket", "inactive"), svc("ssh.service", "inactive")])
    assert obs("ssh_unavailable", down)["ssh"].fire
    up = ctx(services=[svc("ssh.socket", "active"), svc("ssh.service", "inactive")])
    assert obs("ssh_unavailable", up)["ssh"].clear
    assert obs("ssh_unavailable", ctx(services=[svc("cron.service")])) == {}
    assert obs("ssh_unavailable", ctx(services=None)) is None


def test_every_rule_has_category_and_title():
    cats = {"infrastructure", "docker", "services", "security", "hermes", "system"}
    for r in RULES.values():
        assert r.category in cats and r.title and r.severity in {"info", "warning", "high", "critical"}


# ---------- limites configuráveis ----------

from app.services.alert_rules import DEFAULTS, validate_update  # noqa: E402


def test_overrides_change_thresholds_and_limits_text():
    rules = {r.id: r for r in build_rules(overrides={"cpu_high": {"fire_at": 70, "clear_at": 60, "fire_after": 120},
                                                       "agent_down": {"enabled": False}})}
    cpu = rules["cpu_high"]
    assert cpu.fire_after == 120 and "> 70%" in cpu.limits and "2 min" in cpu.limits
    [o] = cpu.observe(ctx(system=system(cpu=75.0)))
    assert o.fire
    assert rules["agent_down"].enabled is False and rules["memory_high"].enabled is True


def test_restart_and_auth_thresholds_are_configurable():
    rules = {r.id: r for r in build_rules(overrides={"container_restarting": {"threshold": 1},
                                                       "auth_failures": {"threshold": 2, "window": 300}})}
    rules["container_restarting"].observe(ctx(now=0, docker=[container("web", restarts=0)]))
    [o] = rules["container_restarting"].observe(ctx(now=10, docker=[container("web", restarts=1)]))
    assert o.fire
    [a] = rules["auth_failures"].observe(ctx(auth={"100.64.0.9": {"count": 2, "reasons": {}, "distinct_usernames": 1}}))
    assert a.fire and a.evidence["window_seconds"] == 300


@pytest.mark.parametrize("rule_id,update", [
    ("cpu_high", {"fire_at": 50}),                       # fechamento 80 >= disparo 50
    ("cpu_high", {"fire_at": 0}),
    ("cpu_high", {"fire_at": 101}),
    ("cpu_high", {"fire_after": 3601}),
    ("cpu_high", {"fire_after": 1.5}),
    ("cpu_high", {"fire_after": True}),
    ("cpu_high", {"threshold": 3}),                      # campo de outra regra
    ("cpu_high", {"enabled": "sim"}),
    ("auth_failures", {"window": 30}),
    ("service_failed", {"fire_after": 10}),
    ("nao_existe", {"enabled": False}),
])
def test_validate_update_rejects(rule_id, update):
    current = DEFAULTS.get(rule_id, {})
    with pytest.raises(ValueError):
        validate_update(rule_id, current, update)


def test_validate_update_accepts_and_merges():
    out = validate_update("cpu_high", DEFAULTS["cpu_high"], {"fire_at": 95, "clear_at": 70, "enabled": False})
    assert out == {"enabled": False, "fire_at": 95.0, "clear_at": 70.0, "fire_after": 300, "clear_after": 300}


# ---------- falhas de login no koi-control ----------

def test_auth_failures_rule():
    out = obs("auth_failures", ctx(auth={
        "100.64.0.7": {"count": 6, "reasons": {"bad_credentials": 6}, "distinct_usernames": 3},
        "100.64.0.8": {"count": 1, "reasons": {"bad_credentials": 1}, "distinct_usernames": 1}}))
    assert out["100.64.0.7"].fire and not out["100.64.0.8"].fire
    ev = out["100.64.0.7"].evidence
    assert ev == {"ip": "100.64.0.7", "failures": 6, "window_seconds": 600,
                  "reasons": {"bad_credentials": 6}, "distinct_usernames": 3}
    assert RULES["auth_failures"].security == {"source": "koi-control", "type": "auth_failures"}
    assert obs("auth_failures", ctx(auth=None)) is None


# ---------- SSH ----------

def test_ssh_rules():
    data = {"by_ip": {"45.12.0.9": {"failures": 12, "invalid_users": 6, "sample": ["admin", "oracle"]},
                      "1.1.1.1": {"failures": 1, "invalid_users": 0}},
            "new_logins": {"179.90.217.136": {"user": "pedro", "method": "publickey", "ts": 1.0}}}
    bf = obs("ssh_bruteforce", ctx())
    assert bf is None
    bf = obs("ssh_bruteforce", Context(now=0, system=None, agent_ok=True, docker=None, services=None, ssh=data))
    assert bf["45.12.0.9"].fire and not bf["1.1.1.1"].fire and RULES["ssh_bruteforce"].severity == "high"
    inv = obs("ssh_invalid_users", Context(now=0, system=None, agent_ok=True, docker=None, services=None, ssh=data))
    assert inv["45.12.0.9"].fire and inv["1.1.1.1"].clear and inv["45.12.0.9"].evidence["sample"] == ["admin", "oracle"]
    new = obs("ssh_new_ip_login", Context(now=0, system=None, agent_ok=True, docker=None, services=None, ssh=data))
    assert new["179.90.217.136"].fire and not new["179.90.217.136"].clear
    for rid in ("ssh_bruteforce", "ssh_invalid_users", "ssh_new_ip_login"):
        assert RULES[rid].category == "security" and RULES[rid].security["source"] == "ssh"
