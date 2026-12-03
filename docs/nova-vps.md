# Instalar o koi-control numa VPS nova

Guia único para montar a estrutura inteira (agent, três leitores isolados, API, alertas,
notificações) numa VPS do zero. Os comandos são os mesmos dos deploys por fase
(`deploy.md`, `deploy-*-module.md`), reorganizados na ordem certa para uma instalação nova.

> **Ainda não executado do zero numa segunda VPS.** Cada bloco foi validado na VPS original,
> mas em deploys incrementais. Na primeira instalação nova, rode um bloco por vez e pare na
> primeira conferência que falhar.

## O que você precisa

| Onde | Requisito |
|---|---|
| VPS | Linux x86_64 com systemd 255+ (testado em Ubuntu 26.04), Docker ≥ 28 com o plugin compose, Python ≥ 3.12, `sudo` |
| Notebook | este repositório, Docker (para gerar a imagem), Node 22+ e Python 3.12+ só se for rodar os testes |
| Opcional | Hermes (`nousresearch/hermes-agent`) já rodando, Tailscale, um bot do Telegram **só para o koi-control** |

## 0. Personalize

Defina, no notebook e na VPS, os valores desta instalação:

```bash
VPS=usuario@IP_DA_VPS          # acesso SSH
ADMIN=seu-usuario              # login do painel
HERMES=hermes                  # nome do container do Hermes, ou "none" se não houver
HERMES_LOGS=/home/usuario/.hermes/logs   # só se houver Hermes (é o volume do Hermes + /logs)
```

Ajustes possíveis no `.env` da API (passo 7): `KOI_ALLOWED_ORIGINS` (endereço por onde você
abre o painel), `KOI_HERMES_CONTAINER`, `KOI_SERVICES_HIGHLIGHT`, `KOI_ALERT_CONTAINER_EXCLUDE`,
`KOI_TELEGRAM_CHAT_ID`.

## 1. Notebook: imagem e transferência

```bash
cd koi-control
rm -rf release && bash deployment/scripts/export-image.sh     # build sem cache + testes dentro da imagem
ssh $VPS 'mkdir ~/koi-control-src ~/koi-control-image ~/koi-control-audit'
tar --exclude=__pycache__ --exclude='*.egg-info' --exclude=build --exclude=.pytest_cache \
    --exclude=.env --exclude='compose.override*' -czf - shared host-agent deployment \
  | ssh $VPS 'tar -xzf - -C ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt $VPS:~/koi-control-image/
```

## 2. VPS: pré-checagem e linha de base (só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/precheck.sh        # só segue com "sem conflitos"
echo "$HERMES" > ~/koi-control-audit/hermes-match                 # "none" se não houver Hermes
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/00-antes.txt && echo "linha de base ok"
```

O fingerprint registra o que o koi-control **nunca** pode alterar (Hermes, UFW, SSH, Docker,
membros dos grupos `docker`, `systemd-journal` e `adm`). Toda etapa que muda o host termina
com uma nova leitura e `diff` vazio contra esta.

## 3. Identidades (todas de uma vez)

A unit do agent já referencia os grupos dos três leitores, então eles existem antes do agent.

```bash
sudo install -d -m 0755 -o root -g root /opt/koi-control
printf 'INSTALLED_AT=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | sudo install -m 0600 -o root -g root /dev/stdin /opt/koi-control/.install-state
add_group() { sudo groupadd --system "$1" && echo "$2=$(getent group "$1" | cut -d: -f3)" | sudo tee -a /opt/koi-control/.install-state >/dev/null && echo "$3=1" | sudo tee -a /opt/koi-control/.install-state >/dev/null; }
add_user() { sudo useradd --system --gid "$2" --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --comment "$3" "$1" && echo "$4=1" | sudo tee -a /opt/koi-control/.install-state >/dev/null; }
add_group koi         KOI_GID      CREATED_GROUP
add_user  koi-agent    koi         "koi-control agent"           CREATED_USER
add_group koi-reader  READER_GID   CREATED_READER_GROUP
add_user  koi-dockerro koi-reader  "koi-control docker reader"   CREATED_READER_USER
add_group koi-jreader JREADER_GID  CREATED_JREADER_GROUP
add_user  koi-journalro koi-jreader "koi-control journal reader" CREATED_JREADER_USER
add_group koi-hreader HREADER_GID  CREATED_HREADER_GROUP
add_user  koi-hermesro koi-hreader "koi-control hermes reader"   CREATED_HREADER_USER
sudo cat /opt/koi-control/.install-state
id koi-agent koi-dockerro koi-journalro koi-hermesro      # nenhum em docker, systemd-journal ou adm
```

O registro `.install-state` é o que permite ao `rollback.sh` remover só o que a instalação criou.

## 4. Código e ambiente do agent

```bash
sudo cp -r ~/koi-control-src /opt/koi-control/src
sudo chown -R root:root /opt/koi-control/src && sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src
dpkg -s python3-venv >/dev/null 2>&1 || sudo apt-get install -y python3-venv
sudo python3 -m venv /opt/koi-control/agent/.venv
sudo /opt/koi-control/agent/.venv/bin/pip install --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
```

## 5. Leitores (cada um validado sozinho)

```bash
SMOKE="sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py"
for u in koi-docker-reader koi-journal-reader; do
  sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/$u.service /etc/systemd/system/
done
sudo systemctl daemon-reload
sudo systemctl enable --now koi-docker-reader.service koi-journal-reader.service
$SMOKE --reader                               # Docker direto: RESULTADO: ok
$SMOKE --journal-reader --unit=ssh.service    # journal direto: linhas reais, RESULTADO: ok
python3 /opt/koi-control/src/deployment/scripts/agent-smoke.py --expect-denied /run/koi-docker/reader.sock   # seu usuário: barrado
python3 /opt/koi-control/src/deployment/scripts/agent-smoke.py --expect-denied /run/koi-journal/reader.sock
```

**Leitor do Hermes (só se houver Hermes).** A unit aponta para `/home/pedro/.hermes/logs`; em
outra VPS, sobrescreva o caminho com um drop-in (a unit original não muda):

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-hermes-reader.service /etc/systemd/system/
sudo install -d /etc/systemd/system/koi-hermes-reader.service.d
printf '[Service]\nBindReadOnlyPaths=\nBindReadOnlyPaths=%s:/run/koi-hermes-logs\n' "$HERMES_LOGS" \
  | sudo tee /etc/systemd/system/koi-hermes-reader.service.d/logs.conf
HERMES_LOGS=$HERMES_LOGS sudo -E bash /opt/koi-control/src/deployment/scripts/precheck-hermes-module.sh
sudo systemctl daemon-reload && sudo systemctl enable --now koi-hermes-reader.service
$SMOKE --hermes-reader                         # eventos reais, "não reconhecidas: 0"
```

Prova de isolamento do leitor do Hermes (deve listar os logs e negar o resto):
```bash
P=$(systemctl show -p MainPID --value koi-hermes-reader); U=$(id -u koi-hermesro); G=$(getent group koi-hreader | cut -d: -f3)
sudo nsenter -t "$P" -m -S "$U" -G "$G" sh -c 'ls /run/koi-hermes-logs; cat '"${HERMES_LOGS%/logs}"'/.env' 2>&1 | tail -2
```

Sem Hermes: não instale essa unit. O painel Hermes mostra "leitor indisponível" e nada mais muda.

## 6. Agent

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-agent.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now koi-agent.service
P=$(systemctl show -p MainPID --value koi-agent); ps -o user=,supgrp= -p "$P"    # nunca docker/systemd-journal
for m in "" "--docker" "--journal --unit=ssh.service" "--hermes"; do $SMOKE $m | tail -1; done
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/06-agent.txt && diff ~/koi-control-audit/00-antes.txt ~/koi-control-audit/06-agent.txt && echo "host intacto"
```

## 7. API

```bash
cd ~/koi-control-image && sha256sum -c koi-control-api.tar.gz.sha256 && sudo docker load -i koi-control-api.tar.gz
test "$(sudo docker image inspect --format '{{.Id}}' koi-control-api:latest)" = "$(cat koi-control-api.image-id)" && echo "image ID confere"

sudo install -d -m 0750 -o root -g koi /opt/koi-control/secrets
sudo sh -c 'umask 0377; python3 -c "import secrets; print(secrets.token_urlsafe(48))" > /opt/koi-control/secrets/koi_secret_key'
sudo chown root:koi /opt/koi-control/secrets/koi_secret_key && sudo chmod 0440 /opt/koi-control/secrets/koi_secret_key
# token do bot do Telegram: vazio = notificações desligadas. Para ligar, cole o token aqui (não aparece na tela):
read -rs TOKEN; printf '%s' "$TOKEN" | sudo install -m 0440 -o root -g koi /dev/stdin /opt/koi-control/secrets/telegram_bot_token; unset TOKEN

sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env.example /opt/koi-control/src/deployment/.env
sudo sed -i "s/^KOI_GID=.*/KOI_GID=$(getent group koi | cut -d: -f3)/" /opt/koi-control/src/deployment/.env
sudoedit /opt/koi-control/src/deployment/.env      # KOI_ALLOWED_ORIGINS, KOI_TELEGRAM_CHAT_ID, KOI_HERMES_CONTAINER…

cd /opt/koi-control/src/deployment
sudo docker compose -p koi-control config --quiet && sudo docker compose -p koi-control up -d --no-build
sleep 15 && sudo docker compose -p koi-control ps                     # healthy
ss -Hltn 'sport = :8443'                                              # SOMENTE 127.0.0.1:8443
curl -s http://127.0.0.1:8443/api/health
sudo docker compose -p koi-control exec api python -m app.cli create-admin --username "$ADMIN"
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/07-api.txt && diff ~/koi-control-audit/00-antes.txt ~/koi-control-audit/07-api.txt && echo "host intacto"
```

## 8. Acesso

- **Túnel SSH:** `ssh -N -L 8443:127.0.0.1:8443 $VPS` e abra `http://localhost:8443`.
- **Tailscale (opcional):** `sudo tailscale serve --bg --https=443 http://127.0.0.1:8443` e
  acrescente `https://MAQUINA.TAILNET.ts.net` a `KOI_ALLOWED_ORIGINS` (veja `deploy.md`).
  Nunca use `tailscale funnel`.
- **Telegram:** mande `/start` para o bot e use **Alertas → Notificações → enviar teste**.

## Atualizações e rollback

- Nova versão da API: `deployment/scripts/update-api.sh` (veja `deploy.md`, "Atualizar a API").
- Código do agent/leitores: copiar para `/opt/koi-control/src`, reinstalar na venv e reiniciar
  só o serviço afetado (os roteiros `deploy-*-module.md` mostram o padrão com cópia de segurança).
- Remover tudo: `sudo bash deployment/scripts/rollback.sh` (simula) e `--apply`. Só sai o que o
  `.install-state` registra como criado pela instalação.
