"""Liga cada operação do contrato a uma função local.

Uma operação só roda se estiver em ``koi_shared.OPS``, pertencer ao serviço
deste processo *e* tiver handler aqui. Os parâmetros são validados de novo com
o modelo do contrato: nenhum servidor confia em quem está do outro lado do socket.
"""

from collections.abc import Callable
from typing import Any

from koi_shared import OPS
from pydantic import BaseModel, ValidationError

Handler = Callable[[BaseModel], Any]


class OpError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ContractRegistry:
    """Base comum do koi-agent e do koi-docker-reader."""

    def __init__(self, handlers: dict[str, Handler]) -> None:
        missing = set(handlers) - set(OPS)
        if missing:
            raise RuntimeError(f"handlers sem contrato: {sorted(missing)}")
        self._handlers = handlers

    def resolve(self, op: str, raw_params: dict) -> tuple[Handler, BaseModel]:
        spec = OPS.get(op)
        handler = self._handlers.get(op)
        if spec is None or handler is None:
            raise OpError("unknown_op", f"operação não permitida: {op}")
        if spec.mutating:
            # defesa extra: nesta fase nenhum servidor executa operação mutável
            raise OpError("unknown_op", f"operação não permitida: {op}")
        try:
            params = spec.params.model_validate(raw_params)
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(map(str, err['loc'])) or 'params'}: {err['msg']}" for err in exc.errors(include_input=False)
            )
            raise OpError("invalid_params", detail) from exc
        return handler, params


class Registry(ContractRegistry):
    """koi-agent: operações de sistema locais; docker.*, journal.* e hermes.* só encaminhadas aos leitores."""

    def __init__(self, docker_reader_socket: str = "/run/koi-docker/reader.sock",
                 journal_reader_socket: str = "/run/koi-journal/reader.sock",
                 hermes_reader_socket: str = "/run/koi-hermes/reader.sock") -> None:
        # import local: o coletor puxa psutil, que o reader não precisa carregar
        from koi_agent.collectors.net import ListeningCollector
        from koi_agent.collectors.processes import ProcessCollector
        from koi_agent.collectors.services import ServiceCollector
        from koi_agent.collectors.system import SystemCollector
        from koi_agent.operations.docker_forward import ReaderForwarder

        self.system = SystemCollector()
        self.processes = ProcessCollector()
        self.services = ServiceCollector()
        self.net = ListeningCollector()
        docker = ReaderForwarder(docker_reader_socket)
        journal = ReaderForwarder(journal_reader_socket, prefix="journal", label="leitor do journal")
        hermes = ReaderForwarder(hermes_reader_socket, prefix="hermes", label="leitor do Hermes")
        handlers: dict[str, Handler] = {
            "agent.ping": lambda _p: {"pong": True},
            "system.info": lambda _p: self.system.info(),
            "system.snapshot": lambda _p: self.system.snapshot(),
            "processes.list": lambda _p: self.processes.list(),
            "services.list": lambda _p: self.services.list(),
            "net.listening": lambda _p: self.net.list(),
        }
        for name, spec in OPS.items():
            if spec.service == "docker":
                handlers[name] = docker.handler(name)
            elif spec.service == "journal":
                handlers[name] = journal.handler(name)
            elif spec.service == "hermes":
                handlers[name] = hermes.handler(name)
        super().__init__(handlers)
