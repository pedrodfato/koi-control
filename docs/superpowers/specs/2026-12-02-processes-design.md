# Módulo 03 — Processes (Fase 1 do roteiro)

Status: aprovado em 2026-12-02. Primeira de 8 fases (Processes → Services →
journal-reader → Eventos/Alerts → Security → Hermes → Telegram → Terminal).

## Objetivo

Ver o que consome CPU e RAM na VPS e identificar processos anormais (zumbis,
consumo fora do padrão), sem nenhum privilégio novo e sem nenhuma ação sobre processos.

## Restrições

- Coleta só por `/proc` (psutil), dentro do `koi-agent` atual (usuário `koi-agent`,
  sem capabilities). Unit, grupos e permissões da VPS não mudam.
- O agent nunca lê `cmdline`, `environ`, `cwd`, arquivos abertos nem conexões.
- Sem `kill`, `renice` ou qualquer operação mutável.
- `name` de processo é controlado por quem criou o processo: tratado como dado hostil.

## Arquitetura (opção A: poller em segundo plano)

```
/proc ──psutil──> koi-agent: ProcessCollector ──processes.list──> API: process_metrics poller (5 s)
                                                                   ├─ estado em memória ─> GET /api/processes, WS {"type":"processes"}
                                                                   └─ top-N a cada 60 s ─> process_samples ─> GET /api/processes/history
```

### Contrato (`shared/koi_shared/ops.py`)

`OpSpec("processes.list", NoParams, False, "viewer", "agent", ...)`. Parâmetros extras
são recusados (`extra="forbid"`).

### Agent: `host-agent/koi_agent/collectors/processes.py`

`ProcessCollector.list()` devolve:

```json
{"ts": 1764700000.0, "truncated": false, "processes": [
  {"pid": 812, "ppid": 1, "name": "dockerd", "exe_name": "dockerd", "user": "root",
   "status": "sleeping", "cpu_percent": 4.0, "mem_rss": 99614720, "mem_percent": 4.7,
   "threads": 14, "create_time": 1764600000.0, "cpu_time": 812.4}
]}
```

- CPU%: o coletor guarda `user+system` da leitura anterior com chave
  `(pid, create_time)`; `cpu_percent = Δcpu_time / Δt_parede * 100` (100% = um núcleo,
  igual ao `top`). Primeira leitura de um processo = 0. Chaves que sumiram são descartadas.
- `exe_name`: só `basename` de `/proc/<pid>/exe`; se não for legível (processo de
  outro usuário), `null`. Nunca o caminho completo.
- `user`: nome do uid real; se não houver nome, o uid em texto.
- `status`: valor do psutil (`running`, `sleeping`, `disk-sleep`, `stopped`,
  `zombie`, `idle`, ...). Zumbi só tem pid/ppid/name/user/status confiáveis; o resto vale 0.
- Limpeza de `name` e `exe_name`: remove caracteres de controle (C0, C1, DEL),
  incluindo sequências ANSI; máximo 64 caracteres.
- Teto de 2000 processos (ordenados por CPU, depois RSS); acima disso `truncated: true`.
- `warmup: true` na primeira leitura do coletor (CPU% sem base); a API não grava essas
  amostras no histórico.
- `NoSuchProcess`/`AccessDenied`/`ZombieProcess` durante a leitura: processo ignorado
  ou campo `null`, nunca erro da operação.

### API

- `app/services/process_metrics.py`: poller independente (agent fora do ar não derruba
  os outros pollers). A cada 5 s chama `processes.list`, valida cada item com
  `ProcessOut` (Pydantic, campos fixos), guarda em `process_state` e publica no WS.
- A cada 60 s grava em `process_samples` o top 10 por CPU e o top 10 por RSS,
  agregados por chave `nome+usuário` (soma de CPU e RSS, `count` = nº de processos).
- `GET /api/processes` (viewer): `{available, error, ts, truncated, summary, processes}`;
  `summary` = total, running, sleeping, zombie, threads.
- `GET /api/processes/history?range=1h|6h|24h|7d&metric=cpu|mem` (viewer): baldes de
  `HISTORY_RANGES`; devolve as 5 chaves com maior média no período, em formato colunar
  para o uPlot: `{range, bucket, metric, t: [...], series: [{key, name, user, values: [...]}]}`.
- Agent indisponível: `GET /api/processes` responde 503 com a mensagem do erro.

### Armazenamento

`process_samples(ts INT, key TEXT(160), name TEXT(64), user TEXT(32), cpu REAL,
mem_rss REAL, count INT)`, PK `(ts, key)`, índice `(key, ts)`. Até 20 linhas/min
→ ~200 mil linhas em 7 dias no pior caso (top-CPU e top-RAM costumam coincidir;
~10–15 MB no SQLite). Retenção = `retention_days` (7), poda junto da gravação.

### Front: `frontend/src/pages/Processes.tsx`

- Cards: total, rodando, zumbis (vermelho se > 0), threads.
- Tabela: Processo, PID, PPID, Usuário, CPU, RAM (MB e %), Estado, Tempo de execução,
  Threads. Ordenação por CPU, RAM e tempo; busca por PID exato (entrada numérica) ou
  trecho de nome/usuário, no cliente. Zumbis destacados.
- Atualização pelo WS; botão "pausar" congela a tabela.
- Gráfico de histórico (CPU | RAM) com 1h/6h/24h/7d, reaproveitando `TimeChart`.
- Textos vindos do host renderizados só como texto (React escapa; nunca
  `dangerouslySetInnerHTML`).

## Testes (antes do código)

Agent: CPU% com psutil falso; PID reaproveitado com `create_time` novo começa em 0;
processo que some no meio; zumbi; limpeza de controle/ANSI e tamanho; teto 2000 e
`truncated`; nenhuma chave fora da allowlist (sem `cmdline`/`environ`/`cwd`); params
extras recusados; operação não mutável. Um teste contra o `/proc` real.

API: `ProcessOut` descarta campos extras; agregação `nome+usuário`; top-N; poda por
retenção; faixas e top-5 do histórico; exige login (viewer); 503 com agent fora.

Front: `npm run build`.

## Deploy

Muda o código do agent (reinício do `koi-agent.service`) e a imagem da API. Nenhuma
mudança de unit, usuário, grupo ou permissão. Validação: `agent-smoke.py` +
`fingerprint.sh` com diff vazio contra a linha de base (Hermes/UFW/SSH/Docker intactos).

## Fora do escopo

`cmdline` (mesmo redigido), ações sobre processos, árvore de processos, I/O por
processo (`/proc/<pid>/io` exige ptrace em processos de outros usuários), alertas
(Fase 4 consumirá `process_state`).
