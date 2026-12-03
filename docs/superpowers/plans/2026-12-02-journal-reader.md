# Leitor do journal — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans.

**Spec:** `docs/superpowers/specs/2026-12-02-journal-reader-design.md`.

## Tasks

### Task 1: Contrato e encaminhamento no agent
`shared/koi_shared/{ops,validators}.py`, `host-agent/koi_agent/{config,server}.py`,
`host-agent/koi_agent/operations/{docker_forward,registry}.py`.
- [ ] Testes: `journal.unit_logs` admin/journal/não mutável; params (unit inválida, lines 0/501, since > 7d, extra);
  forwarder com prefixo `journal` (indisponível, timeout, resposta inválida, id errado, código de erro inseguro);
  agent encaminha `journal.*` ao socket do leitor e nunca executa `journalctl` (guarda de código);
  códigos `docker_*` inalterados.
- [ ] Implementar e commitar.

### Task 2: Pacote `koi_journal_reader`
`host-agent/koi_journal_reader/{__init__,journal,registry,main}.py`, `host-agent/pyproject.toml`.
- [ ] Testes: argv exato (com e sem `--since`), env/timeout/stdin; parsing JSON (bytes, campos repetidos,
  linhas inválidas ignoradas, ANSI, corte em 2000 → `truncated`); erros → `journal_unavailable`;
  concorrência → `journal_busy`; registry só aceita ops `journal`; servidor com peercred recusa outro uid;
  cadeia completa agent → leitor (journalctl falso); `journalctl` real (pula sem permissão).
- [ ] Implementar e commitar.

### Task 3: Unit, scripts e guardas de deploy
`deployment/systemd/{koi-journal-reader,koi-agent}.service`, `deployment/scripts/{fingerprint,precheck-journal-module,rollback-journal-module,rollback,agent-smoke}.*`.
- [ ] Testes: só a unit do leitor tem `systemd-journal`; agent tem `koi-jreader` e nunca `systemd-journal`;
  endurecimento igual ao do reader do Docker; compose nunca monta `/run/koi-journal`.
- [ ] Implementar e commitar.

### Task 4: API e front
`backend/app/{api/services,schemas/services}.py`, `frontend/src/{pages/Services.tsx,services/types.ts,App.tsx}`.
- [ ] Testes: só admin; viewer 403; auditoria sem conteúdo; allowlist; validação de unit/lines/since;
  mapeamento de erros; rate limit.
- [ ] Implementar, build, commitar.

### Task 5: Ponta a ponta local e roteiro de deploy
- [ ] Leitor real local (com journalctl do notebook) + agent + API + Playwright.
- [ ] `docs/deploy-journal-module.md`.
