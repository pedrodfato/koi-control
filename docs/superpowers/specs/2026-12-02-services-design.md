# Módulo 04 — Services (Fase 2 do roteiro)

Status: aprovado em 2026-12-02. Abordagem A (`systemctl` com argumentos fixos).

## Objetivo

Visibilidade dos serviços systemd que mantêm a VPS no ar: estado, inicialização, uptime,
reinícios, processo principal e histórico de falhas. Só observação: nenhuma operação de
start/stop/restart/enable.

## Restrições

- Nenhum privilégio novo: o `koi-agent` lê o systemd pelo D-Bus como usuário comum
  (permitido por padrão para leitura). Unit, usuários e grupos da VPS não mudam.
- O navegador não envia nenhum parâmetro ao agent. Os argumentos do `systemctl` são
  fixos no código: sem shell, sem nome de unit vindo de fora.
- Logs de serviço ficam para a Fase 3 (exigem o grupo `systemd-journal`, num leitor isolado).
- `description` vem do arquivo da unit: tratada como dado hostil (sem controle/ANSI, 128 chars).

## Fatos da VPS (2026-12-02, systemd 259, Ubuntu 26.04)

- 205 serviços carregados, 286 unit files; nenhum em `failed`.
- `systemctl show -- '*.service'` sem `--all` só devolve units **ativas** (64); com `--all`, todas as carregadas (205).
- `ssh.service` é `disabled` + `TriggeredBy=ssh.socket` (ativação por socket); `docker.service` idem com `docker.socket`.
- O nome real do agent é `koi-agent.service` (não existe `koi-control-agent.service`).
- `systemctl` em `/usr/bin/systemctl`; funciona dentro do endurecimento do agent
  (seccomp `@system-service`, só `AF_UNIX`, `ProtectSystem=strict`, sem capabilities) — testado localmente.

## Agent: `host-agent/koi_agent/collectors/services.py`

Operação `services.list` (`NoParams`, `mutating=False`, `min_role="viewer"`, `service="agent"`).

Executa exatamente duas chamadas, `subprocess.run` com lista de argumentos, `env` limpo
(`LANG=C`, `LC_ALL=C`, `SYSTEMD_COLORS=0`, `SYSTEMD_PAGER=`), `stdin=DEVNULL`, timeout 5 s,
saída máxima 2 MiB cada:

```
/usr/bin/systemctl show --all --timestamp=unix --no-pager -p <PROPS> -- *.service ssh.socket docker.socket
/usr/bin/systemctl list-unit-files --type=service --no-pager -o json
```

`PROPS = Id,Description,LoadState,ActiveState,SubState,UnitFileState,MainPID,ExecMainCode,
ExecMainStatus,Result,NRestarts,ActiveEnterTimestamp,InactiveEnterTimestamp,TriggeredBy`

Saída: `{"ts", "truncated", "services": [row]}`, `row` com exatamente:

| campo | origem | tipo |
|---|---|---|
| `unit` | `Id` (validado: `^[A-Za-z0-9][A-Za-z0-9:_.@-]{0,200}\.(service|socket)$`) | str |
| `description` | `Description` limpo, 128 | str\|None |
| `load` | `LoadState`, ou `not-loaded` (unit file sem unit carregada) | str |
| `active`, `sub` | `ActiveState`, `SubState` | str |
| `enabled` | `UnitFileState`, ou o `state` do unit file | str\|None |
| `main_pid` | `MainPID` (0 → None) | int\|None |
| `exit_code` | `ExecMainCode`: 1 exited, 2 killed, 3 dumped, outro → None | str\|None |
| `exit_status` | `ExecMainStatus` | int\|None |
| `result` | `Result` | str\|None |
| `restarts` | `NRestarts` (ausente em sockets → None) | int\|None |
| `active_since`, `inactive_since` | timestamps `@epoch` → float; vazio → None | float\|None |
| `triggered_by` | `TriggeredBy` separado por espaço, cada item validado | list[str] |

- Units com `LoadState=not-found` são descartadas (ex.: socket em destaque que não existe).
- Unit files template (`foo@.service`) não entram; instâncias carregadas (`foo@bar.service`) entram.
- Teto de 1000 serviços (`truncated`). Ordem alfabética.
- Falha do `systemctl` (ausente, timeout, código ≠ 0, saída acima do teto, JSON inválido):
  `OpError("systemd_unavailable", ...)`.

## API

- `app/services/service_metrics.py`: poller independente a cada 15 s; valida cada item com
  `ServiceOut` (allowlist); publica `{"type": "services"}` no WS.
- **Transições** (função pura `transitions(prev, cur, highlights)`), gravadas em `service_events`:
  - `failed`: `active` passou a `failed` (detalhe: `result`, `exit_code`/`exit_status`);
  - `recovered`: saiu de `failed`;
  - `restarted`: `restarts` aumentou, ou estava `active` nas duas leituras com `active_since` diferente;
  - `stopped`: unit em destaque passou de `active` para `inactive`;
  - `started`: unit em destaque passou de `inactive` para `active`.
  - A primeira leitura após subir a API só serve de base (nenhum evento). Unit nova ou que sumiu: sem evento.
- Destaques: `KOI_SERVICES_HIGHLIGHT` (lista separada por vírgula). Padrão:
  `docker.service, docker.socket, containerd.service, ssh.service, ssh.socket, tailscaled.service, koi-agent.service, koi-docker-reader.service`.
- `service_events(id, ts, unit, kind, detail)`; retenção 30 dias; poda a cada hora.
- Rotas (viewer): `GET /api/services` → `{available, error, ts, truncated, summary, highlights, services}`
  (503 se indisponível); `summary` = `total` (carregadas), `active`, `failed`, `inactive`, `not_loaded`.
  `GET /api/services/events?unit=&limit=` (unit validada pelo padrão acima; `limit` 1–500, padrão 100),
  mais recentes primeiro.

## Front: `frontend/src/pages/Services.tsx`

- Cabeçalho: ativos, com falha (vermelho se > 0), inativos, não carregados.
- Cartões dos destaques: estado, ligado há, reinícios, "ativado por X" quando `triggered_by`.
  `disabled` + `triggered_by` não é mostrado como problema.
- Tabela: filtro de estado (todos | ativos | com falha | inativos), filtro de inicialização
  (todos | enabled | disabled | static), busca por unit ou descrição; por padrão só carregadas.
- Detalhe (clique na linha): processo principal, saída do processo, resultado, último início/fim,
  reinícios, ativação; eventos da unit; aviso "logs: disponíveis com o leitor do journal (fase 3)".

## Testes

Agent: argv exato (lista fixa, `--` antes dos padrões, sem shell, env limpo); parsing de blocos;
timestamps; `not-found` descartado; template descartado; unit file não carregada; limpeza de
`description`; validação de `unit`/`triggered_by`; teto; erros do `systemctl` viram
`systemd_unavailable`; contrato; params recusados; teste contra o `systemctl` real.
API: `transitions` (cada tipo, primeira leitura, unit nova); allowlist; resumo; eventos gravados e
podados; rotas (login, viewer, 503, validação de `unit`/`limit`); WS sem campos extras.
Front: `npm run build`. Ponta a ponta local com o stack real.

## Deploy

Código do agent + imagem da API, como no módulo Processes. Validação no smoke com o agent
real na VPS (prova que o sandbox permite o `systemctl`).
