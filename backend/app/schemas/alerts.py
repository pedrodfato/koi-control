"""Respostas e corpos do módulo de alertas."""

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x1f\x7f-\x9f]")

Category = Literal["infrastructure", "docker", "services", "security", "hermes", "system"]


def parse_json_dict(value: object) -> object:
    """Evidências ficam como JSON no banco; na resposta viram objeto (ou {} se inválidas)."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return value or {}


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)


class AlertOut(_Out):
    id: int
    rule: str
    category: str
    severity: str
    asset: str
    title: str
    description: str
    state: str
    occurrences: int
    opened_at: int
    last_seen_at: int
    acknowledged_at: int | None = None
    acknowledged_by: str | None = None
    resolved_at: int | None = None
    resolved_by: str | None = None
    evidence: dict = {}

    @field_validator("evidence", mode="before")
    @classmethod
    def _parse_evidence(cls, value: object) -> object:
        return parse_json_dict(value)


class AlertTransitionOut(_Out):
    ts: int
    actor: str
    from_state: str | None = None
    to_state: str
    note: str | None = None


class AlertDetailOut(AlertOut):
    condition_active: bool = False
    transitions: list[AlertTransitionOut] = []


class AlertSummaryOut(_Out):
    active: int
    by_severity: dict[str, int]
    by_category: dict[str, int]


class RuleOut(_Out):
    id: str
    category: str
    title: str
    severity: str
    fire_after: int
    clear_after: int
    limits: str
    enabled: bool = True
    params: dict = {}
    editable: list[str] = []


class AlertActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: Annotated[str, Field(max_length=200)] | None = None

    @field_validator("note")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _CONTROL.sub("", value).strip() or None
