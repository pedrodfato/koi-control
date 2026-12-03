"""Regras de alerta: o que observar e quando um alerta abre ou fecha.

Funções puras sobre o estado que a API já tem em memória. Cada regra devolve, por
ativo, se a condição de DISPARO e a de FECHAMENTO estão verdadeiras agora; o
``Tracker`` exige que cada uma se mantenha pela janela da regra (histerese: entre
as duas, nada muda). ``observe`` devolve None quando a fonte está indisponível,
para o motor nunca fechar um alerta por falta de dado.

Os limites de cada regra vêm de ``DEFAULTS`` e podem ser sobrescritos (tela de
Alertas, guardados no banco). ``validate_update`` é a única porta de entrada deles.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

Severity = str  # info | warning | high | critical

ALWAYS_ON_POLICIES = {"always", "unless-stopped"}
SSH_UNITS = ("ssh.socket", "ssh.service", "sshd.service")
RESTART_WINDOW = 600

# limites padrão; os campos de cada regra são exatamente os editáveis dela
DEFAULTS: dict[str, dict] = {
    "cpu_high": {"enabled": True, "fire_at": 90, "clear_at": 80, "fire_after": 300, "clear_after": 300},
    "memory_high": {"enabled": True, "fire_at": 90, "clear_at": 85, "fire_after": 300, "clear_after": 300},
    "disk_high": {"enabled": True, "fire_at": 90, "clear_at": 85, "fire_after": 300, "clear_after": 60},
    "container_down": {"enabled": True, "fire_after": 60},
    "container_restarting": {"enabled": True, "threshold": 3},
    "service_failed": {"enabled": True},
    "ssh_unavailable": {"enabled": True, "fire_after": 60},
    "hermes_offline": {"enabled": True, "fire_after": 60},
    "agent_down": {"enabled": True, "fire_after": 60},
    "auth_failures": {"enabled": True, "threshold": 5, "window": 600},
    "ssh_bruteforce": {"enabled": True, "threshold": 10, "window": 300},
    "ssh_invalid_users": {"enabled": True, "threshold": 5, "window": 600},
    "ssh_new_ip_login": {"enabled": True, "window": 900},
    # desligada por padrão: VPS pública recebe varredura o tempo todo e a central viraria ruído
    "port_scan": {"enabled": False, "threshold": 20, "window": 600},
    "hermes_provider_errors": {"enabled": True, "threshold": 5, "window": 900},
    "hermes_telegram_errors": {"enabled": True, "threshold": 3, "window": 600},
}

# faixas aceitas por campo (inclusive)
_RANGES = {"fire_at": (1, 100), "clear_at": (1, 100), "fire_after": (0, 3600), "clear_after": (0, 3600),
           "threshold": (1, 100), "window": (60, 3600)}


def validate_update(rule_id: str, current: dict, update: dict) -> dict:
    """Aplica ``update`` sobre ``current`` e devolve os parâmetros novos. ValueError se inválido."""
    if rule_id not in DEFAULTS:
        raise ValueError(f"regra desconhecida: {rule_id}")
    allowed = set(DEFAULTS[rule_id])
    unknown = set(update) - allowed
    if unknown:
        raise ValueError(f"campos não editáveis nesta regra: {sorted(unknown)}")
    out = dict(current)
    for key, value in update.items():
        if key == "enabled":
            if not isinstance(value, bool):
                raise ValueError("enabled deve ser true ou false")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} deve ser numérico")
            lo, hi = _RANGES[key]
            if not lo <= value <= hi:
                raise ValueError(f"{key} deve estar entre {lo} e {hi}")
            if key in ("fire_after", "clear_after", "threshold", "window") and value != int(value):
                raise ValueError(f"{key} deve ser inteiro")
            value = int(value) if key != "fire_at" and key != "clear_at" else float(value)
        out[key] = value
    if "fire_at" in out and out["clear_at"] >= out["fire_at"]:
        raise ValueError("o limite de fechamento precisa ficar abaixo do limite de disparo (histerese)")
    return out


@dataclass
class Context:
    now: float
    system: dict | None          # snapshot recente do sistema; None se velho ou ausente
    agent_ok: bool
    docker: list[dict] | None    # None = Docker indisponível
    services: list[dict] | None  # None = systemd indisponível
    highlights: set[str] = field(default_factory=set)
    # falhas de login no koi-control por IP, dentro da janela da regra; None = não carregado
    auth: dict[str, dict] | None = None
    # SSH: {"by_ip": {ip: {"failures", "invalid_users"}}, "new_logins": {ip: {...}}}; None = coletor fora
    ssh: dict | None = None
    # UFW: {origem: {"ports": portas distintas, "blocks": total}} na janela de port_scan; None = fora/desligada
    ufw: dict | None = None
    # Hermes: {"provider_errors": n, "telegram_errors": n} nas janelas das regras; None = coletor fora
    hermes: dict | None = None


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
    params: dict = field(default_factory=dict)
    enabled: bool = True
    # regras de detecção também abrem/atualizam um evento de segurança
    security: dict | None = None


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


def _dur(seconds: int) -> str:
    if seconds == 0:
        return "na hora"
    return f"{seconds // 60} min" if seconds % 60 == 0 else f"{seconds} s"


def _threshold_rule(rule_id: str, title: str, severity: Severity, p: dict, asset: str,
                    read: Callable[[dict], float | None], label: str) -> Rule:
    fire_at, clear_at = p["fire_at"], p["clear_at"]

    def observe(ctx: Context) -> list[Observation] | None:
        if ctx.system is None:
            return None
        value = read(ctx.system)
        if value is None:
            return []
        return [Observation(asset, value > fire_at, value < clear_at, severity,
                            f"{label} em {value:.0f}% (limite {fire_at:.0f}%)",
                            {"percent": round(value, 1), "fire_at": fire_at, "clear_at": clear_at})]

    limits = f"> {fire_at:.0f}% por {_dur(p['fire_after'])}; fecha < {clear_at:.0f}% por {_dur(p['clear_after'])}"
    return Rule(rule_id, "infrastructure", title, severity, p["fire_after"], p["clear_after"], limits, observe, p,
                p["enabled"])


def _root_disk(snap: dict) -> float | None:
    root = next((d for d in snap.get("disks", []) if d.get("mountpoint") == "/"), None)
    return _pct(root.get("percent")) if root else None


def build_rules(hermes_container: str = "hermes", container_exclude: set[str] | None = None,
                overrides: dict[str, dict] | None = None) -> list[Rule]:
    exclude = set(container_exclude or ()) | {hermes_container}
    cfg = {rid: {**d, **(overrides or {}).get(rid, {})} for rid, d in DEFAULTS.items()}
    restart_history: dict[str, deque[tuple[float, int]]] = {}
    restart_threshold = cfg["container_restarting"]["threshold"]
    auth_threshold, auth_window = cfg["auth_failures"]["threshold"], cfg["auth_failures"]["window"]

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
            out.append(Observation(name, delta >= restart_threshold, delta == 0, "high",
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

    def auth(ctx: Context) -> list[Observation] | None:
        if ctx.auth is None:
            return None
        out = []
        for ip, d in ctx.auth.items():
            n = d["count"]
            # nunca os nomes de usuário tentados: é comum digitar a senha no campo de usuário
            out.append(Observation(ip, n >= auth_threshold, n == 0, "high",
                                   f"{n} falha(s) de login no koi-control em {_dur(auth_window)} vindas de {ip}",
                                   {"ip": ip, "failures": n, "window_seconds": auth_window,
                                    "reasons": d.get("reasons", {}), "distinct_usernames": d.get("distinct_usernames", 0)}))
        return out

    def simple(rule_id: str, category: str, title: str, severity: Severity, clear_after: int, limits: str,
               observe: Callable[[Context], list[Observation] | None], security: dict | None = None) -> Rule:
        p = cfg[rule_id]
        return Rule(rule_id, category, title, severity, p.get("fire_after", 0), clear_after, limits, observe, p,
                    p["enabled"], security)

    bf, inv, new = cfg["ssh_bruteforce"], cfg["ssh_invalid_users"], cfg["ssh_new_ip_login"]

    def ssh_bruteforce(ctx: Context) -> list[Observation] | None:
        if ctx.ssh is None:
            return None
        out = []
        for ip, d in ctx.ssh.get("by_ip", {}).items():
            n = d.get("failures", 0)
            out.append(Observation(ip, n >= bf["threshold"], n == 0, "high",
                                   f"{n} falha(s) de SSH em {_dur(bf['window'])} vindas de {ip}",
                                   {"ip": ip, "failures": n, "window_seconds": bf["window"]}))
        return out

    def ssh_invalid(ctx: Context) -> list[Observation] | None:
        if ctx.ssh is None:
            return None
        out = []
        for ip, d in ctx.ssh.get("by_ip", {}).items():
            n = d.get("invalid_users", 0)
            out.append(Observation(ip, n >= inv["threshold"], n == 0, "high",
                                   f"{n} usuário(s) inexistente(s) tentados em {_dur(inv['window'])} por {ip}",
                                   {"ip": ip, "distinct_invalid_users": n, "sample": d.get("sample", [])[:5],
                                    "window_seconds": inv["window"]}))
        return out

    def ssh_new_ip(ctx: Context) -> list[Observation] | None:
        if ctx.ssh is None:
            return None
        return [Observation(ip, True, False, "warning",
                            f"login SSH aceito de {ip} (usuário {d.get('user')}, {d.get('method')}): IP sem login nos últimos 30 dias",
                            {"ip": ip, "user": d.get("user"), "method": d.get("method"), "ts": d.get("ts")})
                for ip, d in ctx.ssh.get("new_logins", {}).items()]

    scan = cfg["port_scan"]

    def port_scan(ctx: Context) -> list[Observation] | None:
        if ctx.ufw is None:
            return None
        return [Observation(src, d["ports"] >= scan["threshold"], d["ports"] == 0, "warning",
                            f"{src} bateu em {d['ports']} porta(s) bloqueada(s) em {_dur(scan['window'])}",
                            {"src": src, "distinct_ports": d["ports"], "blocks": d["blocks"],
                             "window_seconds": scan["window"]})
                for src, d in ctx.ufw.items()]

    hp, ht = cfg["hermes_provider_errors"], cfg["hermes_telegram_errors"]

    def hermes_provider(ctx: Context) -> list[Observation] | None:
        if ctx.hermes is None:
            return None
        n = ctx.hermes.get("provider_errors", 0)
        return [Observation(hermes_container, n >= hp["threshold"], n == 0, "warning",
                            f"{n} falha(s) do provedor de IA (limite de uso ou erro de API) em {_dur(hp['window'])}",
                            {"provider_errors": n, "window_seconds": hp["window"]})]

    def hermes_telegram(ctx: Context) -> list[Observation] | None:
        if ctx.hermes is None:
            return None
        n = ctx.hermes.get("telegram_errors", 0)
        return [Observation(hermes_container, n >= ht["threshold"], n == 0, "warning",
                            f"{n} falha(s) de conexão do Hermes com o Telegram em {_dur(ht['window'])}",
                            {"telegram_errors": n, "window_seconds": ht["window"]})]

    return [
        _threshold_rule("cpu_high", "CPU alta", "warning", cfg["cpu_high"], "host",
                        lambda s: _pct(s.get("cpu", {}).get("percent")), "CPU"),
        _threshold_rule("memory_high", "Memória alta", "warning", cfg["memory_high"], "host",
                        lambda s: _pct(s.get("memory", {}).get("percent")), "RAM"),
        _threshold_rule("disk_high", "Disco quase cheio", "critical", cfg["disk_high"], "/", _root_disk, "disco /"),
        simple("container_down", "docker", "Container crítico parado", "critical", 0,
               f"política always/unless-stopped e parado por {_dur(cfg['container_down']['fire_after'])}", container_down),
        simple("container_restarting", "docker", "Container reiniciando", "high", 0,
               f"≥ {restart_threshold} reinícios em 10 min; fecha após 10 min sem reinício", container_restarting),
        simple("service_failed", "services", "Serviço com falha", "high", 0,
               "unit em failed (critical se estiver em destaque)", service_failed),
        simple("ssh_unavailable", "services", "SSH indisponível", "critical", 0,
               f"nenhuma unit de SSH ativa por {_dur(cfg['ssh_unavailable']['fire_after'])}", ssh),
        simple("hermes_offline", "hermes", "Hermes offline", "warning", 0,
               f"container {hermes_container} parado ou ausente por {_dur(cfg['hermes_offline']['fire_after'])}", hermes),
        simple("agent_down", "system", "koi-agent fora do ar", "critical", 0,
               f"agent sem responder por {_dur(cfg['agent_down']['fire_after'])}", agent),
        simple("auth_failures", "security", "Tentativas repetidas de login no koi-control", "high", 0,
               f"≥ {auth_threshold} falhas de login do mesmo IP em {_dur(auth_window)}", auth,
               security={"source": "koi-control", "type": "auth_failures"}),
        simple("ssh_bruteforce", "security", "Força bruta no SSH", "high", 0,
               f"≥ {bf['threshold']} falhas de SSH do mesmo IP em {_dur(bf['window'])}", ssh_bruteforce,
               security={"source": "ssh", "type": "ssh_bruteforce"}),
        simple("ssh_invalid_users", "security", "SSH com usuários inexistentes", "high", 0,
               f"≥ {inv['threshold']} usuários inexistentes do mesmo IP em {_dur(inv['window'])}", ssh_invalid,
               security={"source": "ssh", "type": "ssh_invalid_users"}),
        simple("ssh_new_ip_login", "security", "Login SSH de IP novo", "warning", 0,
               f"login aceito de IP sem login em 30 dias; alerta dura {_dur(new['window'])}", ssh_new_ip,
               security={"source": "ssh", "type": "ssh_new_ip_login"}),
        simple("hermes_provider_errors", "hermes", "Hermes com falhas do provedor", "warning", 0,
               f"≥ {hp['threshold']} limites de uso ou erros de API em {_dur(hp['window'])}", hermes_provider),
        simple("hermes_telegram_errors", "hermes", "Hermes com falhas no Telegram", "warning", 0,
               f"≥ {ht['threshold']} falhas de conexão com o Telegram em {_dur(ht['window'])}", hermes_telegram),
        simple("port_scan", "security", "Varredura de portas", "warning", 0,
               f"≥ {scan['threshold']} portas distintas bloqueadas da mesma origem em {_dur(scan['window'])}",
               port_scan, security={"source": "ufw", "type": "port_scan"}),
    ]
