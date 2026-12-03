"""Regras de alerta: o que observar e quando um alerta abre ou fecha.

Funções puras sobre o estado que a API já tem em memória. Cada regra devolve, por
ativo, se a condição de DISPARO e a de FECHAMENTO estão verdadeiras agora; o
``Tracker`` exige que cada uma se mantenha pela janela da regra (histerese: entre
as duas, nada muda). ``observe`` devolve None quando a fonte está indisponível,
para o motor nunca fechar um alerta por falta de dado.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

Severity = str  # info | warning | high | critical

ALWAYS_ON_POLICIES = {"always", "unless-stopped"}
SSH_UNITS = ("ssh.socket", "ssh.service", "sshd.service")
RESTART_WINDOW = 600
RESTART_THRESHOLD = 3


@dataclass
class Context:
    now: float
    system: dict | None          # snapshot recente do sistema; None se velho ou ausente
    agent_ok: bool
    docker: list[dict] | None    # None = Docker indisponível
    services: list[dict] | None  # None = systemd indisponível
    highlights: set[str] = field(default_factory=set)


@dataclass
class Observation:
    asset: str
    fire: bool
    clear: bool
    severity: Severity
    summary: str
    evidence: dict


@dataclass
class Rule:
    id: str
    category: str
    title: str
    severity: Severity
    fire_after: int
    clear_after: int
    limits: str
    observe: Callable[[Context], list[Observation] | None]


@dataclass
class Tracker:
    """Estado de uma condição por regra:ativo. ``since`` marca o início da condição candidata."""

    firing: bool = False
    since: float | None = None

    def update(self, now: float, fire: bool, clear: bool, fire_after: int, clear_after: int) -> str | None:
        want, wait = (clear, clear_after) if self.firing else (fire, fire_after)
        if not want:
            self.since = None
            return None
        if self.since is None:
            self.since = now
        if now - self.since < wait:
            return None
        self.firing, self.since = not self.firing, None
        return "fire" if self.firing else "clear"


def _pct(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _threshold_rule(rule_id: str, title: str, severity: Severity, fire_at: float, clear_at: float,
                    fire_after: int, clear_after: int, asset: str, read: Callable[[dict], float | None],
                    label: str) -> Rule:
    def observe(ctx: Context) -> list[Observation] | None:
        if ctx.system is None:
            return None
        value = read(ctx.system)
        if value is None:
            return []
        return [Observation(asset, value > fire_at, value < clear_at, severity,
                            f"{label} em {value:.0f}% (limite {fire_at:.0f}%)",
                            {"percent": round(value, 1), "fire_at": fire_at, "clear_at": clear_at})]

    limits = f"> {fire_at:.0f}% por {fire_after // 60} min; fecha < {clear_at:.0f}% por {clear_after // 60 or clear_after} {'min' if clear_after >= 60 else 's'}"
    return Rule(rule_id, "infrastructure", title, severity, fire_after, clear_after, limits, observe)


def _root_disk(snap: dict) -> float | None:
    root = next((d for d in snap.get("disks", []) if d.get("mountpoint") == "/"), None)
    return _pct(root.get("percent")) if root else None


def build_rules(hermes_container: str = "hermes", container_exclude: set[str] | None = None) -> list[Rule]:
    exclude = set(container_exclude or ()) | {hermes_container}
    restart_history: dict[str, deque[tuple[float, int]]] = {}

    def agent(ctx: Context) -> list[Observation]:
        return [Observation("koi-agent", not ctx.agent_ok, ctx.agent_ok, "critical",
                            "o koi-agent não responde" if not ctx.agent_ok else "o koi-agent responde",
                            {"agent_ok": ctx.agent_ok})]

    def container_down(ctx: Context) -> list[Observation] | None:
        if ctx.docker is None:
            return None
        out = []
        for c in ctx.docker:
            if c.get("restart_policy") not in ALWAYS_ON_POLICIES or c["name"] in exclude:
                continue
            running = bool(c.get("running"))
            out.append(Observation(c["name"], not running, running, "critical",
                                   f"container {c['name']} {'rodando' if running else 'parado'} "
                                   f"(política {c.get('restart_policy')})",
                                   {"state": c.get("state"), "restart_policy": c.get("restart_policy")}))
        return out

    def container_restarting(ctx: Context) -> list[Observation] | None:
        if ctx.docker is None:
            return None
        out, seen = [], set()
        for c in ctx.docker:
            name, count = c["name"], int(c.get("restart_count") or 0)
            seen.add(name)
            hist = restart_history.setdefault(name, deque())
            hist.append((ctx.now, count))
            while hist and hist[0][0] < ctx.now - RESTART_WINDOW:
                hist.popleft()
            delta = max(count - min(n for _, n in hist), 0)
            out.append(Observation(name, delta >= RESTART_THRESHOLD, delta == 0, "high",
                                   f"container {name} reiniciou {delta} vez(es) em 10 min",
                                   {"restarts_in_window": delta, "restart_count": count, "window_seconds": RESTART_WINDOW}))
        for gone in set(restart_history) - seen:
            del restart_history[gone]
        return out

    def hermes(ctx: Context) -> list[Observation] | None:
        if ctx.docker is None:
            return None
        c = next((x for x in ctx.docker if x["name"] == hermes_container), None)
        running = bool(c and c.get("running"))
        state = c.get("state") if c else "ausente"
        return [Observation(hermes_container, not running, running, "warning",
                            f"Hermes {'no ar' if running else 'fora do ar'} (container {state})", {"state": state})]

    def service_failed(ctx: Context) -> list[Observation] | None:
        if ctx.services is None:
            return None
        out = []
        for s in ctx.services:
            if s.get("load") == "not-loaded":
                continue
            failed = s.get("active") == "failed"
            sev = "critical" if s["unit"] in ctx.highlights else "high"
            out.append(Observation(s["unit"], failed, not failed, sev,
                                   f"{s['unit']} {'em falha' if failed else 'sem falha'}"
                                   + (f" ({s.get('result')})" if failed and s.get("result") else ""),
                                   {"active": s.get("active"), "result": s.get("result")}))
        return out

    def ssh(ctx: Context) -> list[Observation] | None:
        if ctx.services is None:
            return None
        units = {s["unit"]: s for s in ctx.services if s["unit"] in SSH_UNITS and s.get("load") != "not-loaded"}
        if not units:
            return []
        up = [u for u, s in units.items() if s.get("active") == "active"]
        return [Observation("ssh", not up, bool(up), "critical",
                            "SSH ativo" if up else "nenhuma unit de SSH ativa",
                            {u: s.get("active") for u, s in sorted(units.items())})]

    return [
        _threshold_rule("cpu_high", "CPU alta", "warning", 90, 80, 300, 300, "host",
                        lambda s: _pct(s.get("cpu", {}).get("percent")), "CPU"),
        _threshold_rule("memory_high", "Memória alta", "warning", 90, 85, 300, 300, "host",
                        lambda s: _pct(s.get("memory", {}).get("percent")), "RAM"),
        _threshold_rule("disk_high", "Disco quase cheio", "critical", 90, 85, 300, 60, "/", _root_disk, "disco /"),
        Rule("container_down", "docker", "Container crítico parado", "critical", 60, 0,
             "política always/unless-stopped e parado por 1 min", container_down),
        Rule("container_restarting", "docker", "Container reiniciando", "high", 0, 0,
             f"≥ {RESTART_THRESHOLD} reinícios em 10 min; fecha após 10 min sem reinício", container_restarting),
        Rule("service_failed", "services", "Serviço com falha", "high", 0, 0,
             "unit em failed (critical se estiver em destaque)", service_failed),
        Rule("ssh_unavailable", "services", "SSH indisponível", "critical", 60, 0,
             "nenhuma unit de SSH ativa por 1 min", ssh),
        Rule("hermes_offline", "hermes", "Hermes offline", "warning", 60, 0,
             f"container {hermes_container} parado ou ausente por 1 min", hermes),
        Rule("agent_down", "system", "koi-agent fora do ar", "critical", 60, 0,
             "agent sem responder por 1 min", agent),
    ]
