# Módulo Processes — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** página "Processos" que lista os processos da VPS (PID, PPID, usuário, CPU, RAM, estado, tempo, threads, zumbis), com busca, ordenação, atualização ao vivo e histórico dos maiores consumidores.

**Architecture:** o `koi-agent` ganha a operação só-leitura `processes.list` (psutil sobre `/proc`, sem cmdline/environ/cwd). A API consulta a cada 5 s num poller próprio, valida cada item com uma allowlist Pydantic, publica no WebSocket e grava o top-10 (CPU e RAM) por minuto agregado por `usuário:nome`. O front consome o WS e o endpoint de histórico.

**Tech Stack:** Python 3.12+, psutil, pydantic 2, FastAPI, SQLAlchemy async + aiosqlite, pytest; React + TypeScript + Vite + Tailwind + uPlot.

**Spec:** `docs/superpowers/specs/2026-12-02-processes-design.md`

## Global Constraints

- O agent nunca lê `cmdline`, `environ`, `cwd`, arquivos abertos nem conexões de processos.
- Nenhuma operação mutável: sem `kill`, `renice`, prioridade. `processes.list` tem `mutating=False`, `min_role="viewer"`, `service="agent"`, `NoParams` (extra="forbid").
- Nenhum privilégio novo no agent: unit systemd, usuários e grupos não mudam.
- `name`/`exe_name`/`user`/`status` são dados hostis: sem caracteres de controle C0/C1/DEL nem sequências ANSI, máximo 64 caracteres. No front, só texto (nunca `dangerouslySetInnerHTML`).
- Teto de 2000 processos por resposta (`truncated: true` acima disso).
- Poll a cada 5 s; histórico gravado a cada 60 s; top 10 por CPU ∪ top 10 por RSS; chave `usuário:nome`; retenção `settings.retention_days` (7); gráfico mostra as 5 chaves de maior consumo no período.
- CPU%: 100% = um núcleo (como o `top`); primeira leitura de um processo = 0; chave de memória do coletor = `(pid, create_time)`.
- Faixas de histórico: `1h | 6h | 24h | 7d` (`HISTORY_RANGES` existente). Métricas: `cpu | mem`.
- Comandos de teste: `(cd host-agent && ../.venv/bin/pytest -q)`, `(cd backend && ../.venv/bin/pytest -q)`, `(cd frontend && npm run build)`.
- Mensagens de commit terminam com `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Estrutura de arquivos

| Arquivo | Ação | Responsabilidade |
|---|---|---|
| `shared/koi_shared/ops.py` | modificar | registra `processes.list` no contrato |
| `host-agent/koi_agent/collectors/processes.py` | criar | `ProcessCollector`, `clean_text`, `ATTRS`, `FIELDS`, `MAX_PROCESSES` |
| `host-agent/koi_agent/operations/registry.py` | modificar | liga `processes.list` ao coletor |
| `host-agent/tests/test_processes.py` | criar | testes do coletor, contrato e socket |
| `backend/app/database/models.py` | modificar | tabela `process_samples` |
| `backend/app/schemas/processes.py` | criar | allowlist de saída (`ProcessOut`, `ProcessesOut`) |
| `backend/app/services/process_metrics.py` | criar | estado, poller, agregação, persistência, histórico |
| `backend/app/api/processes.py` | criar | `GET /api/processes`, `GET /api/processes/history` |
| `backend/app/main.py`, `backend/app/api/ws.py` | modificar | registra rota/poller; WS manda a lista inicial |
| `backend/tests/test_processes_api.py` | criar | testes da API |
| `frontend/src/services/types.ts`, `format.ts` | modificar | tipos e `mb()` |
| `frontend/src/hooks/useMetricsSocket.ts` | modificar | estado `processes` |
| `frontend/src/components/TimeChart.tsx` | modificar | aceita `null` (lacunas) |
| `frontend/src/pages/Processes.tsx` | criar | página |
| `frontend/src/App.tsx`, `frontend/src/pages/Upcoming.tsx` | modificar | rota da página; remove o placeholder |
| `deployment/scripts/agent-smoke.py` | modificar | smoke de `processes.list` |

---

### Task 1: Agent — contrato `processes.list` e `ProcessCollector`

**Files:**
- Modify: `shared/koi_shared/ops.py` (lista `_SPECS`)
- Create: `host-agent/koi_agent/collectors/processes.py`
- Modify: `host-agent/koi_agent/operations/registry.py` (classe `Registry`)
- Test: `host-agent/tests/test_processes.py`

**Interfaces:**
- Produces: op `processes.list` → `{"ts": float, "truncated": bool, "processes": [row]}`; `row` tem exatamente as chaves `FIELDS = ("pid", "ppid", "name", "exe_name", "user", "status", "cpu_percent", "mem_rss", "mem_percent", "threads", "create_time", "cpu_time")`, tipos `int, int|None, str, str|None, str|None, str, float, int, float, int, float, float`.

- [ ] **Step 1: Write the failing tests**

`host-agent/tests/test_processes.py`:

```python
"""Coletor de processos: CPU% por diferença, limpeza de texto hostil e allowlist de campos."""

import asyncio
import os
from collections import namedtuple

import pytest
from koi_shared import OPS

from koi_agent.collectors.processes import ATTRS, FIELDS, MAX_PROCESSES, ProcessCollector, clean_text
from koi_agent.operations.registry import OpError, Registry
from tests.test_server import _roundtrip, _with_server

MB = 1024 * 1024
Mem = namedtuple("Mem", "rss")
Cpu = namedtuple("Cpu", "user system")


def info(pid=100, name="python", user_cpu=1.0, sys_cpu=0.0, rss=100 * MB, create=1000.0, status="running",
         user="pedro", exe="/usr/bin/python3.14", **extra):
    return {"pid": pid, "ppid": 1, "name": name, "exe": exe, "username": user, "status": status,
            "num_threads": 3, "create_time": create,
            "memory_info": Mem(rss) if rss is not None else None,
            "cpu_times": Cpu(user_cpu, sys_cpu) if user_cpu is not None else None, **extra}


class Feed:
    def __init__(self):
        self.rows: list[dict] = []
        self.t = 0.0

    def collector(self) -> ProcessCollector:
        return ProcessCollector(infos=lambda: list(self.rows), clock=lambda: self.t, mem_total=lambda: 1000 * MB)


def by_pid(result, pid):
    return next(p for p in result["processes"] if p["pid"] == pid)


def test_first_reading_is_zero_then_delta():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(user_cpu=1.0)]
    assert by_pid(col.list(), 100)["cpu_percent"] == 0.0
    feed.rows, feed.t = [info(user_cpu=1.5)], 5.0
    assert by_pid(col.list(), 100)["cpu_percent"] == 10.0


def test_cpu_counts_user_plus_system_and_one_core_is_100():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(user_cpu=1.0, sys_cpu=1.0)]
    col.list()
    feed.rows, feed.t = [info(user_cpu=2.0, sys_cpu=2.0)], 2.0
    assert by_pid(col.list(), 100)["cpu_percent"] == 100.0


def test_reused_pid_with_new_create_time_starts_from_zero():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(pid=100, create=1000.0, user_cpu=50.0)]
    col.list()
    feed.rows, feed.t = [info(pid=100, create=2000.0, user_cpu=51.0)], 5.0
    assert by_pid(col.list(), 100)["cpu_percent"] == 0.0


def test_vanished_processes_are_forgotten():
    feed = Feed()
    col = feed.collector()
    feed.rows = [info(pid=100), info(pid=200)]
    col.list()
    feed.rows, feed.t = [info(pid=200)], 5.0
    col.list()
    assert set(col._last_cpu) == {(200, 1000.0)}


def test_zombie_and_denied_fields_become_defaults():
    feed = Feed()
    feed.rows = [info(status="zombie", rss=None, user_cpu=None, exe=None)]
    row = by_pid(feed.collector().list(), 100)
    assert row["status"] == "zombie" and row["mem_rss"] == 0 and row["cpu_time"] == 0.0 and row["exe_name"] is None


def test_hostile_name_is_cleaned():
    feed = Feed()
    feed.rows = [info(name="\x1b[31mevil\x1b[0m\x07" + "a" * 100, user="x\x9by")]
    row = by_pid(feed.collector().list(), 100)
    assert row["name"] == "evil" + "a" * 60 and len(row["name"]) == 64
    assert row["user"] == "xy"


def test_clean_text_rejects_non_strings_and_empty():
    assert clean_text(None) is None and clean_text(42) is None and clean_text("\x1b[0m") is None


def test_exe_is_only_the_basename():
    feed = Feed()
    feed.rows = [info(exe="/opt/segredo/dir/bin/agente")]
    assert by_pid(feed.collector().list(), 100)["exe_name"] == "agente"


def test_cap_sorted_by_cpu_then_rss_and_truncated():
    feed = Feed()
    feed.rows = [info(pid=i + 2, rss=i) for i in range(MAX_PROCESSES + 1)]
    result = feed.collector().list()
    assert result["truncated"] is True and len(result["processes"]) == MAX_PROCESSES
    assert result["processes"][0]["pid"] == MAX_PROCESSES + 2  # maior RSS primeiro (CPU empatada em 0)


def test_only_allowlisted_fields_even_if_psutil_returns_more():
    feed = Feed()
    feed.rows = [info(cmdline=["--token", "s3cr3t"], environ={"KEY": "s3cr3t"}, cwd="/root")]
    result = feed.collector().list()
    assert set(result) == {"ts", "truncated", "processes"}
    assert set(result["processes"][0]) == set(FIELDS)
    assert "s3cr3t" not in repr(result)


def test_attrs_never_ask_psutil_for_secrets():
    assert not {"cmdline", "environ", "cwd", "open_files", "connections", "net_connections"} & set(ATTRS)


def test_real_proc_contains_this_process():
    col = ProcessCollector()
    col.list()
    result = col.list()
    me = by_pid(result, os.getpid())
    assert set(me) == set(FIELDS) and me["user"] and me["mem_rss"] > 0 and me["threads"] >= 1


def test_contract_entry_is_read_only_viewer_agent():
    spec = OPS["processes.list"]
    assert (spec.mutating, spec.min_role, spec.service) == (False, "viewer", "agent")


def test_registry_rejects_params():
    reg = Registry("/nonexistent/reader.sock")
    handler, params = reg.resolve("processes.list", {})
    assert "processes" in handler(params)
    with pytest.raises(OpError) as exc:
        reg.resolve("processes.list", {"pid": 1})
    assert exc.value.code == "invalid_params"


def test_processes_list_over_socket(tmp_path):
    path = str(tmp_path / "agent.sock")
    resp = _with_server(path, frozenset({os.getuid()}),
                        lambda: _roundtrip(path, b'{"id":"p1","op":"processes.list","params":{}}'))
    assert resp["ok"] and any(p["pid"] == os.getpid() for p in resp["result"]["processes"])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `(cd host-agent && ../.venv/bin/pytest tests/test_processes.py -q)`
Expected: FAIL na coleta com `ModuleNotFoundError: No module named 'koi_agent.collectors.processes'`.

- [ ] **Step 3: Add the contract entry**

Em `shared/koi_shared/ops.py`, logo depois da linha de `system.snapshot` em `_SPECS`:

```python
    # só /proc; o agent nunca lê cmdline, environ nem cwd (costumam carregar segredos)
    OpSpec("processes.list", NoParams, False, "viewer", "agent", "Processos: PID, usuário, CPU, RAM, estado, threads"),
```

- [ ] **Step 4: Write the collector**

`host-agent/koi_agent/collectors/processes.py`:

```python
"""Lista de processos lida de /proc com psutil. Somente leitura.

Nunca lê cmdline, environ, cwd, arquivos abertos ou conexões: argumentos e
variáveis de ambiente costumam carregar segredos. ``name`` (o comm do kernel) é
escolhido por quem criou o processo, então é tratado como dado hostil.
"""

import os
import re
import threading
import time
from collections.abc import Callable, Iterable

import psutil

MAX_PROCESSES = 2000
MAX_TEXT = 64
# process_iter só preenche estes atributos; nenhum deles toca cmdline/environ/cwd
ATTRS = ["pid", "ppid", "name", "exe", "username", "status", "num_threads", "create_time", "memory_info", "cpu_times"]
FIELDS = ("pid", "ppid", "name", "exe_name", "user", "status", "cpu_percent", "mem_rss", "mem_percent",
          "threads", "create_time", "cpu_time")

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def clean_text(value: object) -> str | None:
    """Remove sequências ANSI e caracteres de controle; corta em 64. Vazio vira None."""
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub("", _ANSI.sub("", value))[:MAX_TEXT]
    return text or None


def _psutil_infos() -> Iterable[dict]:
    # ad_value=None: campo negado (processo de outro usuário) ou de zumbi vira None;
    # processo que some durante a leitura é pulado pelo próprio process_iter
    for proc in psutil.process_iter(ATTRS, ad_value=None):
        yield proc.info


class ProcessCollector:
    """Guarda o tempo de CPU da leitura anterior para calcular CPU% por diferença."""

    def __init__(
        self,
        infos: Callable[[], Iterable[dict]] = _psutil_infos,
        clock: Callable[[], float] = time.monotonic,
        mem_total: Callable[[], int] = lambda: psutil.virtual_memory().total,
    ) -> None:
        self._infos = infos
        self._clock = clock
        self._mem_total = mem_total
        self._lock = threading.Lock()
        self._last_t: float | None = None
        # (pid, create_time): um PID reaproveitado nunca herda o tempo do processo antigo
        self._last_cpu: dict[tuple[int, float], float] = {}

    def list(self) -> dict:
        with self._lock:
            now = self._clock()
            dt = now - self._last_t if self._last_t is not None else 0.0
            mem_total = self._mem_total() or 1
            seen: dict[tuple[int, float], float] = {}
            rows = []
            for info in self._infos():
                row = self._row(info, mem_total)
                if row is None:
                    continue
                key = (row["pid"], row["create_time"])
                prev = self._last_cpu.get(key)
                if prev is not None and dt > 0:
                    row["cpu_percent"] = round(max(row["cpu_time"] - prev, 0.0) / dt * 100, 2)
                seen[key] = row["cpu_time"]
                rows.append(row)
            self._last_t, self._last_cpu = now, seen
        rows.sort(key=lambda r: (r["cpu_percent"], r["mem_rss"]), reverse=True)
        return {"ts": time.time(), "truncated": len(rows) > MAX_PROCESSES, "processes": rows[:MAX_PROCESSES]}

    @staticmethod
    def _row(info: dict, mem_total: int) -> dict | None:
        pid = info.get("pid")
        if not isinstance(pid, int):
            return None
        ppid = info.get("ppid")
        mem = info.get("memory_info")
        cpu = info.get("cpu_times")
        exe = info.get("exe")
        rss = int(getattr(mem, "rss", 0) or 0)
        return {
            "pid": pid,
            "ppid": ppid if isinstance(ppid, int) else None,
            "name": clean_text(info.get("name")) or "?",
            "exe_name": clean_text(os.path.basename(exe)) if isinstance(exe, str) and exe else None,
            "user": clean_text(info.get("username")),
            "status": clean_text(info.get("status")) or "unknown",
            "cpu_percent": 0.0,
            "mem_rss": rss,
            "mem_percent": round(rss / mem_total * 100, 2),
            "threads": int(info.get("num_threads") or 0),
            "create_time": float(info.get("create_time") or 0.0),
            "cpu_time": float(getattr(cpu, "user", 0.0) or 0.0) + float(getattr(cpu, "system", 0.0) or 0.0),
        }
```

- [ ] **Step 5: Wire the handler**

Em `host-agent/koi_agent/operations/registry.py`, dentro de `Registry.__init__`, junto dos outros imports locais e handlers:

```python
        # import local: o coletor puxa psutil, que o reader não precisa carregar
        from koi_agent.collectors.processes import ProcessCollector
        from koi_agent.collectors.system import SystemCollector
        from koi_agent.operations.docker_forward import ReaderForwarder

        self.system = SystemCollector()
        self.processes = ProcessCollector()
        forwarder = ReaderForwarder(docker_reader_socket)
        handlers: dict[str, Handler] = {
            "agent.ping": lambda _p: {"pong": True},
            "system.info": lambda _p: self.system.info(),
            "system.snapshot": lambda _p: self.system.snapshot(),
            "processes.list": lambda _p: self.processes.list(),
        }
```

- [ ] **Step 6: Run the tests**

Run: `(cd host-agent && ../.venv/bin/pytest -q)`
Expected: todos passam (103 antigos + 15 novos).

- [ ] **Step 7: Commit**

```bash
git add shared/koi_shared/ops.py host-agent/koi_agent/collectors/processes.py host-agent/koi_agent/operations/registry.py host-agent/tests/test_processes.py
git commit -m "feat(processes): operação processes.list no agent, só /proc e sem cmdline"
```

---

### Task 2: API — estado, agregação, persistência e histórico

**Files:**
- Modify: `backend/app/database/models.py` (nova classe no fim)
- Create: `backend/app/schemas/processes.py`
- Create: `backend/app/services/process_metrics.py`
- Test: `backend/tests/test_processes_api.py` (parte de serviço)

**Interfaces:**
- Consumes: op `processes.list` da Task 1; `validate_or_none` de `app.schemas.docker`; `HISTORY_RANGES`, `hub` de `app.services.metrics`; `get_agent`, `AgentError` de `app.services.agent_client`.
- Produces:
  - `ProcessState` (dataclass) com `available`, `error`, `ts`, `truncated`, `processes: list[dict]`, `summary() -> dict`, `snapshot() -> dict`; instância global `process_state`.
  - `aggregate(processes: list[dict]) -> dict[str, dict]` (chave `"usuário:nome"`, valores `{key, name, user, cpu, mem_rss, count}`).
  - `top_groups(processes: list[dict], n: int = TOP_N) -> list[dict]`.
  - `async poll_once(state: ProcessState) -> None`, `async persist(state: ProcessState) -> None`, `async poll_forever() -> None`.
  - `async history(range_key: str, metric: Literal["cpu", "mem"]) -> dict` → `{range, bucket, metric, t: list[int], series: [{key, name, user, values: list[float|None]}]}`.
  - Mensagem WS `{"type": "processes", "data": ProcessesOut}`.

- [ ] **Step 1: Write the failing tests**

`backend/tests/test_processes_api.py`:

```python
import asyncio
import json
import time

import pytest
from sqlalchemy import func, select

from app.core.security import hash_password
from app.database.models import ProcessSample, User
from app.database.session import dispose_db, sessionmaker
from app.services import process_metrics
from app.services.agent_client import AgentError
from app.services.process_metrics import ProcessState, aggregate, top_groups
from tests.conftest import CSRF, PASSWORD, login

SECRET = "SEGREDO-NO-CMDLINE-77"
MB = 1024 * 1024


def proc(pid=100, name="python", user="pedro", cpu=12.0, rss=180 * MB, status="running", **extra):
    return {"pid": pid, "ppid": 1, "name": name, "exe_name": name, "user": user, "status": status,
            "cpu_percent": cpu, "mem_rss": rss, "mem_percent": 9.0, "threads": 4,
            "create_time": 1764600000.0, "cpu_time": 30.0, **extra}


class FakeAgent:
    def __init__(self, reply):
        self.reply = reply

    async def call(self, op, params=None):
        assert op == "processes.list"
        if isinstance(self.reply, AgentError):
            raise self.reply
        return self.reply


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent({"ts": 1.0, "truncated": False, "processes": [
        proc(), proc(pid=200, name="dockerd", user="root", cpu=4.0, rss=95 * MB),
        proc(pid=201, name="dockerd", user="root", cpu=1.0, rss=5 * MB),
        proc(pid=300, name="defunct", user="pedro", cpu=0.0, rss=0, status="zombie"),
    ]})
    monkeypatch.setattr(process_metrics, "get_agent", lambda: fake)
    monkeypatch.setattr(process_metrics, "process_state", ProcessState())
    return fake


def run_db(coro_fn):
    try:
        return asyncio.run(coro_fn())
    finally:
        asyncio.run(dispose_db())


# ---------- agregação ----------

def test_aggregate_sums_by_user_and_name():
    groups = aggregate([proc(pid=1, name="dockerd", user="root", cpu=4.0, rss=10),
                        proc(pid=2, name="dockerd", user="root", cpu=1.0, rss=5),
                        proc(pid=3, name="dockerd", user="pedro", cpu=1.0, rss=1)])
    assert groups["root:dockerd"] == {"key": "root:dockerd", "name": "dockerd", "user": "root",
                                      "cpu": 5.0, "mem_rss": 15, "count": 2}
    assert "pedro:dockerd" in groups


def test_aggregate_without_user_uses_question_mark():
    assert "?:kworker" in aggregate([proc(name="kworker", user=None)])


def test_top_groups_is_union_of_top_cpu_and_top_mem():
    procs = [proc(pid=1, name="cpuhog", cpu=90.0, rss=1), proc(pid=2, name="memhog", cpu=0.1, rss=900 * MB),
             proc(pid=3, name="quiet", cpu=0.0, rss=0)]
    assert {g["key"] for g in top_groups(procs, n=1)} == {"pedro:cpuhog", "pedro:memhog"}


# ---------- poller ----------

def test_poll_builds_summary(agent):
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert state.available and state.error is None
    assert state.summary() == {"total": 4, "running": 3, "sleeping": 0, "zombie": 1, "threads": 16}


def test_poll_drops_extra_fields_and_invalid_items(agent):
    agent.reply["processes"] = [proc(cmdline=["--token", SECRET], environ={"K": SECRET}),
                                proc(pid="abc"), proc(pid=5, name="x" * 65)]
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    snap = state.snapshot()
    assert [p["pid"] for p in snap["processes"]] == [100]
    assert SECRET not in json.dumps(snap)


def test_poll_agent_down_marks_unavailable(agent):
    agent.reply = AgentError("unavailable", "agent fora do ar")
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert not state.available and state.error == "agent fora do ar"


def test_poll_invalid_reply_marks_unavailable(agent):
    agent.reply = ["não", "é", "dict"]
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))
    assert not state.available and state.error == "resposta inválida do agent"


# ---------- persistência e histórico ----------

def test_persist_writes_groups_and_prunes_old(client, agent):
    state = process_metrics.process_state
    asyncio.run(process_metrics.poll_once(state))

    async def scenario():
        async with sessionmaker()() as db:
            db.add(ProcessSample(ts=int(time.time()) - 8 * 86400, key="root:velho", name="velho", user="root",
                                 cpu=1.0, mem_rss=1.0, count=1))
            await db.commit()
        await process_metrics.persist(state)
        async with sessionmaker()() as db:
            rows = (await db.execute(select(ProcessSample))).scalars().all()
            return {r.key: (r.cpu, r.count) for r in rows}

    assert run_db(scenario) == {"pedro:python": (12.0, 1), "root:dockerd": (5.0, 2), "pedro:defunct": (0.0, 1)}


def test_history_returns_top5_by_total_with_gaps(client):
    now = int(time.time()) // 60 * 60

    async def scenario():
        async with sessionmaker()() as db:
            db.add(ProcessSample(ts=now - 120, key="root:dockerd", name="dockerd", user="root", cpu=10.0, mem_rss=1.0, count=1))
            db.add(ProcessSample(ts=now - 60, key="root:dockerd", name="dockerd", user="root", cpu=10.0, mem_rss=1.0, count=1))
            db.add(ProcessSample(ts=now - 60, key="pedro:python", name="python", user="pedro", cpu=50.0, mem_rss=1.0, count=1))
            for i in range(6):
                db.add(ProcessSample(ts=now - 60, key=f"root:p{i}", name=f"p{i}", user="root", cpu=0.1 * i, mem_rss=1.0, count=1))
            await db.commit()
        return await process_metrics.history("1h", "cpu")

    h = run_db(scenario)
    assert h["metric"] == "cpu" and h["bucket"] == 10
    assert [s["key"] for s in h["series"]] == ["pedro:python", "root:dockerd", "root:p5", "root:p4", "root:p3"]
    assert h["t"] == [now - 120, now - 60]
    python = h["series"][0]
    assert python["name"] == "python" and python["user"] == "pedro" and python["values"] == [None, 50.0]

```

(O caso de histórico vazio é coberto pela rota, em `test_history_route_empty`, na Task 3.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `(cd backend && ../.venv/bin/pytest tests/test_processes_api.py -q)`
Expected: FAIL com `ImportError: cannot import name 'ProcessSample'`.

- [ ] **Step 3: Add the model**

No fim de `backend/app/database/models.py`:

```python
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
```

(A tabela nasce sozinha: `init_db` chama `Base.metadata.create_all`.)

- [ ] **Step 4: Add the output schema**

`backend/app/schemas/processes.py`:

```python
"""Respostas do módulo Processes. Também são a allowlist de saída da API: qualquer
campo que o agent mande a mais (por defeito ou comprometimento) é descartado."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# o agent já corta em 64; texto maior indica agent fora do contrato e o item é descartado
Text = Annotated[str, Field(max_length=64)]


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ProcessOut(_Out):
    pid: int
    ppid: int | None = None
    name: Text
    exe_name: Text | None = None
    user: Text | None = None
    status: Text
    cpu_percent: float = 0.0
    mem_rss: int = 0
    mem_percent: float = 0.0
    threads: int = 0
    create_time: float = 0.0
    cpu_time: float = 0.0


class ProcessSummaryOut(_Out):
    total: int = 0
    running: int = 0
    sleeping: int = 0
    zombie: int = 0
    threads: int = 0


class ProcessesOut(_Out):
    available: bool
    error: str | None = None
    ts: float | None = None
    truncated: bool = False
    summary: ProcessSummaryOut = ProcessSummaryOut()
    processes: list[ProcessOut] = []
```

- [ ] **Step 5: Write the service**

`backend/app/services/process_metrics.py`:

```python
"""Coleta periódica de processos (via agent): lista ao vivo e histórico dos maiores consumidores.

Poller independente: se esta coleta falhar, métricas do host e Docker continuam.
O histórico guarda só o top-N por minuto, agregado por "usuário:nome": PIDs mudam a
cada reinício e os workers de um mesmo programa interessam juntos.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import delete, func, select

from app.core.config import get_settings
from app.database.models import ProcessSample
from app.database.session import sessionmaker
from app.schemas.docker import validate_or_none
from app.schemas.processes import ProcessesOut, ProcessOut
from app.services.agent_client import AgentError, get_agent
from app.services.metrics import HISTORY_RANGES, hub

log = logging.getLogger("koi.processes")

POLL_SECONDS = 5.0
PERSIST_SECONDS = 60
TOP_N = 10
HISTORY_TOP = 5

Metric = Literal["cpu", "mem"]
_COLUMNS = {"cpu": ProcessSample.cpu, "mem": ProcessSample.mem_rss}


@dataclass
class ProcessState:
    available: bool = False
    error: str | None = "aguardando a primeira coleta"
    ts: float | None = None
    truncated: bool = False
    processes: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        def count(status: str) -> int:
            return sum(1 for p in self.processes if p["status"] == status)

        return {"total": len(self.processes), "running": count("running"), "sleeping": count("sleeping"),
                "zombie": count("zombie"), "threads": sum(p["threads"] for p in self.processes)}

    def snapshot(self) -> dict:
        # passa pela allowlist: vale para o REST e para o WebSocket
        raw = {"available": self.available, "error": self.error, "ts": self.ts, "truncated": self.truncated,
               "summary": self.summary(), "processes": self.processes}
        return ProcessesOut.model_validate(raw).model_dump(mode="json")


process_state = ProcessState()


def aggregate(processes: list[dict]) -> dict[str, dict]:
    groups: dict[str, dict] = {}
    for p in processes:
        user = p.get("user") or "?"
        # nome de usuário nunca tem ":" (formato do /etc/passwd), então a chave é inequívoca
        key = f"{user}:{p['name']}"[:160]
        g = groups.setdefault(key, {"key": key, "name": p["name"], "user": user, "cpu": 0.0, "mem_rss": 0, "count": 0})
        g["cpu"] += p["cpu_percent"]
        g["mem_rss"] += p["mem_rss"]
        g["count"] += 1
    return groups


def top_groups(processes: list[dict], n: int = TOP_N) -> list[dict]:
    groups = list(aggregate(processes).values())
    by_cpu = sorted(groups, key=lambda g: g["cpu"], reverse=True)[:n]
    by_mem = sorted(groups, key=lambda g: g["mem_rss"], reverse=True)[:n]
    return list({g["key"]: g for g in by_cpu + by_mem}.values())


async def poll_once(state: ProcessState) -> None:
    try:
        raw = await get_agent().call("processes.list")
    except AgentError as exc:
        if state.available:
            log.warning("lista de processos indisponível: %s", exc)
        state.available, state.error = False, exc.message
        hub.publish({"type": "processes", "data": state.snapshot()})
        return
    items = raw.get("processes") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        state.available, state.error = False, "resposta inválida do agent"
        hub.publish({"type": "processes", "data": state.snapshot()})
        return
    valid = [p for p in (validate_or_none(ProcessOut, item) for item in items) if p is not None]
    if len(valid) != len(items):
        log.warning("%d processo(s) descartado(s): fora do esquema", len(items) - len(valid))
    state.processes, state.truncated = valid, bool(raw.get("truncated"))
    state.available, state.error, state.ts = True, None, time.time()
    hub.publish({"type": "processes", "data": state.snapshot()})


async def persist(state: ProcessState) -> None:
    settings = get_settings()
    ts = int(state.ts or time.time())
    async with sessionmaker()() as db:
        for g in top_groups(state.processes):
            await db.merge(ProcessSample(ts=ts, key=g["key"], name=g["name"], user=g["user"][:64],
                                         cpu=g["cpu"], mem_rss=g["mem_rss"], count=g["count"]))
        cutoff = int(time.time()) - settings.retention_days * 86400
        await db.execute(delete(ProcessSample).where(ProcessSample.ts < cutoff))
        await db.commit()


async def poll_forever() -> None:
    last_persist = 0.0
    while True:
        started = time.monotonic()
        try:
            await poll_once(process_state)
            if process_state.available and started - last_persist >= PERSIST_SECONDS:
                last_persist = started
                await persist(process_state)
        except Exception:
            log.exception("falha no ciclo de coleta de processos")
        await asyncio.sleep(max(POLL_SECONDS - (time.monotonic() - started), 1.0))


async def history(range_key: str, metric: Metric) -> dict:
    span, bucket = HISTORY_RANGES[range_key]
    since = int(time.time()) - span
    col = _COLUMNS[metric]
    async with sessionmaker()() as db:
        # soma no período (ausência conta como zero): um pico isolado não vence um consumo constante
        top = (await db.execute(
            select(ProcessSample.key, func.max(ProcessSample.name), func.max(ProcessSample.user))
            .where(ProcessSample.ts >= since)
            .group_by(ProcessSample.key)
            .order_by(func.sum(col).desc())
            .limit(HISTORY_TOP)
        )).all()
        keys = [row[0] for row in top]
        b = (ProcessSample.ts // bucket) * bucket
        rows = (await db.execute(
            select(b.label("t"), ProcessSample.key, func.avg(col))
            .where(ProcessSample.ts >= since, ProcessSample.key.in_(keys))
            .group_by("t", ProcessSample.key)
            .order_by("t")
        )).all() if keys else []
    t = sorted({row[0] for row in rows})
    index = {v: i for i, v in enumerate(t)}
    series = [{"key": k, "name": n, "user": u, "values": [None] * len(t)} for k, n, u in top]
    by_key = {s["key"]: s for s in series}
    for tt, key, value in rows:
        by_key[key]["values"][index[tt]] = value
    return {"range": range_key, "bucket": bucket, "metric": metric, "t": t, "series": series}
```

- [ ] **Step 6: Run the tests**

Run: `(cd backend && ../.venv/bin/pytest tests/test_processes_api.py -q)`
Expected: todos passam.

- [ ] **Step 7: Commit**

```bash
git add backend/app/database/models.py backend/app/schemas/processes.py backend/app/services/process_metrics.py backend/tests/test_processes_api.py
git commit -m "feat(processes): poller, allowlist de saída e histórico top-N na API"
```

---

### Task 3: API — rotas, poller no lifespan e WebSocket

**Files:**
- Create: `backend/app/api/processes.py`
- Modify: `backend/app/main.py` (imports, `lifespan`, `create_app`)
- Modify: `backend/app/api/ws.py` (função `sender`)
- Test: `backend/tests/test_processes_api.py` (acrescentar no fim)

**Interfaces:**
- Consumes: `process_metrics.process_state`, `process_metrics.history`, `process_metrics.poll_forever` (Task 2); `require_role` de `app.core.deps`.
- Produces: `GET /api/processes` → `ProcessesOut` (503 se indisponível); `GET /api/processes/history?range=&metric=`; WS manda `{"type":"processes"}` na conexão.

- [ ] **Step 1: Append the failing tests**

No fim de `backend/tests/test_processes_api.py`:

```python
# ---------- rotas ----------

def test_routes_require_login(client):
    assert client.get("/api/processes").status_code == 401
    assert client.get("/api/processes/history").status_code == 401


def test_list_route(client, agent):
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    login(client)
    body = client.get("/api/processes").json()
    assert body["available"] and body["summary"]["zombie"] == 1
    assert {p["name"] for p in body["processes"]} == {"python", "dockerd", "defunct"}


def test_list_route_503_when_agent_down(client, agent):
    agent.reply = AgentError("unavailable", "agent fora do ar")
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    login(client)
    r = client.get("/api/processes")
    assert r.status_code == 503 and r.json()["detail"] == "agent fora do ar"


def test_viewer_can_read(client, agent):
    async def seed():
        async with sessionmaker()() as db:
            db.add(User(username="olho", password_hash=hash_password(PASSWORD), role="viewer"))
            await db.commit()
    run_db(seed)
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    assert client.post("/api/auth/login", json={"username": "olho", "password": PASSWORD}, headers=CSRF).status_code == 200
    assert client.get("/api/processes").status_code == 200
    assert client.get("/api/processes/history?range=1h&metric=mem").status_code == 200


@pytest.mark.parametrize("query", ["range=2h", "metric=disk", "range=1h;drop", "metric=CPU"])
def test_history_route_validates(client, query):
    login(client)
    assert client.get(f"/api/processes/history?{query}").status_code == 422


def test_history_route_empty(client):
    login(client)
    body = client.get("/api/processes/history?range=7d&metric=cpu").json()
    assert body == {"range": "7d", "bucket": 1800, "metric": "cpu", "t": [], "series": []}


def test_ws_sends_process_list_without_secrets(client, agent):
    agent.reply["processes"] = [proc(cmdline=SECRET)]
    asyncio.run(process_metrics.poll_once(process_metrics.process_state))
    login(client)
    with client.websocket_connect("/api/ws/metrics", headers={"Origin": "http://testserver"}) as ws:
        msgs = [ws.receive_json() for _ in range(3)]
    procs = next(m for m in msgs if m["type"] == "processes")
    assert procs["data"]["processes"][0]["name"] == "python"
    assert SECRET not in json.dumps(msgs)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `(cd backend && ../.venv/bin/pytest tests/test_processes_api.py -q)`
Expected: as rotas novas falham com 404 (e o teste de WS não encontra a mensagem `processes`).

- [ ] **Step 3: Write the router**

`backend/app/api/processes.py`:

```python
"""Módulo Processes, somente leitura. Sem kill/renice: a API nem tem como pedir isso ao agent."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import Principal, require_role
from app.schemas.processes import ProcessesOut
from app.services import process_metrics

router = APIRouter(prefix="/api/processes", tags=["processes"])


@router.get("", response_model=ProcessesOut)
async def processes(_: Principal = Depends(require_role("viewer"))) -> dict:
    state = process_metrics.process_state
    if not state.available:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, state.error or "lista de processos indisponível")
    return state.snapshot()


@router.get("/history")
async def process_history(
    range: Literal["1h", "6h", "24h", "7d"] = Query("1h"),
    metric: Literal["cpu", "mem"] = Query("cpu"),
    _: Principal = Depends(require_role("viewer")),
) -> dict:
    return await process_metrics.history(range, metric)
```

- [ ] **Step 4: Register router and poller**

Em `backend/app/main.py`:

```python
from app.api import audit, auth, docker, processes, system, ws
...
from app.services import docker_metrics, process_metrics
```

No `lifespan`, a lista de pollers passa a ser:

```python
    # pollers independentes: Docker ou processos fora do ar não afetam as métricas do host
    pollers = [
        asyncio.create_task(poll_forever()),
        asyncio.create_task(docker_metrics.poll_forever()),
        asyncio.create_task(process_metrics.poll_forever()),
    ]
```

Em `create_app`, depois de `app.include_router(docker.router)`:

```python
    app.include_router(processes.router)
```

- [ ] **Step 5: Send the initial list on WS connect**

Em `backend/app/api/ws.py`, import `from app.services import docker_metrics, process_metrics` e, em `sender()`, logo depois da linha que envia `docker`:

```python
        await ws.send_json({"type": "processes", "data": process_metrics.process_state.snapshot()})
```

- [ ] **Step 6: Run the whole backend suite**

Run: `(cd backend && ../.venv/bin/pytest -q)`
Expected: todos passam (112 antigos + novos). O teste antigo de WS do Docker lê 2 mensagens e continua passando, porque `processes` é a terceira.

- [ ] **Step 7: Commit**

```bash
git add backend/app/api/processes.py backend/app/main.py backend/app/api/ws.py backend/tests/test_processes_api.py
git commit -m "feat(processes): rotas /api/processes e lista inicial no WebSocket"
```

---

### Task 4: Front — página Processos

**Files:**
- Modify: `frontend/src/services/types.ts` (fim do arquivo e `WsMessage`)
- Modify: `frontend/src/services/format.ts` (nova função `mb`)
- Modify: `frontend/src/hooks/useMetricsSocket.ts`
- Modify: `frontend/src/components/TimeChart.tsx` (`Props.values`)
- Create: `frontend/src/pages/Processes.tsx`
- Modify: `frontend/src/App.tsx`, `frontend/src/pages/Upcoming.tsx`

**Interfaces:**
- Consumes: mensagem WS `processes` e `GET /api/processes/history` (Task 3).
- Produces: `useMetricsSocket(...).processes: ProcSnapshot | null`; componente `Processes({ processes })`.

- [ ] **Step 1: Types**

Em `frontend/src/services/types.ts`, acrescentar ao `WsMessage`:

```ts
  | { type: "processes"; data: ProcSnapshot };
```

(substituindo o `;` final da linha `docker` por nada, para a união continuar válida) e no fim do arquivo:

```ts
export type Proc = {
  pid: number;
  ppid: number | null;
  name: string;
  exe_name: string | null;
  user: string | null;
  status: string;
  cpu_percent: number;
  mem_rss: number;
  mem_percent: number;
  threads: number;
  create_time: number;
  cpu_time: number;
};

export type ProcSnapshot = {
  available: boolean;
  error: string | null;
  ts: number | null;
  truncated: boolean;
  summary: { total: number; running: number; sleeping: number; zombie: number; threads: number };
  processes: Proc[];
};

export type ProcMetric = "cpu" | "mem";

export type ProcHistory = {
  range: HistoryRange;
  bucket: number;
  metric: ProcMetric;
  t: number[];
  series: { key: string; name: string; user: string; values: (number | null)[] }[];
};
```

- [ ] **Step 2: `mb()` helper**

No fim de `frontend/src/services/format.ts`:

```ts
export function mb(n: number): string {
  const v = n / (1024 * 1024);
  return `${v.toFixed(v < 10 ? 1 : 0)} MB`;
}
```

- [ ] **Step 3: Socket hook**

Em `frontend/src/hooks/useMetricsSocket.ts`:
- import: `import type { DockerSnapshot, ProcSnapshot, Snapshot, WsMessage } from "../services/types";`
- estado: `const [processes, setProcesses] = useState<ProcSnapshot | null>(null);` (depois do `docker`)
- em `onmessage`, logo depois do bloco `docker`:

```ts
        if (msg.type === "processes") {
          setProcesses(msg.data);
          return;
        }
```

- retorno: `return { latest, series, state, agentError, docker, processes };`

- [ ] **Step 4: TimeChart aceita lacunas**

Em `frontend/src/components/TimeChart.tsx`, no tipo `Props`:

```ts
  values: (number | null)[][];
```

(`number[][]` continua atribuível, então as páginas existentes não mudam; o uPlot desenha `null` como lacuna.)

- [ ] **Step 5: Page**

`frontend/src/pages/Processes.tsx`:

```tsx
import { useEffect, useMemo, useState } from "react";
import { Panel } from "../components/Panel";
import { TimeChart, type ChartSeries } from "../components/TimeChart";
import { api } from "../services/api";
import { duration, mb, pct } from "../services/format";
import type { HistoryRange, Proc, ProcHistory, ProcMetric, ProcSnapshot } from "../services/types";

const RANGES: HistoryRange[] = ["1h", "6h", "24h", "7d"];
const PALETTE = ["#d9702a", "#3a9bc8", "#7fb069", "#c9a227", "#b56fd0"];
const MAX_ROWS = 200;

type SortKey = "cpu" | "mem" | "time";
const SORTS: Record<SortKey, { label: string; cmp: (a: Proc, b: Proc) => number }> = {
  cpu: { label: "CPU", cmp: (a, b) => b.cpu_percent - a.cpu_percent || b.mem_rss - a.mem_rss },
  mem: { label: "RAM", cmp: (a, b) => b.mem_rss - a.mem_rss || b.cpu_percent - a.cpu_percent },
  // mais antigo primeiro = há mais tempo rodando
  time: { label: "tempo", cmp: (a, b) => a.create_time - b.create_time },
};

const STATUS: Record<string, { text: string; tone: string }> = {
  running: { text: "rodando", tone: "text-ok" },
  sleeping: { text: "dormindo", tone: "text-ink-2" },
  idle: { text: "ocioso", tone: "text-ink-3" },
  "disk-sleep": { text: "aguardando E/S", tone: "text-warn" },
  stopped: { text: "parado", tone: "text-warn" },
  zombie: { text: "zumbi", tone: "text-crit" },
};

function matches(p: Proc, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if (/^\d+$/.test(q)) return p.pid === Number(q);
  return [p.name, p.exe_name, p.user].some((v) => v?.toLowerCase().includes(q));
}

type Props = { processes: ProcSnapshot | null };

export function Processes({ processes }: Props) {
  const [paused, setPaused] = useState<ProcSnapshot | null>(null);
  const [sort, setSort] = useState<SortKey>("cpu");
  const [query, setQuery] = useState("");
  const view = paused ?? processes;

  const rows = useMemo(() => {
    const list = (view?.processes ?? []).filter((p) => matches(p, query));
    return list.sort(SORTS[sort].cmp);
  }, [view, query, sort]);

  const now = (view?.ts ?? Date.now() / 1000);
  const s = view?.summary;

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Processos</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">somente leitura · lido de /proc, sem argumentos de linha de comando</p>
        </div>
        <dl className="tnum grid grid-cols-4 gap-x-6 font-mono text-xs">
          <div>
            <dt className="text-ink-3">total</dt>
            <dd>{s ? s.total : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">rodando</dt>
            <dd>{s ? s.running : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">zumbis</dt>
            <dd className={s?.zombie ? "text-crit" : ""}>{s ? s.zombie : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">threads</dt>
            <dd>{s ? s.threads : "—"}</dd>
          </div>
        </dl>
      </header>

      {view && !view.available && (
        <p role="alert" className="glass flex items-center gap-2 p-3 text-sm">
          <span aria-hidden="true" className="text-crit">
            ▲
          </span>
          Sem lista de processos ({view.error}). Verifique <code className="font-mono">systemctl status koi-agent</code>.
        </p>
      )}

      <Panel
        title="Processos ativos"
        aside={
          <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
            <label className="sr-only" htmlFor="proc-search">
              Buscar por PID, nome ou usuário
            </label>
            <input
              id="proc-search"
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="PID, nome ou usuário"
              maxLength={64}
              className="w-44 rounded-md border border-rim bg-white/5 px-2 py-1 text-ink placeholder:text-ink-3"
            />
            {(Object.keys(SORTS) as SortKey[]).map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={k === sort}
                onClick={() => setSort(k)}
                className={`rounded-md px-2 py-1 ${k === sort ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {SORTS[k].label}
              </button>
            ))}
            <button
              type="button"
              aria-pressed={paused !== null}
              onClick={() => setPaused(paused ? null : processes)}
              className="rounded-md px-2 py-1 text-ink-3 hover:text-ink"
            >
              {paused ? "▶ retomar" : "❚❚ pausar"}
            </button>
          </div>
        }
      >
        {!view ? (
          <p className="py-6 text-center text-sm text-ink-3">Aguardando a primeira coleta…</p>
        ) : rows.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-3">Nenhum processo encontrado.</p>
        ) : (
          <div className="-mx-1 overflow-x-auto">
            <table className="tnum w-full min-w-[820px] text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="px-1 pb-2 font-normal">processo</th>
                  <th className="px-1 pb-2 text-right font-normal">PID</th>
                  <th className="px-1 pb-2 text-right font-normal">PPID</th>
                  <th className="px-1 pb-2 font-normal">usuário</th>
                  <th className="px-1 pb-2 text-right font-normal">CPU</th>
                  <th className="px-1 pb-2 text-right font-normal">RAM</th>
                  <th className="px-1 pb-2 font-normal">estado</th>
                  <th className="px-1 pb-2 text-right font-normal">rodando há</th>
                  <th className="px-1 pb-2 text-right font-normal">threads</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, MAX_ROWS).map((p) => {
                  const st = STATUS[p.status] ?? { text: p.status, tone: "text-ink-2" };
                  return (
                    <tr key={`${p.pid}-${p.create_time}`} className={`border-t border-rim ${p.status === "zombie" ? "bg-crit/10" : ""}`}>
                      <td className="px-1 py-1.5 text-ink">
                        {p.name}
                        {p.exe_name && p.exe_name !== p.name && <span className="text-ink-3"> · {p.exe_name}</span>}
                      </td>
                      <td className="px-1 py-1.5 text-right">{p.pid}</td>
                      <td className="px-1 py-1.5 text-right text-ink-3">{p.ppid ?? "—"}</td>
                      <td className="px-1 py-1.5 text-ink-2">{p.user ?? "—"}</td>
                      <td className="px-1 py-1.5 text-right">{pct(p.cpu_percent)}</td>
                      <td className="px-1 py-1.5 text-right">
                        {mb(p.mem_rss)} <span className="text-ink-3">{pct(p.mem_percent)}</span>
                      </td>
                      <td className={`px-1 py-1.5 ${st.tone}`}>{st.text}</td>
                      <td className="px-1 py-1.5 text-right text-ink-2">{p.create_time ? duration(Math.max(now - p.create_time, 0)) : "—"}</td>
                      <td className="px-1 py-1.5 text-right text-ink-2">{p.threads}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="mt-2 font-mono text-xs text-ink-3">
              {rows.length > MAX_ROWS ? `mostrando ${MAX_ROWS} de ${rows.length} · ` : ""}
              {view.truncated ? "o agent cortou a lista em 2000 processos · " : ""}
              {paused ? "pausado" : "atualiza a cada 5 s"}
            </p>
          </div>
        )}
      </Panel>

      <ProcessHistory />
    </div>
  );
}

function ProcessHistory() {
  const [range, setRange] = useState<HistoryRange>("1h");
  const [metric, setMetric] = useState<ProcMetric>("cpu");
  const [hist, setHist] = useState<ProcHistory | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<ProcHistory>(`/api/processes/history?range=${range}&metric=${metric}`)
        .then((h) => alive && setHist(h))
        .catch(() => undefined);
    load();
    const id = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [range, metric]);

  const fmt = metric === "cpu" ? pct : mb;
  const series: ChartSeries[] = useMemo(
    () => (hist?.series ?? []).map((s, i) => ({ label: `${s.name} (${s.user})`, color: PALETTE[i % PALETTE.length], format: fmt })),
    [hist, fmt],
  );
  const values = useMemo(() => (hist?.series ?? []).map((s) => s.values), [hist]);
  // as séries do TimeChart são fixas por instância: troca de processos = gráfico novo
  const chartKey = `${metric}-${(hist?.series ?? []).map((s) => s.key).join("|")}`;

  return (
    <Panel
      title="Maiores consumidores · histórico"
      aside={
        <div className="flex gap-1 font-mono text-xs">
          {(["cpu", "mem"] as ProcMetric[]).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={m === metric}
              onClick={() => setMetric(m)}
              className={`rounded-md px-2 py-1 ${m === metric ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
            >
              {m === "cpu" ? "CPU" : "RAM"}
            </button>
          ))}
          <span className="mx-1 text-ink-3">·</span>
          {RANGES.map((r) => (
            <button
              key={r}
              type="button"
              aria-pressed={r === range}
              onClick={() => setRange(r)}
              className={`rounded-md px-2 py-1 ${r === range ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
            >
              {r}
            </button>
          ))}
        </div>
      }
    >
      {hist && hist.t.length >= 2 ? (
        <TimeChart
          key={chartKey}
          t={hist.t}
          values={values}
          series={series}
          height={200}
          yFormat={fmt}
          ariaLabel={`Histórico de ${metric === "cpu" ? "CPU" : "memória"} dos maiores consumidores`}
        />
      ) : (
        <p className="py-6 text-center text-sm text-ink-3">Histórico ainda curto: o top-10 é gravado a cada minuto.</p>
      )}
    </Panel>
  );
}
```

- [ ] **Step 6: Route the page and drop the placeholder**

`frontend/src/App.tsx`:
- import: `import { Processes } from "./pages/Processes";`
- `const { latest, series, state, agentError, docker, processes } = useMetricsSocket(Boolean(me));`
- no `main`, antes do `: (<Upcoming .../>)`:

```tsx
        ) : page === "processes" ? (
          <Processes processes={processes} />
```

`frontend/src/pages/Upcoming.tsx`: o tipo passa a `Exclude<PageId, "overview" | "docker" | "processes">` (nas duas ocorrências: `PLANS` e a prop `page`) e a entrada `processes` de `PLANS` é removida.

Em `App.tsx`, o TypeScript estreita `page` sozinho nos ramos do ternário encadeado (`overview`, `docker` e `processes` já foram cobertos), então `<Upcoming page={page} />` não muda.

- [ ] **Step 7: Build**

Run: `(cd frontend && npm run build)`
Expected: build sem erros de tipo.

- [ ] **Step 8: Commit**

```bash
git add frontend/src
git commit -m "feat(processes): página Processos com busca, ordenação, pausa e histórico"
```

---

### Task 5: Smoke do deploy e verificação final

**Files:**
- Modify: `deployment/scripts/agent-smoke.py` (ramo do agent, depois do `system.snapshot`)

**Interfaces:**
- Consumes: op `processes.list` (Task 1).

- [ ] **Step 1: Smoke**

Em `deployment/scripts/agent-smoke.py`, no ramo `else:` (modo agent), logo depois do bloco que imprime `snapshot:`:

```python
        procs = call("processes.list")
        ok &= bool(procs and procs["ok"])
        if procs and procs["ok"]:
            plist = procs["result"]["processes"]
            leaked = {k for p in plist for k in p} - {
                "pid", "ppid", "name", "exe_name", "user", "status", "cpu_percent", "mem_rss",
                "mem_percent", "threads", "create_time", "cpu_time"}
            print("processes:", len(plist), "zumbis", sum(p["status"] == "zombie" for p in plist),
                  "campos extras", sorted(leaked) or "nenhum")
            ok &= not leaked
        bad_params = call("processes.list", {"pid": 1})
        print("processes.list com params:", bad_params and bad_params["error"]["code"])
        ok &= bool(bad_params and bad_params["error"]["code"] == "invalid_params")
```

- [ ] **Step 2: Smoke local contra um agent real**

```bash
SOCK=$XDG_RUNTIME_DIR/koi-agent-test.sock
KOI_AGENT_SOCKET=$SOCK KOI_AGENT_ALLOWED_UIDS=$(id -u) .venv/bin/koi-agent & AGENT=$!
sleep 1; .venv/bin/python deployment/scripts/agent-smoke.py "$SOCK"; kill $AGENT
```

(O smoke aceita o caminho do socket como argumento posicional absoluto.) Expected: `RESULTADO: ok` e `campos extras nenhum`.

- [ ] **Step 3: Suítes completas**

Run: `(cd host-agent && ../.venv/bin/pytest -q) && (cd backend && ../.venv/bin/pytest -q) && (cd frontend && npm run build)`
Expected: tudo verde.

- [ ] **Step 4: Commit**

```bash
git add deployment/scripts/agent-smoke.py
git commit -m "test(deploy): smoke de processes.list sem campos extras"
```

## Deploy (fora deste plano, só com aprovação)

Muda o código do agent (pip reinstall + `systemctl restart koi-agent`) e a imagem da API (`export-image.sh` → `update-api.sh`). Nenhuma mudança de unit, usuário, grupo ou permissão. Validar com `agent-smoke.py` e `fingerprint.sh` (diff vazio contra a linha de base). O roteiro de comandos será apresentado antes de executar.

## Desvios durante a execução (2026-12-02)

- **Teste de socket (Task 1):** o helper `_roundtrip` de `test_server.py` lê com o limite padrão de 64 KiB do asyncio, e a lista real de processos passa disso. O teste usa um cliente próprio com `limit=MAX_RESPONSE_BYTES`, igual ao cliente da API.
- **`warmup` (achado no teste ponta a ponta):** a primeira leitura do agent não tem base para o CPU% e a API gravava essa amostra (CPU 0 para todos) no histórico a cada reinício. O agent agora devolve `warmup: true` na primeira leitura; a API não grava amostras de aquecimento e só começa a contar a janela de 60 s a partir da primeira amostra real. Testes: `test_first_reading_is_marked_as_warmup`, `test_persist_skips_warmup_reading`.
- **Layout:** espaço entre as colunas RAM e estado; processos com menos de 1 minuto aparecem como `<1min`.
