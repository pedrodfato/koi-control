"""Operações journal.* do contrato, executadas pelo koi-journal-reader."""

import threading
import time
from collections.abc import Callable

from koi_shared import OPS
from pydantic import BaseModel

from koi_agent.operations.registry import ContractRegistry, Handler, OpError
from koi_journal_reader.journal import MAX_CONCURRENT, build_argv, parse, run_journalctl
from koi_journal_reader.ssh import build_ssh_argv, parse_ssh
from koi_journal_reader.ufw import build_ufw_argv, parse_ufw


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
        handlers: dict[str, Handler] = {"journal.unit_logs": self.unit_logs, "journal.ssh_events": self.ssh_events,
                                     "journal.ufw_blocks": self.ufw_blocks}
        wrong = [n for n in handlers if OPS[n].service != "journal"]
        if wrong:
            raise RuntimeError(f"o leitor do journal só executa operações journal: {wrong}")
        super().__init__(handlers)

    def _read(self, argv: list[str]) -> bytes:
        if not self._slots.acquire(timeout=self._busy_wait):
            raise OpError("journal_busy", "leitor do journal ocupado; tente de novo")
        try:
            return self._run(argv)
        finally:
            self._slots.release()

    def unit_logs(self, p: BaseModel) -> dict:
        since = int(self._clock()) - p.since_seconds if p.since_seconds else None
        out = self._read(build_argv(p.unit, p.lines, since))
        entries, truncated = parse(out)
        return {"unit": p.unit, "lines": p.lines, "since_seconds": p.since_seconds, "truncated": truncated,
                "entries": entries[-p.lines:]}

    def ssh_events(self, p: BaseModel) -> dict:
        out = self._read(build_ssh_argv(int(self._clock()) - p.since_seconds, p.limit))
        events, unparsed = parse_ssh(out)
        # o journalctl devolve as últimas `limit` linhas: se encheu, as mais antigas da janela ficaram de fora
        lines = sum(1 for raw in out.splitlines() if raw.strip())
        return {"since_seconds": p.since_seconds, "truncated": lines >= p.limit, "unparsed": unparsed,
                "events": events}

    def ufw_blocks(self, p: BaseModel) -> dict:
        out = self._read(build_ufw_argv(int(self._clock()) - p.since_seconds, p.limit))
        events, unparsed = parse_ufw(out)
        lines = sum(1 for raw in out.splitlines() if raw.strip())
        return {"since_seconds": p.since_seconds, "truncated": lines >= p.limit, "unparsed": unparsed,
                "events": events}
