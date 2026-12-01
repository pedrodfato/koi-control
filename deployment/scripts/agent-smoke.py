"""Smoke test do koi-agent pelo socket. Só leitura.

    sudo /opt/koi-control/agent/.venv/bin/python agent-smoke.py            # root: deve funcionar
    python3 agent-smoke.py --expect-denied                                  # usuário comum: deve ser barrado
"""

import json
import socket
import sys

SOCK = "/run/koi/agent.sock"


def main() -> int:
    expect_denied = "--expect-denied" in sys.argv
    path = next((a for a in sys.argv[1:] if a.startswith("/")), SOCK)
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(path)
    except PermissionError:
        print("negado pelas permissões do socket (esperado para usuário fora do grupo koi)" if expect_denied else "FALHA: sem permissão")
        return 0 if expect_denied else 1
    f = s.makefile("rwb")

    def call(req: dict) -> dict | None:
        try:
            f.write(json.dumps(req).encode() + b"\n")
            f.flush()
            line = f.readline()
        except (ConnectionResetError, BrokenPipeError):
            return None  # o agent fecha a conexão de quem não está autorizado
        return json.loads(line) if line else None

    first = call({"id": "s1", "op": "system.info"})
    if first is None:
        print("conexão encerrada pelo agent (SO_PEERCRED recusou)" if expect_denied else "FALHA: agent fechou a conexão")
        return 0 if expect_denied else 1
    if expect_denied:
        print("FALHA: o agent respondeu a um cliente que deveria ser barrado")
        return 1

    ok = True
    print("info:", first["ok"], first.get("result", {}).get("os"))
    ok &= first["ok"]
    snap = call({"id": "s2", "op": "system.snapshot"})
    ok &= bool(snap and snap["ok"])
    if snap and snap["ok"]:
        d = snap["result"]
        print("snapshot: cpu", d["cpu"]["percent"], "mem", d["memory"]["percent"], "discos", [x["mountpoint"] for x in d["disks"]])
    bad = call({"id": "s3", "op": "shell.exec", "params": {"cmd": "id"}})
    print("op fora da allowlist:", bad and bad["error"]["code"])
    ok &= bool(bad and not bad["ok"] and bad["error"]["code"] == "unknown_op")
    print("RESULTADO:", "ok" if ok else "FALHA")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
