# Fase 3 — Leitor do journal e logs de serviços

Status: aprovado em 2026-12-02 (abordagem A: leitor isolado).

## Objetivo

Logs recentes de serviços systemd na tela Serviços, sem dar ao processo exposto à API
(o `koi-agent`) leitura do journal inteiro.

## Fatos da VPS (2026-12-02)

- journal persistente em `/var/log/journal` (200 MB, `journald.conf` padrão); `journalctl` em `/usr/bin`.
- Sem os grupos `systemd-journal`/`adm`, o journal só mostra mensagens do próprio usuário.
- OpenSSH registra como `sshd-session` e `sshd`; UFW com `LOGLEVEL=low` (Fase 5).

## Arquitetura

```
API --journal.unit_logs--> koi-agent --(só encaminha)--> koi-journal-reader --journalctl--> /var/log/journal
                          (koi-jreader)                  (koi-journalro + systemd-journal SÓ na unit)
```

- **Identidades novas:** grupo `koi-jreader` (dono do socket `/run/koi-journal/reader.sock`, 0660,
  dir 0750); usuário `koi-journalro` (sistema, sem login, sem home, GECOS `koi-control journal reader`).
  `systemd-journal` só em `SupplementaryGroups=` da unit do leitor, nunca em `/etc/group`.
- **Agent:** `SupplementaryGroups=koi-reader koi-jreader` e `KOI_AGENT_JOURNAL_READER_SOCKET`.
  Nunca o grupo `systemd-journal`. O encaminhador é o mesmo do Docker, generalizado por prefixo
  (`journal_unavailable`, `journal_timeout`, `journal_bad_response`).
- **Leitor:** só aceita o uid do `koi-agent` (SO_PEERCRED); só executa operações `service="journal"`;
  unit endurecida como a do reader do Docker (sem capabilities, seccomp, só `AF_UNIX`, `IPAddressDeny=any`,
  `ProtectSystem=strict`, `MemoryMax=128M`).

## Operação `journal.unit_logs`

Parâmetros (`extra="forbid"`): `unit` (`SERVICE_UNIT_PATTERN`), `lines` 1–500 (padrão 200),
`since_seconds` 0–604800 (0 = sem filtro). `mutating=False`, `min_role="admin"`, `service="journal"`.

```
/usr/bin/journalctl --no-pager --quiet -o json
  --output-fields=MESSAGE,PRIORITY,_PID,SYSLOG_IDENTIFIER
  --unit=<unit> --lines=<n> [--since=@<epoch>]
```

Env limpo, `stdin=DEVNULL`, timeout 5 s, saída ≤ 8 MiB, no máximo 2 execuções simultâneas
(`journal_busy` se esperar mais de 2 s). Resultado:
`{"unit", "lines", "since_seconds", "truncated", "entries": [{"ts", "priority", "pid", "ident", "text"}]}`
— `ts` de `__REALTIME_TIMESTAMP` (µs → s), `text` sem ANSI/controle (exceto tab), 2000 chars,
`truncated` quando alguma linha foi cortada. `MESSAGE` em bytes (array) é decodificado com substituição.

## API

`GET /api/services/{unit}/logs?lines=&since_seconds=` — só admin, rate limit 30/min, auditada em
`audit_log` (`journal.logs.read`, alvo = unit, detalhe = linhas pedidas, período, linhas devolvidas,
truncado; **nunca o conteúdo**). Allowlist de saída `JournalLogsOut`. Erros: `journal_*`
indisponível/timeout/busy → 503; `invalid_params` → 422; resposta inválida → 502.

## Front

Detalhe do serviço: seção "Logs" (admin) com linhas (100/200/500), período (tudo/1h/24h/7d) e
botão carregar; prioridade ≤ 3 em vermelho, 4 em amarelo. Viewer vê "somente admin".

## Deploy (roteiro próprio, com aprovação)

Nova linha de base de fingerprint (ganha "membros do grupo systemd-journal", que deve seguir vazio),
pré-checagem, grupo/usuário, unit do leitor validada sozinha, agent com o grupo novo, API nova,
rollback do módulo. No P2, remover `/opt/koi-control/src.pre-processes` e `src.pre-services` (aprovado).

## Fora do escopo

Eventos estruturados de SSH e UFW (Fase 5, operações novas no mesmo leitor, sem mudar unit).
