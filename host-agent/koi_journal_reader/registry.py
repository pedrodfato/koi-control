"""Operações journal.* do contrato, executadas pelo koi-journal-reader."""

import threading
import time
from collections.abc import Callable

from koi_shared import OPS
from pydantic import BaseModel

from koi_agent.operations.registry import ContractRegistry, Handler, OpError
from koi_journal_reader.journal import MAX_CONCURRENT, build_argv, parse, run_journalctl


class JournalRegistry(ContractRegistry):
    def __init__(
        self,
        run: Callable[[list[str]], bytes] = run_journalctl,
        clock: Callable[[], float] = time.time,
        busy_wait: float = 2.0,
    ) -> None:
        self._run = run
        self._clock = clock
        self._busy_wait = busy_wait
        # journalctl pesa em disco: no máximo duas leituras ao mesmo tempo
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        handlers: dict[str, Handler] = {"journal.unit_logs": self.unit_logs}
        wrong = [n for n in handlers if OPS[n].service != "journal"]
        if wrong:
            raise RuntimeError(f"o leitor do journal só executa operações journal: {wrong}")
        super().__init__(handlers)

    def unit_logs(self, p: BaseModel) -> dict:
        since = int(self._clock()) - p.since_seconds if p.since_seconds else None
        if not self._slots.acquire(timeout=self._busy_wait):
            raise OpError("journal_busy", "leitor do journal ocupado; tente de novo")
        try:
            out = self._run(build_argv(p.unit, p.lines, since))
        finally:
            self._slots.release()
        entries, truncated = parse(out)
        return {"unit": p.unit, "lines": p.lines, "since_seconds": p.since_seconds, "truncated": truncated,
                "entries": entries[-p.lines:]}
