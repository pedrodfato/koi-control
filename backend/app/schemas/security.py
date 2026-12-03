"""Respostas e corpos dos eventos de segurança, da aba Autenticação e da atividade."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.alerts import parse_json_dict

_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x1f\x7f-\x9f]")

SecurityState = Literal["new", "investigating", "resolved", "false_positive"]


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)


class SecurityEventOut(_Out):
    id: int
    source: str
    type: str
    severity: str
    asset: str
    title: str
    description: str
    rule: str
    state: str
    first_seen: int
    last_seen: int
    occurrences: int
    alert_id: int | None = None
    evidence: dict = {}

    @field_validator("evidence", mode="before")
    @classmethod
    def _parse_evidence(cls, value: object) -> object:
        return parse_json_dict(value)


class SecurityTransitionOut(_Out):
    ts: int
    actor: str
    from_state: str | None = None
    to_state: str
    note: str | None = None


class SecurityEventDetailOut(SecurityEventOut):
    transitions: list[SecurityTransitionOut] = []
    alert: dict | None = None


class SecurityStateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: SecurityState
    note: Annotated[str, Field(max_length=200)] | None = None

    @field_validator("note")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return (_CONTROL.sub("", value).strip() or None) if value is not None else None


class ActivityItemOut(_Out):
    ts: float
    category: Literal["operational", "security", "audit"]
    source: str
    kind: str
    title: str
    detail: str | None = None
    actor: str | None = None
    success: bool | None = None
    ref: str | None = None


class ActivityPageOut(_Out):
    items: list[ActivityItemOut]
    next_before: float | None = None
