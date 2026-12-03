"""Smoke test do koi-agent e do koi-docker-reader pelo socket. Só leitura.

    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py                    # agent: sistema
    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py --docker           # agent -> reader -> Docker
    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py --reader           # reader direto (sem agent)
    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py --journal          # agent -> leitor do journal
    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py --journal-reader   # leitor do journal direto
    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py --hermes           # agent -> leitor do Hermes
    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py --hermes-reader    # leitor do Hermes direto
    python3 agent-smoke.py --expect-denied [caminho]                               # usuário comum: barrado
"""

import json
import socket
import sys

AGENT_SOCK = "/run/koi/agent.sock"
READER_SOCK = "/run/koi-docker/reader.sock"
JOURNAL_SOCK = "/run/koi-journal/reader.sock"
HERMES_SOCK = "/run/koi-hermes/reader.sock"
HERMES_FIELDS = {"ts", "kind", "platform", "chars", "api_calls", "duration", "model", "provider", "count", "detail"}
JOURNAL_FIELDS = {"ts", "priority", "pid", "ident", "text"}


def main() -> int:
    args = sys.argv[1:]
    expect_denied = "--expect-denied" in args
    reader_mode = "--reader" in args
    docker_mode = "--docker" in args or reader_mode
    journal_reader_mode = "--journal-reader" in args
    journal_mode = "--journal" in args or journal_reader_mode
    hermes_reader_mode = "--hermes-reader" in args
    hermes_mode = "--hermes" in args or hermes_reader_mode
    unit = next((a.split("=", 1)[1] for a in args if a.startswith("--unit=")), "koi-agent.service")
    default = (READER_SOCK if reader_mode else JOURNAL_SOCK if journal_reader_mode
               else HERMES_SOCK if hermes_reader_mode else AGENT_SOCK)
    path = next((a for a in args if a.startswith("/")), default)

    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(path)
    except PermissionError:
        print("negado pelas permissões do socket (esperado para usuário sem acesso)" if expect_denied else "FALHA: sem permissão")
        return 0 if expect_denied else 1
    f = s.makefile("rwb")

    def call(op: str, params: dict | None = None) -> dict | None:
        try:
            f.write(json.dumps({"id": "s1", "op": op, "params": params or {}}).encode() + b"\n")
            f.flush()
            line = f.readline()
        except (ConnectionResetError, BrokenPipeError):
            return None  # o servidor fecha a conexão de quem não está autorizado
        return json.loads(line) if line else None

    if hermes_mode:
        first = call("hermes.events", {"since_seconds": 86400})
    elif journal_mode:
        first = call("journal.unit_logs", {"unit": unit, "lines": 5})
    else:
        first = call("docker.info" if docker_mode else "system.info")
    if first is None:
        print("conexão encerrada pelo servidor (SO_PEERCRED recusou)" if expect_denied else "FALHA: o servidor fechou a conexão")
        return 0 if expect_denied else 1
    if expect_denied:
        print("FALHA: o servidor respondeu a um cliente que deveria ser barrado")
        return 1

    ok = True
    if hermes_mode:
        print("hermes.events:", first["ok"], first.get("error") or "")
        ok &= first["ok"]
        if first["ok"]:
            r = first["result"]
            kinds: dict[str, int] = {}
            for e in r["events"]:
                kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
            leaked = {k for e in r["events"] for k in e} - HERMES_FIELDS
            print("hermes 24h:", kinds or "nenhum evento", "| modelo:", r["model"], "| provedor:", r["provider"],
                  "| não reconhecidas:", r["unknown"], "| arquivos:", r["files"], "| campos extras:", sorted(leaked) or "nenhum")
            ok &= not leaked
        for op in ("hermes.raw", "shell.exec"):
            bad = call(op, {})
            print(f"{op}:", bad and bad["error"]["code"])
            ok &= bool(bad and not bad["ok"] and bad["error"]["code"] == "unknown_op")
        if hermes_reader_mode:
            other = call("system.snapshot")
            print("system.snapshot no leitor:", other and other["error"]["code"])
            ok &= bool(other and other["error"]["code"] == "unknown_op")
    elif journal_mode:
        print(f"journal.unit_logs {unit}:", first["ok"], first.get("error") or "")
        ok &= first["ok"]
        if first["ok"]:
            entries = first["result"]["entries"]
            leaked = {k for e in entries for k in e} - JOURNAL_FIELDS
            print("linhas:", len(entries), "| última:", entries[-1]["text"][:80] if entries else "-",
                  "| campos extras:", sorted(leaked) or "nenhum")
            # sem o grupo systemd-journal o journalctl não falha: só volta vazio
            ok &= bool(entries) and not leaked
        ssh = call("journal.ssh_events", {"since_seconds": 86400, "limit": 5000})
        ok &= bool(ssh and ssh["ok"])
        if ssh and ssh["ok"]:
            r = ssh["result"]
            kinds: dict[str, int] = {}
            for e in r["events"]:
                kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
            leaked = {k for e in r["events"] for k in e} - {"ts", "kind", "user", "user_valid", "ip", "port", "method"}
            print("ssh 24h:", kinds or "nenhum evento", "| não reconhecidas:", r["unparsed"], "| truncado:", r["truncated"],
                  "| campos extras:", sorted(leaked) or "nenhum")
            ok &= not leaked
        elif ssh:
            print("journal.ssh_events:", ssh["error"])
        ufw = call("journal.ufw_blocks", {"since_seconds": 3600, "limit": 5000})
        ok &= bool(ufw and ufw["ok"])
        if ufw and ufw["ok"]:
            r = ufw["result"]
            leaked = {k for e in r["events"] for k in e} - {"ts", "src", "dst", "proto", "dport", "iface"}
            ports: dict = {}
            for e in r["events"]:
                ports[e["dport"]] = ports.get(e["dport"], 0) + 1
            top = sorted(ports.items(), key=lambda x: -x[1])[:5]
            print("ufw 1h:", len(r["events"]), "bloqueios | portas mais batidas:", top, "| não reconhecidas:", r["unparsed"],
                  "| campos extras:", sorted(leaked) or "nenhum")
            ok &= not leaked
        elif ufw:
            print("journal.ufw_blocks:", ufw["error"])
        for op, params in (("journal.raw", {"unit": unit}), ("shell.exec", {"cmd": "id"})):
            bad = call(op, params)
            print(f"{op}:", bad and bad["error"]["code"])
            ok &= bool(bad and not bad["ok"] and bad["error"]["code"] == "unknown_op")
        bad = call("journal.unit_logs", {"unit": "--since=1970.service"})
        print("journal.unit_logs com unit hostil:", bad and bad["error"]["code"])
        ok &= bool(bad and bad["error"]["code"] == "invalid_params")
        if journal_reader_mode:
            other = call("system.snapshot")  # o leitor não executa operações de sistema
            print("system.snapshot no leitor:", other and other["error"]["code"])
            ok &= bool(other and other["error"]["code"] == "unknown_op")
    elif docker_mode:
        print("docker.info:", first["ok"], (first.get("result") or {}).get("version"), first.get("error") or "")
        ok &= first["ok"]
        listing = call("docker.containers.list")
        ok &= bool(listing and listing["ok"])
        if listing and listing["ok"]:
            print("containers:", [(c["name"], c["state"], c["health"]) for c in listing["result"]])
            dump = json.dumps(listing["result"])
            for forbidden in ('"Env"', '"Cmd"', '"Entrypoint"', '"Binds"', '"Source"'):
                if forbidden in dump:
                    print("FALHA: campo proibido na saída:", forbidden)
                    ok = False
        for op in ("docker.containers.kill", "docker.containers.exec", "shell.exec"):
            bad = call(op, {"ref": "x"})
            print(f"{op}:", bad and bad["error"]["code"])
            ok &= bool(bad and not bad["ok"] and bad["error"]["code"] == "unknown_op")
        if reader_mode:
            other = call("system.snapshot")  # o reader não executa operações de sistema
            print("system.snapshot no reader:", other and other["error"]["code"])
            ok &= bool(other and other["error"]["code"] == "unknown_op")
    else:
        print("info:", first["ok"], first.get("result", {}).get("os"))
        ok &= first["ok"]
        snap = call("system.snapshot")
        ok &= bool(snap and snap["ok"])
        if snap and snap["ok"]:
            d = snap["result"]
            print("snapshot: cpu", d["cpu"]["percent"], "mem", d["memory"]["percent"], "discos", [x["mountpoint"] for x in d["disks"]])
        procs = call("processes.list")
        ok &= bool(procs and procs["ok"])
        if procs and procs["ok"]:
            plist = procs["result"]["processes"]
            leaked = {k for p in plist for k in p} - {
                "pid", "ppid", "name", "exe_name", "user", "status", "cpu_percent", "mem_rss",
                "mem_percent", "threads", "create_time", "cpu_time"}
            print("processes:", len(plist), "zumbis", sum(p["status"] == "zombie" for p in plist),
                  "campos extras", sorted(leaked) or "nenhum")
            ok &= not leaked
        svcs = call("services.list")
        ok &= bool(svcs and svcs["ok"])
        if svcs and svcs["ok"]:
            slist = svcs["result"]["services"]
            leaked = {k for x in slist for k in x} - {
                "unit", "description", "load", "active", "sub", "enabled", "main_pid", "exit_code", "exit_status",
                "result", "restarts", "active_since", "inactive_since", "triggered_by"}
            print("services:", len(slist), "com falha", sum(x["active"] == "failed" for x in slist),
                  "campos extras", sorted(leaked) or "nenhum")
            ok &= not leaked
        elif svcs:
            print("services.list:", svcs["error"])
        bad_svc = call("services.list", {"unit": "ssh.service"})
        print("services.list com params:", bad_svc and bad_svc["error"]["code"])
        ok &= bool(bad_svc and bad_svc["error"]["code"] == "invalid_params")
        bad_params = call("processes.list", {"pid": 1})
        print("processes.list com params:", bad_params and bad_params["error"]["code"])
        ok &= bool(bad_params and bad_params["error"]["code"] == "invalid_params")
        bad = call("shell.exec", {"cmd": "id"})
        print("op fora da allowlist:", bad and bad["error"]["code"])
        ok &= bool(bad and not bad["ok"] and bad["error"]["code"] == "unknown_op")
    print("RESULTADO:", "ok" if ok else "FALHA")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
