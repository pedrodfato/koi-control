# Fase 4a — Motor de alertas, central de alertas e regras de infraestrutura

Status: aprovado e em produção desde 2026-12-03 (API f1735303; sem mudança no host). A Fase 4b (Activity Log, `security_events`, limites editáveis) vem depois.

## Objetivo

Transformar o estado que a API já observa (sistema, Docker, serviços, agent) em alertas com
estado, sem falsos positivos de uma amostra só, e uma central para tratá-los.

## Motor (`backend/app/services/alert_rules.py`, `alert_engine.py`)

- Roda na API a cada 10 s, só sobre dados já em memória (`hub`, `docker_state`, `service_state`).
  Não chama o agent nem o host.
- Cada regra observa uma **condição de disparo** e uma **condição de fechamento** por ativo.
  Um `Tracker` por `regra:ativo` só dispara depois de `fire_after` segundos com a condição de
  disparo verdadeira e só fecha depois de `clear_after` segundos com a de fechamento verdadeira
  (janela + histerese). Na zona entre as duas, nada muda.
- Fonte indisponível (agent fora, Docker fora, systemd fora, snapshot do sistema com mais de 30 s):
  a regra não observa nada e os trackers dela ficam como estão (nunca fecha "por falta de dado").
  Ativo que some de uma fonte disponível conta como condição de fechamento.
- **Deduplicação:** no máximo um alerta ativo (`open`/`acknowledged`) por `dedup_key = regra:ativo`.
- **Cooldown:** disparo até 600 s depois de um `resolved` reabre o mesmo alerta (`occurrences + 1`).
- **Reinício da API:** as janelas começam do zero; alertas ativos no banco são restaurados como
  "disparados" para não duplicar e para poderem fechar sozinhos.
- `last_seen_at` e as evidências de um alerta ativo são atualizados no máximo a cada 60 s.
- `last_notified_at` existe para a Fase 7 (Telegram), sem uso agora.

## Regras

| id | ativo | dispara | fecha | sev. | categoria |
|---|---|---|---|---|---|
| `cpu_high` | host | CPU > 90% por 300 s | < 80% por 300 s | warning | infrastructure |
| `memory_high` | host | RAM > 90% por 300 s | < 85% por 300 s | warning | infrastructure |
| `disk_high` | `/` | disco > 90% por 300 s | < 85% por 60 s | critical | infrastructure |
| `container_down` | nome | não rodando por 60 s | rodando | critical | docker |
| `container_restarting` | nome | ≥ 3 reinícios (RestartCount) em 600 s | 600 s sem reinício | high | docker |
| `service_failed` | unit | `failed` | não `failed` | high; critical se em destaque | services |
| `ssh_unavailable` | ssh | nenhum de `ssh.socket`/`ssh.service`/`sshd.service` ativo por 60 s | algum ativo | critical | services |
| `hermes_offline` | nome do container | container do Hermes parado ou ausente por 60 s | rodando | warning | hermes |
| `agent_down` | koi-agent | agent sem responder por 60 s | respondeu | critical | system |

- **Container crítico:** política de reinício `always` ou `unless-stopped`, exceto o container do
  Hermes (regra própria) e os nomes em `KOI_ALERT_CONTAINER_EXCLUDE`. Container do Hermes:
  `KOI_HERMES_CONTAINER` (padrão `hermes`).
- `ssh_unavailable` só observa se alguma das units de SSH existir.

## Ciclo de vida

`open` → `acknowledged` (admin) → `resolved` (sozinho quando a condição fecha, ou pelo admin
só se a condição de disparo não estiver ativa agora; senão 409). Cada transição vai para
`alert_transitions` (ator `sistema` ou o usuário, estado anterior/novo, nota opcional de até 200
caracteres). Reconhecer e resolver também vão para `audit_log` (`alert.ack`, `alert.resolve`).
Retenção: alertas resolvidos há mais de 90 dias são apagados (com as transições).

## API

- `GET /api/alerts?state=active|resolved|all&category=&limit=` (viewer)
- `GET /api/alerts/summary` (viewer): contagem de ativos por severidade e categoria
- `GET /api/alerts/rules` (viewer): regras, limites e janelas
- `GET /api/alerts/{id}` (viewer): alerta com evidências e transições
- `POST /api/alerts/{id}/ack`, `POST /api/alerts/{id}/resolve` (admin, CSRF), corpo `{"note": str|null}`
- WebSocket: `{"type": "alerts", "data": summary}` na conexão e quando o resumo muda.

## Front

Página **Alertas** (tecla 8): ativos por severidade, histórico, filtros por categoria/estado,
detalhe com evidências e linha do tempo, botões reconhecer/resolver (admin), limites (só leitura).
Contador de ativos na barra lateral.

## Testes

Tracker (janela, histerese, zona morta); cada regra (disparo, fechamento, fonte indisponível,
ativo sumido); motor com banco (novo, dedup, cooldown/reabertura, auto-resolução, restauração após
reinício, evidências limitadas); rotas (login, viewer não reconhece, CSRF, 409, auditoria); WS.
