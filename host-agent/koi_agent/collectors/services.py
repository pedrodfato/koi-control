"""Serviços systemd lidos com ``systemctl``. Somente leitura.

São só duas chamadas, com argumentos fixos neste arquivo: nenhum nome de unit ou
opção vem de fora, nada passa por shell, o ambiente é limpo e há timeout e teto de
saída. O systemd responde pelo D-Bus a qualquer usuário para leitura, então o agent
não precisa de privilégio. ``Description`` vem do arquivo da unit: dado hostil.
"""

import json
import re
import subprocess
import time
from collections.abc import Callable

from koi_shared.validators import SERVICE_UNIT_PATTERN

from koi_agent.collectors.processes import clean_text
from koi_agent.operations.registry import OpError

SYSTEMCTL = "/usr/bin/systemctl"
TIMEOUT = 5
MAX_OUTPUT = 2 << 20
MAX_SERVICES = 1000
MAX_DESCRIPTION = 128
# sockets que ativam serviços em destaque (ssh e docker usam ativação por socket)
EXTRA_UNITS = ("ssh.socket", "docker.socket")
PROPS = ["Id", "Description", "LoadState", "ActiveState", "SubState", "UnitFileState", "MainPID", "ExecMainCode",
         "ExecMainStatus", "Result", "NRestarts", "ActiveEnterTimestamp", "InactiveEnterTimestamp", "TriggeredBy"]
FIELDS = ("unit", "description", "load", "active", "sub", "enabled", "main_pid", "exit_code", "exit_status",
          "result", "restarts", "active_since", "inactive_since", "triggered_by")

# --all: sem ele o padrão só casa units ATIVAS; "--" impede que algo vire opção
SHOW_ARGV = [SYSTEMCTL, "show", "--all", "--timestamp=unix", "--no-pager", "-p", ",".join(PROPS), "--",
             "*.service", *EXTRA_UNITS]
FILES_ARGV = [SYSTEMCTL, "list-unit-files", "--type=service", "--no-pager", "-o", "json"]
_ENV = {"LANG": "C", "LC_ALL": "C", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": ""}

UNIT_RE = re.compile(SERVICE_UNIT_PATTERN)
_EXIT_CODES = {"1": "exited", "2": "killed", "3": "dumped"}


def _unavailable(detail: str) -> OpError:
    return OpError("systemd_unavailable", f"systemd indisponível: {detail}"[:200])


def run_systemctl(argv: list[str]) -> str:
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, env=_ENV, timeout=TIMEOUT,
                              check=False)
    except FileNotFoundError as exc:
        raise _unavailable("systemctl não encontrado") from exc
    except subprocess.TimeoutExpired as exc:
        raise _unavailable("systemctl excedeu o tempo limite") from exc
    if proc.returncode != 0:
        raise _unavailable(clean_text(proc.stderr.decode(errors="replace"), 160) or f"código {proc.returncode}")
    if len(proc.stdout) > MAX_OUTPUT:
        raise _unavailable("saída do systemctl acima do limite")
    return proc.stdout.decode(errors="replace")


def parse_show(text: str) -> list[dict[str, str]]:
    """Blocos ``Chave=valor`` separados por linha em branco (formato do ``systemctl show``)."""
    blocks, cur = [], {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        key, sep, value = line.partition("=")
        if sep:
            cur[key] = value
    if cur:
        blocks.append(cur)
    return blocks


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _ts(value: str | None) -> float | None:
    # --timestamp=unix: "@1796130487"; vazio = nunca aconteceu
    if not value or not value.startswith("@"):
        return None
    try:
        return float(value[1:])
    except ValueError:
        return None


def _state(value: str | None) -> str | None:
    return clean_text(value, 32)


def _row(props: dict[str, str], unit_files: dict[str, str]) -> dict | None:
    unit = props.get("Id", "")
    if not UNIT_RE.match(unit) or props.get("LoadState") == "not-found":
        return None
    pid = _int(props.get("MainPID"))
    return {
        "unit": unit,
        "description": clean_text(props.get("Description"), MAX_DESCRIPTION),
        "load": _state(props.get("LoadState")) or "unknown",
        "active": _state(props.get("ActiveState")) or "unknown",
        "sub": _state(props.get("SubState")) or "unknown",
        "enabled": _state(props.get("UnitFileState")) or unit_files.get(unit),
        "main_pid": pid or None,
        "exit_code": _EXIT_CODES.get(props.get("ExecMainCode", "")),
        "exit_status": _int(props.get("ExecMainStatus")),
        "result": _state(props.get("Result")),
        "restarts": _int(props.get("NRestarts")),
        "active_since": _ts(props.get("ActiveEnterTimestamp")),
        "inactive_since": _ts(props.get("InactiveEnterTimestamp")),
        "triggered_by": [u for u in props.get("TriggeredBy", "").split() if UNIT_RE.match(u)],
    }


def _not_loaded(unit: str, state: str | None) -> dict:
    return {"unit": unit, "description": None, "load": "not-loaded", "active": "inactive", "sub": "dead",
            "enabled": state, "main_pid": None, "exit_code": None, "exit_status": None, "result": None,
            "restarts": None, "active_since": None, "inactive_since": None, "triggered_by": []}


class ServiceCollector:
    def __init__(self, run: Callable[[list[str]], str] = run_systemctl) -> None:
        self._run = run

    def list(self) -> dict:
        shown = parse_show(self._run(SHOW_ARGV))
        try:
            files = json.loads(self._run(FILES_ARGV))
        except json.JSONDecodeError as exc:
            raise _unavailable("resposta inválida de list-unit-files") from exc
        if not isinstance(files, list):
            raise _unavailable("resposta inválida de list-unit-files")
        unit_files = {
            f["unit_file"]: _state(f.get("state"))
            for f in files
            if isinstance(f, dict) and isinstance(f.get("unit_file"), str) and UNIT_RE.match(f["unit_file"])
            and "@." not in f["unit_file"]  # template sem instância não é um serviço
        }
        rows = {r["unit"]: r for r in (_row(p, unit_files) for p in shown) if r is not None}
        for unit, state in unit_files.items():
            rows.setdefault(unit, _not_loaded(unit, state))
        ordered = [rows[u] for u in sorted(rows, key=str.lower)]
        return {"ts": time.time(), "truncated": len(ordered) > MAX_SERVICES, "services": ordered[:MAX_SERVICES]}
