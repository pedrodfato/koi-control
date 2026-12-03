"""Leitura do journal com ``journalctl``. É o único código do sistema que lê o journal.

O processo roda com o grupo systemd-journal (vê o journal inteiro), então tudo aqui é
estreito de propósito: argumentos montados só a partir de parâmetros já validados
pelo contrato (a unit entra colada em ``--unit=``, nunca vira opção), sem shell,
ambiente limpo, timeout, teto de saída e allowlist de campos na resposta.
"""

import json
import re
import subprocess

from koi_agent.operations.registry import OpError

JOURNALCTL = "/usr/bin/journalctl"
TIMEOUT = 5
MAX_OUTPUT = 8 << 20
MAX_TEXT = 2000
MAX_IDENT = 64
MAX_CONCURRENT = 2
OUTPUT_FIELDS = "MESSAGE,PRIORITY,_PID,SYSLOG_IDENTIFIER"
_ENV = {"LANG": "C", "LC_ALL": "C", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": ""}

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")  # tudo de controle, menos o tab


def build_argv(unit: str, lines: int, since_epoch: int | None) -> list[str]:
    argv = [JOURNALCTL, "--no-pager", "--quiet", "-o", "json", f"--output-fields={OUTPUT_FIELDS}",
            f"--unit={unit}", f"--lines={lines}"]
    if since_epoch is not None:
        argv.append(f"--since=@{since_epoch}")
    return argv


def _clean(text: str, limit: int) -> tuple[str, bool]:
    text = _CONTROL.sub("", _ANSI.sub("", text))
    return text[:limit], len(text) > limit


def _unavailable(detail: str) -> OpError:
    return OpError("journal_unavailable", f"journal indisponível: {detail}"[:200])


def run_journalctl(argv: list[str]) -> bytes:
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, env=_ENV, timeout=TIMEOUT,
                              check=False)
    except FileNotFoundError as exc:
        raise _unavailable("journalctl não encontrado") from exc
    except subprocess.TimeoutExpired as exc:
        raise _unavailable("journalctl excedeu o tempo limite") from exc
    if proc.returncode != 0:
        detail, _ = _clean(proc.stderr.decode(errors="replace"), 160)
        raise _unavailable(detail.strip() or f"código {proc.returncode}")
    if len(proc.stdout) > MAX_OUTPUT:
        raise _unavailable("saída do journalctl acima do limite")
    return proc.stdout


def _field(value: object) -> str | None:
    # o journal manda texto, bytes (lista de inteiros) ou um campo repetido (lista de textos)
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(isinstance(v, int) and 0 <= v < 256 for v in value):
        return bytes(value).decode(errors="replace")
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return " ".join(value)
    return None


def _int(value: object) -> int | None:
    try:
        return int(value) if isinstance(value, str) else None
    except ValueError:
        return None


def parse(output: bytes) -> tuple[list[dict], bool]:
    entries, truncated = [], False
    for line in output.splitlines():
        try:
            raw = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        text, cut = _clean(_field(raw.get("MESSAGE")) or "", MAX_TEXT)
        truncated |= cut
        ident = _field(raw.get("SYSLOG_IDENTIFIER"))
        micros = _int(raw.get("__REALTIME_TIMESTAMP"))
        entries.append({
            "ts": micros / 1_000_000 if micros is not None else None,
            "priority": _int(raw.get("PRIORITY")),
            "pid": _int(raw.get("_PID")),
            "ident": _clean(ident, MAX_IDENT)[0] or None if ident else None,
            "text": text,
        })
    return entries, truncated
