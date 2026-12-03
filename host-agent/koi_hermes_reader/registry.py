"""Operação hermes.events, executada pelo koi-hermes-reader."""

import os
import time
from collections.abc import Callable

from koi_shared import OPS
from pydantic import BaseModel

from koi_agent.operations.registry import ContractRegistry, Handler, OpError
from koi_hermes_reader.logs import classify, is_unknown, parse_line, read_tail

LOGS_DIR = "/run/koi-hermes-logs"
MAX_BYTES = 4 << 20
MAX_EVENTS = 5000
SOURCES = (("gateway.log", "gateway"), ("agent.log", "agent"))


class HermesRegistry(ContractRegistry):
    def __init__(self, logs_dir: str = LOGS_DIR, clock: Callable[[], float] = time.time,
                 max_bytes: int = MAX_BYTES) -> None:
        self.logs_dir, self._clock, self._max_bytes = logs_dir, clock, max_bytes
        handlers: dict[str, Handler] = {"hermes.events": self.events}
        wrong = [n for n in handlers if OPS[n].service != "hermes"]
        if wrong:
            raise RuntimeError(f"o leitor do Hermes só executa operações hermes: {wrong}")
        super().__init__(handlers)

    def events(self, p: BaseModel) -> dict:
        files = {name: os.path.isfile(os.path.join(self.logs_dir, name)) for name, _ in SOURCES}
        if not any(files.values()):
            raise OpError("hermes_unavailable", "logs do Hermes não encontrados")
        since = self._clock() - p.since_seconds
        events, unknown, model, provider = [], 0, None, None
        for name, source in SOURCES:
            if not files[name]:
                continue
            for line in read_tail(os.path.join(self.logs_dir, name), self._max_bytes):
                parsed = parse_line(line)
                event = classify(parsed, source)
                if event and event["model"]:  # modelo/provedor atuais: o mais recente do arquivo inteiro lido
                    model, provider = event["model"], event["provider"] or provider
                if parsed is None or parsed["ts"] < since:
                    continue
                if event:
                    events.append(event)
                elif is_unknown(parsed, source):
                    unknown += 1
        events.sort(key=lambda e: e["ts"])
        return {"since_seconds": p.since_seconds, "events": events[-MAX_EVENTS:], "truncated": len(events) > MAX_EVENTS,
                "unknown": unknown, "model": model, "provider": provider, "files": files}
