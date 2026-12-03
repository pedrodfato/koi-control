"""Registro de operações: a allowlist única do sistema.

A API só envia operações que estão aqui. Quem executa depende de ``service``:
- "agent":  o koi-agent executa localmente (sem privilégios);
- "docker": o koi-agent só encaminha para o koi-docker-reader, que é o único
            processo com acesso ao socket do Docker;
- "journal": o koi-agent só encaminha para o koi-journal-reader, que é o único
             processo com o grupo systemd-journal (lê o journal inteiro);
- "hermes":  o koi-agent só encaminha para o koi-hermes-reader, que só enxerga a
             pasta de logs do Hermes (montada só leitura) e devolve eventos sem conteúdo.
Qualquer outro nome é rejeitado na API, no agent e no reader.

Nesta fase NENHUMA operação Docker é mutável (test_docker_contract garante).
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from koi_shared.validators import (
    ContainerRef,
    JournalLines,
    JournalSinceSeconds,
    LogSinceSeconds,
    LogTail,
    ServiceUnit,
    SshLimit,
    SshSinceSeconds,
)

Role = Literal["admin", "viewer"]
Service = Literal["agent", "docker", "journal", "hermes"]


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContainerParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: ContainerRef


class StatsParams(BaseModel):
    """Sem ``ref``: estatísticas de todos os containers em execução."""

    model_config = ConfigDict(extra="forbid")

    ref: ContainerRef | None = None


class LogsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: ContainerRef
    tail: LogTail = 200
    since_seconds: LogSinceSeconds = 0  # 0 = sem filtro de tempo


class UnitLogsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit: ServiceUnit
    lines: JournalLines = 200
    since_seconds: JournalSinceSeconds = 0  # 0 = sem filtro de tempo


class SshEventsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since_seconds: SshSinceSeconds = 3600
    limit: SshLimit = 5000


class UfwBlocksParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since_seconds: SshSinceSeconds = 3600
    limit: SshLimit = 5000


class HermesEventsParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since_seconds: SshSinceSeconds = 3600


@dataclass(frozen=True)
class OpSpec:
    name: str
    params: type[BaseModel]
    mutating: bool
    min_role: Role
    service: Service
    description: str


_SPECS = [
    OpSpec("agent.ping", NoParams, False, "viewer", "agent", "Verifica se o agent responde"),
    OpSpec("system.info", NoParams, False, "viewer", "agent", "Hostname, SO, kernel, CPU"),
    OpSpec("system.snapshot", NoParams, False, "viewer", "agent", "CPU, RAM, disco, rede, uptime, temperatura"),
    # só /proc; o agent nunca lê cmdline, environ nem cwd (costumam carregar segredos)
    OpSpec("processes.list", NoParams, False, "viewer", "agent", "Processos: PID, usuário, CPU, RAM, estado, threads"),
    # systemctl com argumentos fixos no agent; nenhum nome de unit vem de fora
    OpSpec("services.list", NoParams, False, "viewer", "agent", "Serviços systemd: estado, inicialização, reinícios"),
    # /proc/net/{tcp,udp}[6]: portas em escuta, sem o processo dono (isso exigiria root)
    OpSpec("net.listening", NoParams, False, "viewer", "agent", "Portas TCP/UDP em escuta"),
    OpSpec("docker.info", NoParams, False, "viewer", "docker", "Versão e contagens do Docker"),
    OpSpec("docker.containers.list", NoParams, False, "viewer", "docker", "Containers (todos), estado e health"),
    OpSpec("docker.containers.inspect", ContainerParams, False, "viewer", "docker", "Detalhe filtrado de um container"),
    OpSpec("docker.containers.stats", StatsParams, False, "viewer", "docker", "CPU, memória, rede, disco, PIDs"),
    # logs podem conter dados sensíveis: só admin, e a API audita cada leitura
    OpSpec("docker.containers.logs", LogsParams, False, "admin", "docker", "Logs recentes (tail), sem follow"),
    OpSpec("docker.images.list", NoParams, False, "viewer", "docker", "Imagens, tamanho e uso"),
    # logs podem conter dados sensíveis: só admin, e a API audita cada leitura
    OpSpec("journal.unit_logs", UnitLogsParams, False, "admin", "journal", "Logs recentes de um serviço, sem follow"),
    # só eventos estruturados (tipo, usuário, IP, porta, método), nunca a linha bruta
    OpSpec("journal.ssh_events", SshEventsParams, False, "admin", "journal", "Logins e falhas de SSH estruturados"),
    # bloqueios do UFW no log do kernel: só origem, destino, protocolo e portas
    OpSpec("journal.ufw_blocks", UfwBlocksParams, False, "admin", "journal", "Bloqueios do firewall (UFW) estruturados"),
    # eventos do Hermes classificados a partir dos logs dele: nunca texto, usuário, chat ou sessão
    OpSpec("hermes.events", HermesEventsParams, False, "admin", "hermes", "Atividade e saúde do Hermes, sem conteúdo"),
]

OPS: dict[str, OpSpec] = {spec.name: spec for spec in _SPECS}
