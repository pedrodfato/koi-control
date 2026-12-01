"""Cliente HTTP mínimo para o socket do Docker. SOMENTE GET.

Não existe parâmetro de método: a única chamada possível é GET. Cada caminho
tem de casar com um template da allowlist, e cada query só aceita as chaves
previstas para aquele caminho. Qualquer outra coisa é erro de programação e
falha antes de tocar o socket.
"""

import http.client
import json
import re
import socket
from typing import Any
from urllib.parse import quote, urlencode

DOCKER_SOCKET = "/var/run/docker.sock"
MAX_JSON_BYTES = 8 << 20
MAX_LOG_BYTES = 4 << 20

_REF = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}"

# caminho -> chaves de query permitidas
_ALLOWED: list[tuple[re.Pattern[str], frozenset[str]]] = [
    (re.compile(r"^/version$"), frozenset()),
    (re.compile(r"^/info$"), frozenset()),
    (re.compile(r"^/containers/json$"), frozenset({"all"})),
    (re.compile(rf"^/containers/{_REF}/json$"), frozenset()),
    (re.compile(rf"^/containers/{_REF}/stats$"), frozenset({"stream"})),
    (re.compile(rf"^/containers/{_REF}/logs$"), frozenset({"stdout", "stderr", "tail", "since", "timestamps"})),
    (re.compile(r"^/images/json$"), frozenset()),
]


class DockerAPIError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def container_path(ref: str, suffix: str) -> str:
    # o ref já foi validado pelo contrato; quote(safe="") é a segunda barreira
    return f"/containers/{quote(ref, safe='')}/{suffix}"


def check_allowed(path: str, query: dict[str, Any]) -> None:
    for pattern, keys in _ALLOWED:
        if pattern.match(path):
            extra = set(query) - keys
            if extra:
                raise ValueError(f"query não permitida em {path}: {sorted(extra)}")
            for value in query.values():
                if not isinstance(value, int):  # bool é subclasse de int
                    raise ValueError("valores de query precisam ser inteiros ou booleanos")
            return
    raise ValueError(f"caminho fora da allowlist: {path!r}")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class DockerClient:
    def __init__(self, socket_path: str = DOCKER_SOCKET, timeout: float = 10.0) -> None:
        self.socket_path = socket_path
        self.timeout = timeout

    def get_raw(self, path: str, query: dict[str, Any] | None = None, limit: int | None = None) -> tuple[bytes, str, bool]:
        """GET. Devolve (corpo, content-type, truncado). Corta em ``limit`` bytes."""
        limit = MAX_JSON_BYTES if limit is None else limit
        query = query or {}
        check_allowed(path, query)
        target = path + ("?" + urlencode({k: int(v) for k, v in query.items()}) if query else "")
        conn = _UnixConnection(self.socket_path, self.timeout)
        try:
            try:
                conn.request("GET", target, headers={"Host": "docker", "Accept": "application/json"})
                resp = conn.getresponse()
            except (FileNotFoundError, ConnectionRefusedError, PermissionError) as exc:
                raise DockerAPIError("docker_unavailable", "socket do Docker indisponível") from exc
            except TimeoutError as exc:
                raise DockerAPIError("docker_timeout", "o Docker não respondeu a tempo") from exc
            except OSError as exc:
                raise DockerAPIError("docker_unavailable", "falha ao falar com o Docker") from exc
            body = resp.read(limit + 1)
            truncated = len(body) > limit
            if resp.status == 404:
                raise DockerAPIError("not_found", "container ou recurso não encontrado")
            if resp.status != 200:
                raise DockerAPIError("docker_error", f"o Docker respondeu HTTP {resp.status}")
            return body[:limit], resp.getheader("Content-Type", ""), truncated
        finally:
            conn.close()

    def get_json(self, path: str, query: dict[str, Any] | None = None) -> Any:
        body, _ctype, truncated = self.get_raw(path, query)
        if truncated:
            raise DockerAPIError("too_large", "resposta do Docker acima do limite")
        try:
            return json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise DockerAPIError("bad_response", "JSON inválido do Docker") from exc
