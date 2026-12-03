"""Classifica as linhas de log do Hermes em eventos SEM conteúdo.

Os logs do Hermes trazem nome de usuário, id de chat e, em DEBUG ou tracebacks,
trechos de conversa. Daqui só sai o tipo do evento e números/identificadores
técnicos validados por allowlist (plataforma, modelo, provedor, logger). Nenhum
campo é copiado do texto livre da mensagem.

gateway.log: eventos do gateway e das plataformas. agent.log: só loggers do agente
(as linhas do gateway também aparecem lá; ignorá-las evita contar em dobro).
Horários do log: o container do Hermes roda em UTC.
"""

import os
import re
from datetime import UTC, datetime

EVENT_FIELDS = ("ts", "kind", "platform", "chars", "api_calls", "duration", "model", "provider", "count", "detail")

_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:,(\d{3}))?\s+-?\s*(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+"
                   r"(?:\[[^\]]*\]\s+)?-?\s*([A-Za-z0-9_.]+)\s*:\s?(.*)$")
_PLATFORM = re.compile(r"^[a-z0-9_]{1,24}$")
_NAME = re.compile(r"^[A-Za-z0-9._:/@-]{1,64}$")
_LOGGER = re.compile(r"^[A-Za-z0-9_.]{1,64}$")
_AGENT_LOGGERS = ("agent.", "run_agent", "tools.")
_PROBLEM = ("WARNING", "ERROR", "CRITICAL")


def parse_line(line: str) -> dict | None:
    m = _LINE.match(line)
    if not m:
        return None
    try:
        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None
    ms = int(m.group(2)) / 1000 if m.group(2) else 0.0
    return {"ts": round(ts + ms, 3), "level": m.group(3), "logger": m.group(4), "msg": m.group(5)}


def _ok(pattern: re.Pattern, value: str | None) -> str | None:
    return value if value and pattern.match(value) else None


def _kv(msg: str, key: str) -> str | None:
    m = re.search(rf"\b{key}=(\S+)", msg)
    return m.group(1) if m else None


def _int(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def _event(p: dict, kind: str, **fields) -> dict:
    out = dict.fromkeys(EVENT_FIELDS)
    out.update(ts=p["ts"], kind=kind, **fields)
    return out


def _gateway(p: dict) -> dict | None:
    msg, lvl = p["msg"], p["level"]
    if "Starting Hermes Gateway" in msg:
        return _event(p, "gateway_starting")
    if m := re.search(r"Gateway running with (\d+) platform", msg):
        return _event(p, "gateway_running", count=int(m.group(1)))
    if m := re.match(r"✓ (\S+) connected", msg):
        return _event(p, "platform_connected", platform=_ok(_PLATFORM, m.group(1)))
    if p["logger"] == "gateway.run" and re.match(r"\w+ message: platform=", msg):
        return _event(p, "message_received", platform=_ok(_PLATFORM, _kv(msg, "platform")))
    if msg.startswith("response ready:"):
        dur = re.search(r"\b\w+=(\d+(?:\.\d+)?)s\b", msg)
        chars = re.search(r"\bresponse=(\d+)", msg)
        return _event(p, "response_sent", platform=_ok(_PLATFORM, _kv(msg, "platform")),
                      api_calls=_int(_kv(msg, "api_calls")), chars=int(chars.group(1)) if chars else None,
                      duration=float(dur.group(1)) if dur else None)
    if lvl == "WARNING" and msg.startswith("Shutdown"):
        return _event(p, "gateway_shutdown")
    # "... failed: ..." (endpoint) e "polling error, reconnecting in Ns" (adapter)
    if "[Telegram]" in msg and ("fail" in msg.lower() or "error" in msg.lower()):
        return _event(p, "telegram_error", platform="telegram")
    if lvl in ("ERROR", "CRITICAL"):
        return _event(p, "agent_error", detail=_ok(_LOGGER, p["logger"]))
    return None


def _agent(p: dict) -> dict | None:
    if not p["logger"].startswith(_AGENT_LOGGERS):
        return None
    msg, lvl = p["msg"], p["level"]
    model, provider = _ok(_NAME, _kv(msg, "model")), _ok(_NAME, _kv(msg, "provider"))
    if "rate limit" in msg.lower():
        return _event(p, "provider_rate_limit", model=model, provider=provider)
    if "API call failed" in msg:
        return _event(p, "provider_error", model=model, provider=provider)
    if lvl == "INFO" and re.search(r"\bAPI call #?\d+\b", msg):
        return _event(p, "api_call", model=model, provider=provider)
    if lvl in ("ERROR", "CRITICAL"):
        return _event(p, "agent_error", detail=_ok(_LOGGER, p["logger"]))
    return None


def classify(p: dict | None, source: str) -> dict | None:
    if p is None:
        return None
    if source == "gateway":
        return None if p["logger"].startswith("agent.") else _gateway(p)
    return _agent(p)


def is_unknown(p: dict | None, source: str) -> bool:
    """WARNING/ERROR do escopo da fonte que nenhuma regra reconheceu (formato novo do Hermes)."""
    if p is None or p["level"] not in _PROBLEM or classify(p, source) is not None:
        return False
    agent_scope = p["logger"].startswith(_AGENT_LOGGERS)
    return agent_scope if source == "agent" else not p["logger"].startswith("agent.")


def read_tail(path: str, max_bytes: int) -> list[str]:
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    start = max(size - max_bytes, 0)
    with open(path, "rb") as f:
        if start > 0:
            f.seek(start - 1)  # um byte antes: se for "\n", a primeira linha lida está inteira
            data = f.read()
            data = data.split(b"\n", 1)[1] if b"\n" in data else b""
        else:
            data = f.read()
    return data.decode("utf-8", errors="replace").splitlines()
