"""Encaminha operações do koi-agent para um leitor isolado (koi-docker-reader ou koi-journal-reader).

O agent NÃO fala com o Docker nem lê o journal: só repassa a operação, já validada,
ao socket do leitor. A resposta é tratada como não confiável: tamanho limitado,
id conferido, formato validado e códigos de erro normalizados (prefixo do leitor).
"""

import json
import re
import socket
import uuid
from typing import Any

from koi_shared import MAX_RESPONSE_BYTES, AgentRequest, AgentResponse
from pydantic import BaseModel, ValidationError

from koi_agent.operations.registry import OpError

_SAFE_CODE = re.compile(r"^[a-z_]{1,40}$")


class ReaderForwarder:
    def __init__(self, socket_path: str, timeout: float = 12.0, prefix: str = "docker",
                 label: str = "leitor do Docker") -> None:
        self.socket_path = socket_path
        self.timeout = timeout
        self.prefix = prefix
        self.label = label

    def handler(self, op: str):
        def forward(params: BaseModel) -> Any:
            return self.call(op, params.model_dump(mode="json"))

        return forward

    def call(self, op: str, params: dict) -> Any:
        request = AgentRequest(id=uuid.uuid4().hex, op=op, params=params)
        try:
            line = self._roundtrip(request.model_dump_json().encode() + b"\n")
        except (FileNotFoundError, ConnectionRefusedError, PermissionError) as exc:
            raise OpError(f"{self.prefix}_unavailable", f"{self.label} indisponível") from exc
        except TimeoutError as exc:
            raise OpError(f"{self.prefix}_timeout", f"{self.label} não respondeu a tempo") from exc
        except OSError as exc:
            raise OpError(f"{self.prefix}_unavailable", f"falha de comunicação com o {self.label}") from exc

        if not line:
            raise OpError(f"{self.prefix}_unavailable", f"o {self.label} fechou a conexão")
        try:
            response = AgentResponse.model_validate(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
            raise OpError(f"{self.prefix}_bad_response", f"resposta inválida do {self.label}") from exc
        if response.id != request.id:
            raise OpError(f"{self.prefix}_bad_response", "id da resposta do leitor não confere")
        if not response.ok:
            err = response.error
            code = err.code if err and _SAFE_CODE.match(err.code) else f"{self.prefix}_error"
            message = (err.message if err else "erro desconhecido")[:300]
            raise OpError(code, message)
        return response.result

    def _roundtrip(self, payload: bytes) -> bytes:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(self.timeout)
            sock.connect(self.socket_path)
            sock.sendall(payload)
            buf = bytearray()
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_RESPONSE_BYTES:
                    raise OpError(f"{self.prefix}_bad_response", "resposta do leitor acima do limite")
            return bytes(buf.split(b"\n", 1)[0])
