import os
from dataclasses import dataclass, field


def _int_set(raw: str | None) -> frozenset[int]:
    if not raw:
        return frozenset()
    return frozenset(int(part) for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class AgentConfig:
    socket_path: str = "/run/koi/agent.sock"
    # grupo dono do socket (chmod 0660). None = não altera o dono.
    socket_group: str | None = None
    # quem pode falar com o agent, conferido via SO_PEERCRED
    allowed_uids: frozenset[int] = field(default_factory=frozenset)
    allowed_gids: frozenset[int] = field(default_factory=frozenset)
    idle_timeout: float = 30.0
    op_timeout: float = 15.0

    @classmethod
    def from_env(cls) -> "AgentConfig":
        return cls(
            socket_path=os.environ.get("KOI_AGENT_SOCKET", cls.socket_path),
            socket_group=os.environ.get("KOI_AGENT_SOCKET_GROUP") or None,
            allowed_uids=_int_set(os.environ.get("KOI_AGENT_ALLOWED_UIDS")),
            allowed_gids=_int_set(os.environ.get("KOI_AGENT_ALLOWED_GIDS")),
        )
