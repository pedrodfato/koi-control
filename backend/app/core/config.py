import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from koi_shared.validators import SERVICE_UNIT_PATTERN
from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


MIN_SECRET_LEN = 32


def read_secret_file(path: Path) -> str:
    try:
        st = path.stat()
    except OSError as exc:
        raise ValueError(f"não foi possível ler {path}: {exc.strerror}") from exc
    # grupo pode ler (root:koi 0440); "outros" nunca
    if st.st_mode & 0o007:
        raise ValueError(f"{path} não pode ser acessível por outros usuários (use chmod 0440)")
    return path.read_text(encoding="utf-8").strip()


class Settings(BaseSettings):
    # variável vazia (ex.: KOI_SECRET_KEY_FILE=) conta como ausente, nunca como caminho "."
    model_config = SettingsConfigDict(env_prefix="KOI_", env_file=".env", extra="ignore", env_ignore_empty=True)

    env: Literal["dev", "prod"] = "prod"
    # Em produção o segredo vem SÓ de arquivo (KOI_SECRET_KEY_FILE, montado como
    # secret do Compose), para não aparecer em `docker inspect` nem em /proc/*/environ.
    # KOI_SECRET_KEY direto só é aceito em dev e testes.
    secret_key: SecretStr | None = None
    secret_key_file: Path | None = None

    database_url: str = "sqlite+aiosqlite:///./data/koi.db"
    agent_socket: str = "/run/koi/agent.sock"

    # Origens aceitas em requisições mutáveis e no handshake do WebSocket.
    # Não existe CORS: o front é servido pela mesma origem da API.
    # KOI_ALLOWED_ORIGINS=http://localhost:8443,http://127.0.0.1:8443
    allowed_origins: Annotated[list[str], NoDecode] = ["http://localhost:8443", "http://127.0.0.1:8443"]

    access_ttl_seconds: int = 600
    refresh_ttl_seconds: int = 12 * 3600
    # localhost é "secure context" nos navegadores, então Secure funciona mesmo via túnel http
    cookie_secure: bool = True

    login_max_failures: int = 5
    lockout_base_seconds: int = 60
    lockout_max_seconds: int = 3600

    poll_interval_seconds: float = 2.0
    # coletas e motor de alertas em segundo plano. Os testes desligam: eles chamam poll_once/evaluate
    # direto, e pollers no loop da app disputando o pool do banco com o loop dos testes travavam o teardown.
    run_pollers: bool = True
    # IP real pelo X-Forwarded-For (Tailscale Serve). Seguro enquanto a porta só escuta em 127.0.0.1.
    trust_proxy_headers: bool = True
    persist_every_seconds: int = 10
    retention_days: int = 7

    # serviços em destaque na tela Serviços; geram eventos de parada/início (KOI_SERVICES_HIGHLIGHT=a.service,b.socket)
    services_highlight: Annotated[list[str], NoDecode] = [
        "docker.service", "docker.socket", "containerd.service", "ssh.service", "ssh.socket",
        "tailscaled.service", "koi-agent.service", "koi-docker-reader.service",
    ]

    # alertas: container do Hermes (regra própria) e containers fora da regra "container crítico parado"
    hermes_container: str = "hermes"
    alert_container_exclude: Annotated[list[str], NoDecode] = []

    # notificações: bot PRÓPRIO do koi-control (nunca o do Hermes). O token só vem de arquivo
    # (secret do Compose, root:koi 0440); arquivo ausente ou vazio = notificações desligadas.
    telegram_bot_token_file: Path | None = None
    telegram_chat_id: str | None = None

    frontend_dist: Path | None = None

    @model_validator(mode="after")
    def _load_secret(self) -> "Settings":
        if self.secret_key is not None and self.secret_key_file is not None:
            raise ValueError("defina KOI_SECRET_KEY ou KOI_SECRET_KEY_FILE, não os dois")
        if self.secret_key_file is not None:
            self.secret_key = SecretStr(read_secret_file(self.secret_key_file))
        elif self.env == "prod":
            raise ValueError("em produção o segredo deve vir de KOI_SECRET_KEY_FILE")
        if self.secret_key is None or len(self.secret_key.get_secret_value()) < MIN_SECRET_LEN:
            raise ValueError(f"o segredo precisa ter pelo menos {MIN_SECRET_LEN} caracteres")
        return self

    @field_validator("services_highlight", mode="before")
    @classmethod
    def _split_units(cls, value: object) -> object:
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, list):
            bad = [u for u in value if not isinstance(u, str) or not re.match(SERVICE_UNIT_PATTERN, u)]
            if bad:
                raise ValueError(f"nome de unit inválido em KOI_SERVICES_HIGHLIGHT: {bad}")
        return value

    @field_validator("telegram_chat_id")
    @classmethod
    def _chat_id(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"-?\d{1,20}", value):
            raise ValueError("KOI_TELEGRAM_CHAT_ID deve ser o id numérico do chat")
        return value

    def telegram_token(self) -> str | None:
        """Lido a cada uso (não fica no objeto de configuração, que pode ir parar em logs)."""
        if self.telegram_bot_token_file is None:
            return None
        try:
            token = read_secret_file(self.telegram_bot_token_file)
        except ValueError:
            return None
        return token if re.fullmatch(r"\d{5,20}:[A-Za-z0-9_-]{30,64}", token) else None

    @field_validator("alert_container_exclude", mode="before")
    @classmethod
    def _split_names(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip().rstrip("/") for part in value.split(",") if part.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
