"""Terminal administrativo SÓ LEITURA: a linha digitada escolhe uma operação tipada.

Não existe shell nem subprocess aqui. A linha passa por uma allowlist de caracteres
(``[A-Za-z0-9._@:-]`` e espaço, até 200), é quebrada em palavras e precisa casar com
um comando do catálogo; cada argumento é validado pelo tipo do comando (unit,
container, número com faixa, opção). O resultado vem de dados já coletados ou de
operações do contrato (agent/leitores), nunca de um comando montado com o texto.

Comandos que leem logs pedem confirmação explícita antes de rodar. Toda execução é
auditada pela rota; o conteúdo devolvido nunca vai para a auditoria.
"""

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from koi_shared.validators import SERVICE_UNIT_PATTERN
from sqlalchemy import func, select

from app.database.models import Alert, SshEvent, UfwBlockMinute
from app.database.session import sessionmaker
from app.services import docker_metrics, hermes_metrics, process_metrics, service_metrics
from app.services.agent_client import AgentError, get_agent
from app.services.metrics import hub

LINE_OK = re.compile(r"[A-Za-z0-9._@: -]{1,200}")
MAX_LINES = 400
MAX_BYTES = 64 * 1024
MAX_LINE_LEN = 1000
TIMEOUT = 10.0
CONTAINER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
UNIT_RE = re.compile(SERVICE_UNIT_PATTERN)
_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0a-\x1f\x7f-\x9f]")


class TerminalError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


Handler = Callable[[list], Awaitable[list[str]]]


@dataclass
class Arg:
    name: str
    kind: str                     # unit | container | int | choice
    optional: bool = False
    default: object = None
    lo: int = 0
    hi: int = 0
    choices: tuple[str, ...] = ()

    def check(self, raw: str) -> object:
        if self.kind == "unit":
            if not UNIT_RE.match(raw):
                raise TerminalError(f"{self.name}: nome de unit inválido (ex.: ssh.service)")
            return raw
        if self.kind == "container":
            if not CONTAINER_RE.match(raw):
                raise TerminalError(f"{self.name}: nome de container inválido")
            return raw
        if self.kind == "int":
            if not raw.isdigit() or not self.lo <= int(raw) <= self.hi:
                raise TerminalError(f"{self.name}: número entre {self.lo} e {self.hi}")
            return int(raw)
        if raw not in self.choices:
            raise TerminalError(f"{self.name}: use {' | '.join(self.choices)}")
        return raw


@dataclass
class Command:
    name: str
    summary: str
    handler: Handler
    args: list[Arg] = field(default_factory=list)
    confirm: str | None = None    # texto da confirmação; None = roda direto

    @property
    def usage(self) -> str:
        if self.name == "help":
            return "help [comando]"
        parts = [self.name] + [f"[{a.name}]" if a.optional else f"<{a.name}>" for a in self.args]
        return " ".join(parts)


# ---------- formatação ----------

def _bytes(n: float | None) -> str:
    if n is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return "—"


def _dur(seconds: float | None) -> str:
    if not seconds or seconds < 0:
        return "—"
    d, rem = divmod(int(seconds), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d {h}h" if d else f"{h}h {m}min" if h else f"{m}min"


def _when(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%d/%m %H:%M:%S UTC") if ts else "—"


def _snapshot() -> dict:
    snap = hub.latest
    if not hub.agent_ok or not snap or time.time() - float(snap.get("ts", 0)) > 30:
        raise TerminalError("sem dados recentes do sistema (agent fora do ar?)")
    return snap


async def _agent(op: str, params: dict | None = None):
    try:
        return await get_agent().call(op, params or {})
    except AgentError as exc:
        raise TerminalError(f"{op}: {exc.message}") from exc


# ---------- comandos ----------

async def cmd_help(args: list) -> list[str]:
    if args and args[0]:
        cmd = COMMANDS.get(args[0]) or COMMANDS.get(" ".join(args))
        if cmd is None:
            raise TerminalError(f"sem ajuda para '{' '.join(args)}'")
        return [cmd.usage, f"  {cmd.summary}"] + ([f"  pede confirmação: {cmd.confirm}"] if cmd.confirm else [])
    width = max(len(c.usage) for c in COMMANDS.values())
    lines = ["comandos (somente leitura; nenhum altera o servidor):", ""]
    lines += [f"  {c.usage.ljust(width)}  {c.summary}" for c in COMMANDS.values()]
    return lines + ["", "sem pipes, redirecionamentos ou encadeamento: cada linha é um comando do catálogo."]


async def cmd_status(_args: list) -> list[str]:
    s = _snapshot()
    m, root = s["memory"], next((d for d in s.get("disks", []) if d.get("mountpoint") == "/"), None)
    return [
        f"cpu      {s['cpu']['percent']:.1f}%  load {' '.join(f'{x:.2f}' for x in s['cpu']['load'])}",
        f"memória  {_bytes(m['used'])} / {_bytes(m['total'])} ({m['percent']:.0f}%)  swap {_bytes(m['swap_used'])}",
        f"disco /  {root['percent']:.0f}% ({_bytes(root['used'])} / {_bytes(root['total'])})" if root else "disco /  —",
        f"rede     ↓ {_bytes(s['network']['rx_bps'])}/s  ↑ {_bytes(s['network']['tx_bps'])}/s",
        f"uptime   {_dur(s.get('uptime'))}  processos {s.get('processes', '—')}",
    ]


async def cmd_df(_args: list) -> list[str]:
    s = _snapshot()
    lines = [f"{'montagem':<20} {'usado':>10} {'total':>10} {'uso':>5}  dispositivo"]
    for d in s.get("disks", []):
        lines.append(f"{d['mountpoint']:<20} {_bytes(d['used']):>10} {_bytes(d['total']):>10} {d['percent']:>4.0f}%  {d['device']}")
    return lines


async def cmd_free(_args: list) -> list[str]:
    m = _snapshot()["memory"]
    return [f"{'':<8} {'total':>10} {'usada':>10} {'disponível':>11}",
            f"{'memória':<8} {_bytes(m['total']):>10} {_bytes(m['used']):>10} {_bytes(m['available']):>11}",
            f"{'swap':<8} {_bytes(m['swap_total']):>10} {_bytes(m['swap_used']):>10} {'':>11}"]


async def cmd_uptime(_args: list) -> list[str]:
    s = _snapshot()
    return [f"ligado há {_dur(s.get('uptime'))} · load {' '.join(f'{x:.2f}' for x in s['cpu']['load'])}"]


async def cmd_ps(args: list) -> list[str]:
    order, n = args
    st = process_metrics.process_state
    if not st.available:
        raise TerminalError(st.error or "lista de processos indisponível")
    key = "mem_rss" if order == "mem" else "cpu_percent"
    rows = sorted(st.processes, key=lambda p: p[key], reverse=True)[:n]
    lines = [f"{'PID':>7} {'USUÁRIO':<12} {'CPU%':>6} {'RAM':>10} {'ESTADO':<10} NOME"]
    lines += [f"{p['pid']:>7} {str(p.get('user') or '?')[:12]:<12} {p['cpu_percent']:>6.1f} {_bytes(p['mem_rss']):>10} "
              f"{p['status'][:10]:<10} {p['name']}" for p in rows]
    return lines


def _services() -> list[dict]:
    st = service_metrics.service_state
    if not st.available:
        raise TerminalError(st.error or "serviços indisponíveis")
    return st.services


async def cmd_svc_list(args: list) -> list[str]:
    which = args[0]
    rows = [s for s in _services() if s["load"] != "not-loaded" and (which == "all" or s["active"] == which)]
    lines = [f"{'UNIT':<44} {'ESTADO':<10} {'SUB':<10} INICIALIZAÇÃO"]
    lines += [f"{s['unit'][:44]:<44} {s['active']:<10} {s['sub']:<10} {s.get('enabled') or '—'}" for s in rows]
    return lines + [f"{len(rows)} unit(s)"]


async def cmd_svc_status(args: list) -> list[str]:
    unit = args[0]
    s = next((x for x in _services() if x["unit"] == unit), None)
    if s is None:
        raise TerminalError(f"{unit}: não encontrada")
    up = time.time() - s["active_since"] if s.get("active") == "active" and s.get("active_since") else None
    return [f"{s['unit']} — {s.get('description') or ''}",
            f"  estado         {s['active']} ({s['sub']}) · carregada: {s['load']}",
            f"  inicialização  {s.get('enabled') or '—'}" + (f" · ativada por {', '.join(s['triggered_by'])}" if s.get("triggered_by") else ""),
            f"  processo       {s.get('main_pid') or '—'} · ligado há {_dur(up)}",
            f"  resultado      {s.get('result') or '—'} · status de saída {s.get('exit_status')}",
            f"  reinícios      {s.get('restarts') if s.get('restarts') is not None else '—'}"]


async def cmd_svc_logs(args: list) -> list[str]:
    unit, n = args
    r = await _agent("journal.unit_logs", {"unit": unit, "lines": n, "since_seconds": 0})
    lines = [f"{_when(e.get('ts'))} {e.get('ident') or '?'}[{e.get('pid') or '-'}] {e.get('text', '')}"
             for e in (r.get("entries") or [])]
    return lines or [f"{unit}: nenhuma linha"]


async def cmd_docker_ps(_args: list) -> list[str]:
    ds = docker_metrics.docker_state
    if not ds.available:
        raise TerminalError(ds.error or "Docker indisponível")
    lines = [f"{'NOME':<28} {'ESTADO':<10} {'HEALTH':<10} {'CPU%':>6} {'RAM':>10} REINÍCIOS"]
    for c in ds.containers:
        st = c.get("stats") or {}
        lines.append(f"{c['name'][:28]:<28} {str(c.get('state'))[:10]:<10} {str(c.get('health'))[:10]:<10} "
                     f"{(st.get('cpu_percent') or 0):>6.1f} {_bytes(st.get('mem_used')):>10} {c.get('restart_count', 0)}")
    return lines


async def cmd_docker_logs(args: list) -> list[str]:
    ref, n = args
    r = await _agent("docker.containers.logs", {"ref": ref, "tail": n, "since_seconds": 0})
    lines = [f"{line.get('ts') or ''} {line.get('stream', '')}: {line.get('text', '')}".strip()
             for line in (r.get("lines") or [])]
    return lines or [f"{ref}: nenhuma linha"]


async def cmd_ports(_args: list) -> list[str]:
    r = await _agent("net.listening")
    lines = [f"{'PROTO':<6} {'ENDEREÇO':<40} {'PORTA':>6}  EXPOSIÇÃO"]
    for s in r.get("sockets") or []:
        addr = s["address"]
        exposed = "todas as interfaces" if addr in ("0.0.0.0", "::") else "só local" if addr.startswith(("127.", "::1")) else "interface específica"
        lines.append(f"{s['proto']}{s['family']:<3} {addr:<40} {s['port']:>6}  {exposed}")
    return lines + ["(o processo dono de cada porta não aparece: isso exigiria root)"]


async def cmd_alerts(_args: list) -> list[str]:
    async with sessionmaker()() as db:
        rows = (await db.execute(select(Alert).where(Alert.state.in_(("open", "acknowledged")))
                                 .order_by(Alert.last_seen_at.desc()).limit(50))).scalars().all()
    if not rows:
        return ["nenhum alerta ativo"]
    return [f"{a.severity.upper():<9} {a.state:<13} {a.title} · {a.asset}" for a in rows]


async def cmd_ssh(args: list) -> list[str]:
    hours = args[0]
    since = time.time() - hours * 3600
    async with sessionmaker()() as db:
        counts = dict((await db.execute(select(SshEvent.kind, func.count()).where(SshEvent.ts >= since)
                                        .group_by(SshEvent.kind))).all())
        top = (await db.execute(select(SshEvent.ip, func.count()).where(
            SshEvent.ts >= since, SshEvent.kind.in_(("failed", "invalid_user", "max_auth")))
            .group_by(SshEvent.ip).order_by(func.count().desc()).limit(5))).all()
    lines = [f"SSH nas últimas {hours} h: {counts.get('accepted', 0)} login(s) aceito(s), "
             f"{counts.get('failed', 0) + counts.get('invalid_user', 0) + counts.get('max_auth', 0)} falha(s)"]
    lines += [f"  {ip:<40} {n} falha(s)" for ip, n in top]
    return lines


async def cmd_fw(args: list) -> list[str]:
    hours = args[0]
    since = int(time.time() - hours * 3600) // 60 * 60
    async with sessionmaker()() as db:
        total = (await db.execute(select(func.sum(UfwBlockMinute.count)).where(UfwBlockMinute.minute >= since))).scalar()
        top = (await db.execute(select(UfwBlockMinute.src, func.sum(UfwBlockMinute.count)).where(UfwBlockMinute.minute >= since)
                                .group_by(UfwBlockMinute.src).order_by(func.sum(UfwBlockMinute.count).desc()).limit(5))).all()
    return [f"firewall nas últimas {hours} h: {int(total or 0)} bloqueio(s)"] + [f"  {s:<40} {int(n)}" for s, n in top]


async def cmd_hermes(_args: list) -> list[str]:
    st = hermes_metrics.hermes_state
    ds = docker_metrics.docker_state
    c = next((x for x in ds.containers if x.get("name") == "hermes"), None) if ds.available else None
    return [f"container  {'rodando' if c and c.get('running') else 'parado ou ausente'}",
            f"modelo     {st.model or '—'} · provedor {st.provider or '—'}",
            f"leitor     {'ok' if st.available else st.error}"]


COMMANDS: dict[str, Command] = {c.name: c for c in [
    # o argumento do help (nome de outro comando) é tratado direto em parse()
    Command("help", "lista os comandos ou explica um", cmd_help),
    Command("status", "CPU, memória, disco, rede e uptime", cmd_status),
    Command("df", "uso dos discos", cmd_df),
    Command("free", "memória e swap", cmd_free),
    Command("uptime", "tempo ligado e load", cmd_uptime),
    Command("ps", "processos que mais consomem", cmd_ps,
            [Arg("cpu|mem", "choice", optional=True, default="cpu", choices=("cpu", "mem")),
             Arg("N", "int", optional=True, default=15, lo=1, hi=50)]),
    Command("svc list", "serviços systemd", cmd_svc_list,
            [Arg("all|active|failed|inactive", "choice", optional=True, default="all",
                 choices=("all", "active", "failed", "inactive"))]),
    Command("svc status", "detalhe de um serviço", cmd_svc_status, [Arg("unit", "unit")]),
    Command("svc logs", "últimas linhas do journal de um serviço", cmd_svc_logs,
            [Arg("unit", "unit"), Arg("N", "int", optional=True, default=50, lo=1, hi=200)],
            confirm="ler logs pode expor dados sensíveis; a leitura fica na auditoria"),
    Command("docker ps", "containers, estado e consumo", cmd_docker_ps),
    Command("docker logs", "últimas linhas de um container", cmd_docker_logs,
            [Arg("container", "container"), Arg("N", "int", optional=True, default=50, lo=1, hi=200)],
            confirm="ler logs pode expor dados sensíveis; a leitura fica na auditoria"),
    Command("ports", "portas TCP/UDP em escuta", cmd_ports),
    Command("alerts", "alertas ativos", cmd_alerts),
    Command("ssh", "resumo de SSH", cmd_ssh, [Arg("horas", "int", optional=True, default=24, lo=1, hi=168)]),
    Command("fw", "resumo do firewall", cmd_fw, [Arg("horas", "int", optional=True, default=24, lo=1, hi=168)]),
    Command("hermes", "estado do Hermes", cmd_hermes),
]}


def parse(line: str) -> tuple[Command, list]:
    if not isinstance(line, str) or not LINE_OK.fullmatch(line):
        raise TerminalError("caracteres não permitidos: use só letras, números, espaço e . _ @ : -")
    words = line.split()
    if not words:
        raise TerminalError("linha vazia")
    cmd = COMMANDS.get(" ".join(words[:2])) if len(words) >= 2 else None
    rest = words[2:] if cmd else words[1:]
    cmd = cmd or COMMANDS.get(words[0])
    if cmd is None:
        groups = {name.split()[0] for name in COMMANDS if " " in name}
        if words[0] in groups and len(words) > 1:
            raise TerminalError(f"{words[0]} {words[1]}: comando desconhecido (terminal só leitura; digite help)")
        raise TerminalError(f"comando desconhecido: {words[0]} (digite help)")
    if cmd.name == "help":
        if rest and " ".join(rest) not in COMMANDS and rest[0] not in COMMANDS:
            raise TerminalError(f"sem ajuda para '{' '.join(rest)}'")
        return cmd, [" ".join(rest)] if rest else []
    if len(rest) > len(cmd.args):
        raise TerminalError(f"argumentos demais. uso: {cmd.usage}")
    values: list = []
    for i, arg in enumerate(cmd.args):
        if i < len(rest):
            values.append(arg.check(rest[i]))
        elif arg.optional:
            values.append(arg.default)
        else:
            raise TerminalError(f"falta {arg.name}. uso: {cmd.usage}")
    return cmd, values


def normalize(cmd: Command, values: list) -> str:
    return " ".join([cmd.name] + [str(v) for v in values if v not in (None, "")])


def clean_output(lines: list[str]) -> tuple[list[str], bool]:
    out, size, truncated = [], 0, False
    for raw in lines:
        line = _CONTROL.sub("", str(raw))[:MAX_LINE_LEN]
        size += len(line.encode()) + 1
        if len(out) >= MAX_LINES or size > MAX_BYTES:
            truncated = True
            break
        out.append(line)
    return out, truncated
