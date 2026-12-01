"""Liga cada operação do contrato a uma função local.

Uma operação só roda se estiver em ``koi_shared.OPS`` *e* tiver handler aqui.
Os parâmetros são validados de novo com o modelo do contrato, mesmo que a API
já tenha validado: o agent não confia em quem está do outro lado do socket.
"""

from collections.abc import Callable
from typing import Any

from koi_shared import OPS
from pydantic import BaseModel, ValidationError

from koi_agent.collectors.system import SystemCollector


class OpError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


Handler = Callable[[BaseModel], Any]


class Registry:
    def __init__(self) -> None:
        self.system = SystemCollector()
        self._handlers: dict[str, Handler] = {
            "agent.ping": lambda _p: {"pong": True},
            "system.info": lambda _p: self.system.info(),
            "system.snapshot": lambda _p: self.system.snapshot(),
        }
        missing = set(self._handlers) - set(OPS)
        if missing:
            raise RuntimeError(f"handlers sem contrato: {sorted(missing)}")

    def resolve(self, op: str, raw_params: dict) -> tuple[Handler, BaseModel]:
        spec = OPS.get(op)
        handler = self._handlers.get(op)
        if spec is None or handler is None:
            raise OpError("unknown_op", f"operação não permitida: {op}")
        try:
            params = spec.params.model_validate(raw_params)
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(map(str, err['loc'])) or 'params'}: {err['msg']}" for err in exc.errors(include_input=False)
            )
            raise OpError("invalid_params", detail) from exc
        return handler, params
