"""Monta as respostas campo a campo a partir de uma allowlist.

Nada do JSON do Docker é repassado inteiro. Em especial, NUNCA saem: Config.Env,
Config.Cmd/Entrypoint/Args, labels fora da lista, caminhos do host das montagens,
HostConfig.Binds, saída dos healthchecks. Tipos inesperados viram valores
neutros em vez de derrubar a operação.
"""

from typing import Any

LABEL_ALLOWLIST = frozenset({
    "com.docker.compose.project",
    "com.docker.compose.service",
    "io.koi-control.project",
    "io.koi-control.component",
})


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _s(value: Any, limit: int = 256) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _i(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def container(inspect: Any) -> dict:
    c = _d(inspect)
    cfg, state, host = _d(c.get("Config")), _d(c.get("State")), _d(c.get("HostConfig"))
    health = _d(state.get("Health"))
    labels = _d(cfg.get("Labels"))
    net = _d(c.get("NetworkSettings"))

    ports = []
    for key, bindings in _d(net.get("Ports")).items():
        if not isinstance(key, str) or not isinstance(bindings, list):
            continue
        port, _, proto = key.partition("/")
        for b in bindings:
            b = _d(b)
            ports.append({
                "container_port": _s(port, 8), "protocol": _s(proto, 8) or "tcp",
                "host_ip": _s(b.get("HostIp"), 64), "host_port": _s(b.get("HostPort"), 8),
            })

    mounts = []
    for m in c.get("Mounts") if isinstance(c.get("Mounts"), list) else []:
        m = _d(m)
        mounts.append({
            "type": _s(m.get("Type"), 16),
            "destination": _s(m.get("Destination"), 256),
            "rw": bool(m.get("RW")),
            # só volumes nomeados têm nome; caminho do host (Source) nunca sai
            "name": _s(m.get("Name"), 128) if m.get("Type") == "volume" else None,
        })

    restart = _d(host.get("RestartPolicy"))
    name = _s(c.get("Name"), 130) or ""
    return {
        "id": _s(c.get("Id"), 64),
        "name": name.lstrip("/"),
        "image": _s(cfg.get("Image"), 256),
        "image_id": _s(c.get("Image"), 80),
        "created": _s(c.get("Created"), 40),
        "state": _s(state.get("Status"), 16),
        "running": bool(state.get("Running")),
        "exit_code": _i(state.get("ExitCode")),
        "started_at": _s(state.get("StartedAt"), 40),
        "finished_at": _s(state.get("FinishedAt"), 40),
        "restart_count": _i(c.get("RestartCount")) or 0,
        "restart_policy": _s(restart.get("Name"), 32),
        "health": _s(health.get("Status"), 16) or "-",
        "health_failing_streak": _i(health.get("FailingStreak")),
        "tty": bool(cfg.get("Tty")),
        "ports": ports,
        "networks": sorted(k for k in _d(net.get("Networks")) if isinstance(k, str)),
        "mounts": mounts,
        "labels": {k: _s(v, 256) for k, v in labels.items() if k in LABEL_ALLOWLIST},
        "limits": {
            "memory": _i(host.get("Memory")),
            "nano_cpus": _i(host.get("NanoCpus")),
            "pids": _i(host.get("PidsLimit")),
        },
    }


def image(raw: Any) -> dict:
    i = _d(raw)
    tags = [t for t in (i.get("RepoTags") or []) if isinstance(t, str) and t != "<none>:<none>"]
    return {
        "id": _s(i.get("Id"), 80),
        "tags": tags[:20],
        "size": _i(i.get("Size")),
        "created": _i(i.get("Created")),
        "containers": _i(i.get("Containers")),
        "dangling": not tags,
    }


def info(version: Any, raw_info: Any) -> dict:
    v, i = _d(version), _d(raw_info)
    return {
        "version": _s(v.get("Version"), 32),
        "api_version": _s(v.get("ApiVersion"), 16),
        "os": _s(v.get("Os"), 32),
        "arch": _s(v.get("Arch"), 32),
        "containers": _i(i.get("Containers")),
        "running": _i(i.get("ContainersRunning")),
        "paused": _i(i.get("ContainersPaused")),
        "stopped": _i(i.get("ContainersStopped")),
        "images": _i(i.get("Images")),
        "storage_driver": _s(i.get("Driver"), 32),
        "cgroup_version": _s(i.get("CgroupVersion"), 8),
        "ncpu": _i(i.get("NCPU")),
        "mem_total": _i(i.get("MemTotal")),
    }
