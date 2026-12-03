from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # "admin" hoje; "viewer" já previsto para o futuro (ver koi_shared.ops.Role)
    role: Mapped[str] = mapped_column(String(16), default="admin")
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthSession(Base):
    """Uma sessão de login. O refresh token gira a cada uso; só o jti atual vale."""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    current_refresh_jti: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(256), nullable=True)
    success: Mapped[bool] = mapped_column(Boolean)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class MetricSample(Base):
    __tablename__ = "metric_samples"

    ts: Mapped[int] = mapped_column(Integer, primary_key=True)  # epoch em segundos
    cpu: Mapped[float] = mapped_column(Float)
    mem_used: Mapped[float] = mapped_column(Float)
    mem_total: Mapped[float] = mapped_column(Float)
    swap_used: Mapped[float] = mapped_column(Float)
    disk_root_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_rx: Mapped[float] = mapped_column(Float)
    net_tx: Mapped[float] = mapped_column(Float)
    load1: Mapped[float] = mapped_column(Float)


class DockerSample(Base):
    """Amostra por container. A chave é o NOME (estável quando o container é recriado)."""

    __tablename__ = "docker_samples"
    __table_args__ = (Index("ix_docker_samples_name_ts", "name", "ts"),)

    ts: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    container_id: Mapped[str] = mapped_column(String(64))
    cpu: Mapped[float] = mapped_column(Float)
    mem_used: Mapped[float] = mapped_column(Float)
    mem_limit: Mapped[float] = mapped_column(Float)
    # taxas em bytes/s (calculadas pela API a partir dos totais do Docker)
    net_rx: Mapped[float] = mapped_column(Float)
    net_tx: Mapped[float] = mapped_column(Float)
    blk_read: Mapped[float] = mapped_column(Float)
    blk_write: Mapped[float] = mapped_column(Float)


class ProcessSample(Base):
    """Maiores consumidores por minuto, agregados por "usuário:nome" (PIDs mudam a cada reinício)."""

    __tablename__ = "process_samples"
    __table_args__ = (Index("ix_process_samples_key_ts", "key", "ts"),)

    ts: Mapped[int] = mapped_column(Integer, primary_key=True)  # epoch em segundos
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    user: Mapped[str] = mapped_column(String(64))
    cpu: Mapped[float] = mapped_column(Float)  # soma dos processos do grupo; 100 = um núcleo
    mem_rss: Mapped[float] = mapped_column(Float)
    count: Mapped[int] = mapped_column(Integer)


class ServiceEvent(Base):
    """Transição de estado de um serviço systemd, detectada pela API entre duas leituras."""

    __tablename__ = "service_events"
    __table_args__ = (Index("ix_service_events_unit_ts", "unit", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[int] = mapped_column(Integer, index=True)  # epoch em segundos
    unit: Mapped[str] = mapped_column(String(256))
    # failed | recovered | restarted | stopped | started
    kind: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str | None] = mapped_column(String(256), nullable=True)


class Alert(Base):
    """Alerta com estado. No máximo um ativo (open/acknowledged) por dedup_key = regra:ativo."""

    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_key_state", "dedup_key", "state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dedup_key: Mapped[str] = mapped_column(String(320))
    rule: Mapped[str] = mapped_column(String(64))
    # infrastructure | docker | services | security | hermes | system
    category: Mapped[str] = mapped_column(String(16), index=True)
    severity: Mapped[str] = mapped_column(String(16))  # info | warning | high | critical
    asset: Mapped[str] = mapped_column(String(256))
    title: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(String(512))
    state: Mapped[str] = mapped_column(String(16), index=True)  # open | acknowledged | resolved
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON pequeno, montado pela API
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    opened_at: Mapped[int] = mapped_column(Integer)
    last_seen_at: Mapped[int] = mapped_column(Integer)
    acknowledged_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    acknowledged_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resolved_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_notified_at: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Fase 7 (Telegram)


class AlertTransition(Base):
    """Histórico de tratamento de um alerta: quem mudou o estado, quando e por quê."""

    __tablename__ = "alert_transitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    ts: Mapped[int] = mapped_column(Integer)
    actor: Mapped[str] = mapped_column(String(32))  # "sistema" ou o usuário
    from_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_state: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)


class AlertRuleSetting(Base):
    """Limites de uma regra editados pelo admin. Sem linha aqui, valem os padrões do código."""

    __tablename__ = "alert_rule_settings"

    rule: Mapped[str] = mapped_column(String(64), primary_key=True)
    params: Mapped[str] = mapped_column(Text)  # JSON validado por alert_rules.validate_update
    updated_at: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[str] = mapped_column(String(32))


class SecurityEvent(Base):
    """Evento de segurança detectado por regra. Triagem humana: nunca se resolve sozinho."""

    __tablename__ = "security_events"
    __table_args__ = (Index("ix_security_events_key_state", "dedup_key", "state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dedup_key: Mapped[str] = mapped_column(String(320))
    source: Mapped[str] = mapped_column(String(32))        # koi-control | ssh | ufw ...
    type: Mapped[str] = mapped_column(String(64), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    asset: Mapped[str] = mapped_column(String(256))
    title: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(String(512))
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    rule: Mapped[str] = mapped_column(String(64))
    # new | investigating | resolved | false_positive
    state: Mapped[str] = mapped_column(String(16), index=True)
    first_seen: Mapped[int] = mapped_column(Integer, index=True)
    last_seen: Mapped[int] = mapped_column(Integer)
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True)


class SecurityEventTransition(Base):
    __tablename__ = "security_event_transitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("security_events.id", ondelete="CASCADE"), index=True)
    ts: Mapped[int] = mapped_column(Integer, index=True)
    actor: Mapped[str] = mapped_column(String(32))
    from_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_state: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)


class SshEvent(Base):
    """Evento de SSH já estruturado pelo leitor do journal (nunca a linha bruta)."""

    __tablename__ = "ssh_events"
    __table_args__ = (
        # a coleta relê uma folga de tempo; o mesmo evento não entra duas vezes
        UniqueConstraint("ts", "kind", "ip", "port", name="uq_ssh_events"),
        Index("ix_ssh_events_ip_ts", "ip", "ts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[float] = mapped_column(Float, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # accepted | failed | invalid_user | max_auth | preauth_close
    user: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ip: Mapped[str] = mapped_column(String(45))
    port: Mapped[int] = mapped_column(Integer)
    method: Mapped[str | None] = mapped_column(String(32), nullable=True)


class UfwBlockMinute(Base):
    """Bloqueios do UFW agregados por minuto, origem, protocolo e porta (dport -1 = sem porta, ex.: ICMP)."""

    __tablename__ = "ufw_blocks_minute"

    minute: Mapped[int] = mapped_column(Integer, primary_key=True)  # epoch no início do minuto
    src: Mapped[str] = mapped_column(String(45), primary_key=True)
    proto: Mapped[str] = mapped_column(String(8), primary_key=True)
    dport: Mapped[int] = mapped_column(Integer, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class HermesEvent(Base):
    """Evento do Hermes já classificado pelo leitor: só tipo e números/nomes técnicos, nunca conteúdo."""

    __tablename__ = "hermes_events"
    __table_args__ = (UniqueConstraint("ts", "kind", name="uq_hermes_events"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[float] = mapped_column(Float, index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)
    platform: Mapped[str | None] = mapped_column(String(24), nullable=True)
    chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    api_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(String(64), nullable=True)


class NotificationSetting(Base):
    """Política de notificação (uma linha só, id=1). Sem linha, valem os padrões do notificador."""

    __tablename__ = "notification_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    policy: Mapped[str] = mapped_column(Text)  # JSON validado pela API
    updated_at: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[str] = mapped_column(String(32))


class Notification(Base):
    """Fila de mensagens para o Telegram. Texto montado pela API (nunca evidências, logs ou Hermes)."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # open | reopen | resolved | test
    severity: Mapped[str | None] = mapped_column(String(16), nullable=True)
    title: Mapped[str] = mapped_column(String(128))
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True)  # pending | sent | failed
    created_at: Mapped[int] = mapped_column(Integer, index=True)
    next_try_at: Mapped[int] = mapped_column(Integer)
    sent_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(256), nullable=True)
