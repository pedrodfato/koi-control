"""Servidores falsos para os testes: um dockerd e um koi-docker-reader."""

import json
import socket
import socketserver
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler

SECRET = "SEGREDO-PLANTADO-6f1c"  # nunca pode aparecer em nenhuma saída


def mux(stream: int, payload: bytes) -> bytes:
    return bytes([stream, 0, 0, 0]) + struct.pack(">I", len(payload)) + payload


def inspect_fixture(cid: str, name: str, *, health: bool = True, tty: bool = False) -> dict:
    state = {"Status": "running", "Running": True, "ExitCode": 0, "StartedAt": "2026-12-01T14:19:33.6Z",
             "FinishedAt": "0001-01-01T00:00:00Z"}
    if health:
        state["Health"] = {"Status": "healthy", "FailingStreak": 0,
                           "Log": [{"ExitCode": 0, "Output": f"token={SECRET}"}]}
    return {
        "Id": cid, "Name": f"/{name}", "Created": "2026-12-01T13:00:00Z", "Image": "sha256:" + "a" * 64,
        "RestartCount": 0, "Path": "/bin/run", "Args": [f"--password={SECRET}"],
        "State": state,
        "Config": {"Image": "hermes-hermes", "Tty": tty, "Env": [f"TELEGRAM_TOKEN={SECRET}", "PATH=/usr/bin"],
                   "Cmd": ["gateway", "run", f"--key={SECRET}"], "Entrypoint": [f"/{SECRET}"],
                   "Labels": {"com.docker.compose.project": "hermes", "com.docker.compose.service": "hermes",
                              "secret.token": SECRET, "com.docker.compose.project.config_files": f"/home/{SECRET}"}},
        "HostConfig": {"Binds": [f"/home/pedro/{SECRET}:/opt/data"], "Memory": 0, "NanoCpus": 0, "PidsLimit": None,
                       "RestartPolicy": {"Name": "unless-stopped"}},
        "Mounts": [{"Type": "bind", "Source": f"/home/pedro/{SECRET}", "Destination": "/opt/data", "RW": True},
                   {"Type": "volume", "Name": "dados", "Source": f"/var/lib/docker/volumes/{SECRET}",
                    "Destination": "/data", "RW": False}],
        "NetworkSettings": {"Ports": {"8642/tcp": None, "80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]},
                            "Networks": {"hermes_default": {"NetworkID": "n1", "IPAddress": "172.18.0.2"}}},
    }


STATS_V2 = {
    "id": "c1" * 32, "name": "/hermes",
    "cpu_stats": {"cpu_usage": {"total_usage": 2_000_000_000}, "system_cpu_usage": 20_000_000_000, "online_cpus": 2},
    "precpu_stats": {"cpu_usage": {"total_usage": 1_000_000_000}, "system_cpu_usage": 10_000_000_000},
    "memory_stats": {"usage": 300 << 20, "limit": 1 << 30, "stats": {"inactive_file": 100 << 20}},
    "networks": {"eth0": {"rx_bytes": 1000, "tx_bytes": 500}, "eth1": {"rx_bytes": 24, "tx_bytes": 12}},
    "blkio_stats": {"io_service_bytes_recursive": [{"op": "read", "value": 4096}, {"op": "write", "value": 8192}]},
    "pids_stats": {"current": 7},
}


class FakeDockerd:
    """HTTP sobre Unix socket. Registra (método, caminho, query) de cada requisição."""

    def __init__(self, path: str, routes: dict | None = None) -> None:
        self.path = path
        self.requests: list[tuple[str, str]] = []
        self.routes = routes if routes is not None else self.default_routes()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silencioso
                pass

            def address_string(self):
                return "unix"

            def _any(self):
                fake.requests.append((self.command, self.path))
                route = fake.routes.get(self.path.split("?", 1)[0])
                if route is None:
                    return self._send(404, b'{"message":"no such"}')
                status, body, ctype, delay = route if len(route) == 4 else (*route, 0)
                if delay:
                    time.sleep(delay)
                self._send(status, body if isinstance(body, bytes) else json.dumps(body).encode(), ctype)

            def _send(self, status, body, ctype="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_DELETE = do_PUT = _any

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = Server(path, Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @staticmethod
    def default_routes() -> dict:
        c1, c2 = "c1" * 32, "c2" * 32
        logs = (mux(1, b"2026-12-01T19:00:00.000000000Z \x1b[32mOK\x1b[0m iniciado\n")
                + mux(2, b"2026-12-01T19:00:01.000000000Z erro \xff\xfe bytes ruins\x07\n"))
        return {
            "/version": (200, {"Version": "29.10.1", "ApiVersion": "1.56", "Os": "linux", "Arch": "amd64"}, "application/json"),
            "/info": (200, {"Containers": 2, "ContainersRunning": 2, "Images": 3, "Driver": "overlay2",
                            "CgroupVersion": "2", "NCPU": 4, "MemTotal": 8 << 30,
                            "RegistryConfig": {"Mirrors": [SECRET]}, "Name": "vps"}, "application/json"),
            "/containers/json": (200, [{"Id": c1}, {"Id": c2}], "application/json"),
            f"/containers/{c1}/json": (200, inspect_fixture(c1, "hermes"), "application/json"),
            f"/containers/{c2}/json": (200, inspect_fixture(c2, "sem-health", health=False), "application/json"),
            "/containers/hermes/json": (200, inspect_fixture(c1, "hermes"), "application/json"),
            f"/containers/{c1}/stats": (200, STATS_V2, "application/json"),
            f"/containers/{c2}/stats": (200, {**STATS_V2, "id": c2, "name": "/sem-health"}, "application/json"),
            "/containers/hermes/logs": (200, logs, "application/vnd.docker.multiplexed-stream"),
            "/images/json": (200, [{"Id": "sha256:" + "a" * 64, "RepoTags": ["hermes-hermes:latest"], "Size": 10,
                                    "Created": 1, "Containers": 1, "Labels": {"secret": SECRET}},
                                   {"Id": "sha256:" + "b" * 64, "RepoTags": ["<none>:<none>"], "Size": 5}],
                            "application/json"),
        }

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class FakeReader:
    """Socket que imita (ou sabota) o koi-docker-reader, para testar o agent."""

    def __init__(self, path: str, behavior) -> None:
        self.path = path
        self.behavior = behavior  # função(request_dict) -> bytes | None (None = fecha sem responder)
        self.connections = 0
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(8)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self._stop = False

    def _serve(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                try:
                    out = self.behavior(json.loads(data))
                    if out is not None:
                        conn.sendall(out)
                except (BrokenPipeError, ConnectionResetError, json.JSONDecodeError):
                    pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self._stop = True
        self.sock.close()
