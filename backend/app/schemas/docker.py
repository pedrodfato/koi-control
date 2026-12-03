"""Respostas do módulo Docker. Também são a allowlist de saída da API: qualquer
campo que o agent/reader mande a mais (por defeito ou comprometimento) é descartado."""

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    # extra="ignore": campos a mais somem; tipos errados falham a validação
    model_config = ConfigDict(extra="ignore")


class PortOut(_Out):
    container_port: str | None = None
    protocol: str | None = None
    host_ip: str | None = None
    host_port: str | None = None


class MountOut(_Out):
    type: str | None = None
    destination: str | None = None
    rw: bool = False
    name: str | None = None


class StatsOut(_Out):
    cpu_percent: float = 0.0
    mem_used: float = 0.0
    mem_limit: float = 0.0
    mem_percent: float = 0.0
    net_rx_bps: float = 0.0
    net_tx_bps: float = 0.0
    blk_read_bps: float = 0.0
    blk_write_bps: float = 0.0
    pids: int = 0


class ContainerOut(_Out):
    id: str | None = None
    name: str
    image: str | None = None
    state: str | None = None
    running: bool = False
    health: str = "-"
    started_at: str | None = None
    restart_count: int = 0
    restart_policy: str | None = None
    ports: list[PortOut] = []
    networks: list[str] = []
    compose_project: str | None = None
    compose_service: str | None = None
    stats: StatsOut | None = None


class ContainerDetailOut(ContainerOut):
    image_id: str | None = None
    created: str | None = None
    finished_at: str | None = None
    exit_code: int | None = None
    health_failing_streak: int | None = None
    mounts: list[MountOut] = []
    limits: dict[str, int | None] = {}


class DockerInfoOut(_Out):
    version: str | None = None
    api_version: str | None = None
    os: str | None = None
    arch: str | None = None
    images: int | None = None
    storage_driver: str | None = None
    cgroup_version: str | None = None
    ncpu: int | None = None
    mem_total: int | None = None


class DockerSummaryOut(_Out):
    available: bool
    error: str | None = None
    ts: float | None = None
    info: DockerInfoOut | None = None
    total: int = 0
    running: int = 0
    stopped: int = 0
    unhealthy: int = 0


class ContainersOut(_Out):
    available: bool
    error: str | None = None
    ts: float | None = None
    containers: list[ContainerOut] = []


class ImageOut(_Out):
    id: str | None = None
    tags: list[str] = []
    size: int | None = None
    created: int | None = None
    containers: int | None = None
    dangling: bool = False


class LogLineOut(_Out):
    stream: str
    ts: str | None = None
    text: str


class LogsOut(_Out):
    id: str | None = None
    name: str
    tail: int = 0
    since_seconds: int = 0
    truncated: bool = False
    lines: list[LogLineOut] = []


def validate_or_none(model: type[BaseModel], data: object) -> dict | None:
    """Valida um item vindo do agent; devolve None se ele não respeitar o esquema."""
    try:
        return model.model_validate(data).model_dump(mode="json")
    except ValueError:
        return None
