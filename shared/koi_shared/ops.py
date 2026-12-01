"""Registro de operações: a allowlist única do sistema.

A API só envia operações que estão aqui, e o agent só executa operações que
estão aqui *e* que ele mesmo implementa. Qualquer outro nome é rejeitado nos
dois lados.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

Role = Literal["admin", "viewer"]


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class OpSpec:
    name: str
    params: type[BaseModel]
    mutating: bool
    min_role: Role
    description: str


_SPECS = [
    OpSpec("agent.ping", NoParams, False, "viewer", "Verifica se o agent responde"),
    OpSpec("system.info", NoParams, False, "viewer", "Hostname, SO, kernel, CPU"),
    OpSpec("system.snapshot", NoParams, False, "viewer", "CPU, RAM, disco, rede, uptime, temperatura"),
]

OPS: dict[str, OpSpec] = {spec.name: spec for spec in _SPECS}
