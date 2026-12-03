"""Tipos validados reutilizados pelas operações.

Tudo que um dia vira argumento de processo (nome de unit, id de container, PID)
passa por aqui. A regra é allowlist: o padrão descreve o que é aceito, não o que
é proibido. Nenhum desses valores pode começar com "-", então nunca viram flag.
"""

from typing import Annotated

from pydantic import Field, StringConstraints

# foo.service, foo@bar.service, systemd-journald.socket ...
SystemdUnit = Annotated[
    str,
    StringConstraints(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9:_.@-]{0,200}\.(service|socket|timer|target|mount|path)$",
        max_length=256,
    ),
]

# serviços e sockets do módulo Services (agent valida a saída do systemctl, API valida a entrada)
SERVICE_UNIT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9:_.@-]{0,200}\.(service|socket)$"
ServiceUnit = Annotated[str, StringConstraints(pattern=SERVICE_UNIT_PATTERN, max_length=256)]

# logs do journal: teto de linhas e janela de até 7 dias (sem follow)
JournalLines = Annotated[int, Field(ge=1, le=500)]
JournalSinceSeconds = Annotated[int, Field(ge=0, le=604_800)]

# eventos de SSH: janela de 1 min a 7 dias e teto de linhas lidas do journal
SshSinceSeconds = Annotated[int, Field(ge=60, le=604_800)]
SshLimit = Annotated[int, Field(ge=1, le=5000)]

# id curto/longo do Docker ou nome de container (regra do próprio Docker)
ContainerRef = Annotated[
    str,
    StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$", max_length=128),
]

# PID 1 (init) nunca é alvo; limite superior é o pid_max do kernel (2^22)
Pid = Annotated[int, Field(gt=1, le=4_194_304)]

# usado por operações que leem logs
LogLines = Annotated[int, Field(ge=1, le=5000)]

# logs do Docker: teto de linhas e janela de tempo (sem follow nesta fase)
LogTail = Annotated[int, Field(ge=1, le=1000)]
LogSinceSeconds = Annotated[int, Field(ge=0, le=86_400)]
