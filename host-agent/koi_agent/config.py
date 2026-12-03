import os
import pwd
from dataclasses import dataclass, field


def _int_set(raw: str | None) -> frozenset[int]:
    if not raw:
        return frozenset()
    return frozenset(int(part) for part in raw.split(",") if part.strip())


def _user_uids(raw: str | None) -> frozenset[int]:
    # nomes resolvidos na inicialização: usuário inexistente derruba o serviço
    if not raw:
        return frozenset()
    return frozenset(pwd.getpwnam(name.strip()).pw_uid for name in raw.split(",") if name.strip())


@dataclass(frozen=True)
class AgentConfig:
    """Configuração de um servidor de operações (koi-agent, koi-docker-reader ou koi-journal-reader)."""

    socket_path: str = "/run/koi/agent.sock"
    # grupo dono do socket (chmod 0660). None = não altera o dono.
    socket_group: str | None = None
    # quem pode falar com o servidor, conferido via SO_PEERCRED
    allowed_uids: frozenset[int] = field(default_factory=frozenset)
    allowed_gids: frozenset[int] = field(default_factory=frozenset)
    idle_timeout: float = 30.0
    op_timeout: float = 15.0
    # só o koi-agent: para onde encaminhar as operações docker.*
    docker_reader_socket: str = "/run/koi-docker/reader.sock"
    # só o koi-agent: para onde encaminhar as operações journal.*
    journal_reader_socket: str = "/run/koi-journal/reader.sock"
    # só o koi-agent: para onde encaminhar as operações hermes.*
    hermes_reader_socket: str = "/run/koi-hermes/reader.sock"

    @classmethod
    def from_env(cls, prefix: str = "KOI_AGENT_", default_socket: str | None = None) -> "AgentConfig":
        env = os.environ
        return cls(
            socket_path=env.get(f"{prefix}SOCKET", default_socket or cls.socket_path),
            socket_group=env.get(f"{prefix}SOCKET_GROUP") or None,
            allowed_uids=_int_set(env.get(f"{prefix}ALLOWED_UIDS")) | _user_uids(env.get(f"{prefix}ALLOWED_USERS")),
            allowed_gids=_int_set(env.get(f"{prefix}ALLOWED_GIDS")),
            docker_reader_socket=env.get("KOI_AGENT_DOCKER_READER_SOCKET", cls.docker_reader_socket),
            journal_reader_socket=env.get("KOI_AGENT_JOURNAL_READER_SOCKET", cls.journal_reader_socket),
            hermes_reader_socket=env.get("KOI_AGENT_HERMES_READER_SOCKET", cls.hermes_reader_socket),
        )
