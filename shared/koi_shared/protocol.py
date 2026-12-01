"""Protocolo de fio entre API e host-agent.

Uma requisição por linha (JSON + "\\n") sobre o Unix socket; uma resposta por linha.
Nada aqui carrega comando de shell: só o nome de uma operação registrada em
``koi_shared.ops.OPS`` e parâmetros que o próprio modelo da operação valida.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MAX_FRAME_BYTES = 1 << 20  # 1 MiB por linha de REQUISIÇÃO
# respostas podem ser maiores (lista de containers, logs filtrados); continuam limitadas
MAX_RESPONSE_BYTES = 4 << 20

REQUEST_ID_PATTERN = r"^[A-Za-z0-9-]{1,64}$"
OP_NAME_PATTERN = r"^[a-z]+(\.[a-z_]+){1,3}$"


class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=REQUEST_ID_PATTERN)
    op: str = Field(pattern=OP_NAME_PATTERN, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


class ErrorBody(BaseModel):
    code: str
    message: str


class AgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    ok: bool
    result: Any = None
    error: ErrorBody | None = None
