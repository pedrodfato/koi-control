"""Cliente do host-agent. É o único caminho da API até o sistema operacional."""

import asyncio
import json
from typing import Any

from koi_shared import MAX_RESPONSE_BYTES, OPS, AgentRequest, AgentResponse
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.security import new_id


class AgentError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# Cadeia de timeouts, de dentro para fora: Docker 10 s < agent->reader 12 s <
# handler do agent 15 s < API 18 s. Assim o erro chega tipado de quem falhou.
DOCKER_OP_TIMEOUT = 18.0


class AgentClient:
    def __init__(self, socket_path: str | None = None, timeout: float = 10.0) -> None:
        self.socket_path = socket_path or get_settings().agent_socket
        self.timeout = timeout

    async def call(self, op: str, params: dict[str, Any] | None = None) -> Any:
        spec = OPS.get(op)
        if spec is None:
            raise AgentError("unknown_op", f"operação não permitida: {op}")
        # valida aqui também: erro de validação nunca chega ao host
        try:
            validated = spec.params.model_validate(params or {})
        except ValidationError as exc:
            raise AgentError("invalid_params", str(exc)) from exc

        request = AgentRequest(id=new_id(), op=op, params=validated.model_dump(mode="json"))
        timeout = DOCKER_OP_TIMEOUT if spec.service == "docker" else self.timeout
        try:
            return await asyncio.wait_for(self._roundtrip(request), timeout=timeout)
        except TimeoutError as exc:
            raise AgentError("timeout", "o agent não respondeu a tempo") from exc
        except (FileNotFoundError, ConnectionRefusedError, PermissionError) as exc:
            raise AgentError("unavailable", "agent indisponível") from exc
        except (asyncio.LimitOverrunError, ValueError) as exc:  # linha acima do limite
            raise AgentError("bad_response", "resposta do agent acima do limite") from exc

    async def _roundtrip(self, request: AgentRequest) -> Any:
        reader, writer = await asyncio.open_unix_connection(self.socket_path, limit=MAX_RESPONSE_BYTES)
        try:
            writer.write(request.model_dump_json().encode() + b"\n")
            await writer.drain()
            line = await reader.readline()
        finally:
            writer.close()
        if not line:
            raise AgentError("unavailable", "o agent fechou a conexão")
        try:
            response = AgentResponse.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise AgentError("bad_response", "resposta inválida do agent") from exc
        if response.id != request.id:
            raise AgentError("bad_response", "id da resposta não confere")
        if not response.ok:
            err = response.error
            raise AgentError(err.code if err else "error", err.message if err else "erro desconhecido")
        return response.result


_client: AgentClient | None = None


def get_agent() -> AgentClient:
    global _client
    if _client is None:
        _client = AgentClient()
    return _client
