# koi-control

Painel de administração da VPS com um lago ASCII ao fundo.

```
frontend/    React + TS + Vite + Tailwind + uPlot. Só conversa com a API.
backend/     FastAPI sem root: auth, validação, auditoria, histórico, alertas, notificações, WebSocket.
host-agent/  koi-agent (sem root) e os três leitores isolados: Docker, journal e logs do Hermes.
shared/      Contrato entre API e agent: protocolo e allowlist de operações.
deployment/  Dockerfile, compose, units systemd, locks com hashes e scripts de pré-checagem/rollback.
docs/        Instalação numa VPS nova e os roteiros de deploy de cada fase.
```

## Usar como template

Este repositório é um template do GitHub: **Use this template** cria uma cópia limpa para
outra VPS. A instalação do zero está em [docs/nova-vps.md](docs/nova-vps.md), com o que
personalizar (usuário, origem do painel, Hermes opcional, bot do Telegram opcional).

Módulos do painel: Visão geral, Docker, Processos, Serviços (com logs do journal), Segurança
(eventos, SSH, firewall, autenticação), Terminal só leitura, Hermes, Alertas (regras com janela,
histerese, cooldown e notificações no Telegram) e Atividade (operacional, segurança e auditoria).

Nenhum componente roda como root nem recebe capabilities. Os únicos acessos privilegiados
(socket do Docker, journal inteiro, logs do Hermes) ficam em leitores separados, cada um com
usuário próprio, socket próprio e operações tipadas; o agent só encaminha.

## Modelo de segurança

- O navegador nunca executa nada no host. Ele pede uma **operação** para a API
  (`system.snapshot`, mais tarde `service.restart` etc.), não um comando.
- A API valida (Pydantic) e repassa ao agent pelo Unix socket. O agent valida
  **de novo** e só executa o que está em `koi_shared.ops.OPS` e tem handler local.
  Nenhum `shell=True`, nenhuma string de comando montada com entrada do usuário.
- O socket é `koi-agent:koi 0660`, e o agent confere o uid do cliente via `SO_PEERCRED`.
- Nesta fase o agent só lê o sistema, então roda como `koi-agent`, sem nenhuma
  capability, com seccomp e o sistema de arquivos read-only (`ProtectSystem=strict`).
- A API não monta `/var/run/docker.sock`. Docker passa pelo agent.
- Auth: admin único, senha argon2id, JWT de acesso de 10 min e refresh rotativo,
  ambos em cookies `HttpOnly; Secure; SameSite=Strict`. Reapresentar um refresh antigo
  derruba a sessão. Bloqueio progressivo após falhas e rate limit no login.
- CSRF: SameSite + cabeçalho `X-Koi-CSRF` + checagem de `Origin`. Sem CORS, porque o
  front é servido pela mesma origem.
- WebSocket: `Origin` conferido no handshake (CORS não protege WS) e conexão
  encerrada quando o token expira.
- CSP `default-src 'self'`, fontes self-hosted, `frame-ancestors 'none'`.
- Toda ação de auth fica registrada em `audit_log`.
- Em produção o segredo de assinatura vem só de arquivo (`KOI_SECRET_KEY_FILE`,
  secret do Compose `root:koi 0440`); a API recusa subir com o segredo em variável de ambiente.
- Dependências Python travadas com hashes (`deployment/requirements/*.lock`, inclui
  transitivas); imagens base fixadas por digest; pacotes locais instalados com
  `--no-deps --no-index` (sem risco de dependency confusion).
- Papel `viewer` já existe no contrato (`OpSpec.min_role`) e no `require_role`.

## Desenvolvimento local

```bash
python3 -m venv .venv
.venv/bin/pip install -e ./shared -e "./host-agent[dev]" -e "./backend[dev]"
(cd frontend && npm install)

# agent (sem root, só leitura)
KOI_AGENT_SOCKET=$XDG_RUNTIME_DIR/koi-agent.sock KOI_AGENT_ALLOWED_UIDS=$(id -u) .venv/bin/koi-agent

# API
cd backend
export KOI_ENV=dev KOI_COOKIE_SECURE=true \
       KOI_SECRET_KEY=$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))') \
       KOI_AGENT_SOCKET=$XDG_RUNTIME_DIR/koi-agent.sock \
       KOI_ALLOWED_ORIGINS=http://localhost:5173,http://localhost:8443
../.venv/bin/python -m app.cli create-admin --username pedro
../.venv/bin/uvicorn app.main:app --port 8000 --reload

# front com hot reload (proxy de /api para :8000)
cd frontend && npm run dev     # http://localhost:5173
```

Testes:

```bash
(cd host-agent && ../.venv/bin/pytest -q)
(cd backend && ../.venv/bin/pytest -q)
(cd frontend && npm run build)
```

## Deploy

VPS nova: [docs/nova-vps.md](docs/nova-vps.md). Histórico dos deploys por fase: [docs/deploy.md](docs/deploy.md) e `docs/deploy-*-module.md`.

Para regerar os locks depois de mudar dependências: `deployment/requirements/lock.sh` (precisa do `uv`).
