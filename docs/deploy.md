# Deploy do koi-control na VPS

> **Status: executado na VPS em 2026-12-01 (fase 1).** O módulo Docker tem plano próprio em
> [deploy-docker-module.md](deploy-docker-module.md), aguardando aprovação.

## Regras deste deploy

- A imagem da API é construída e testada **no notebook** e chega à VPS por
  `docker save` → `scp` → `docker load`. A VPS não compila nada nem baixa imagens.
- Na VPS, a primeira execução é o `precheck.sh`. Antes dele, a transferência só
  cria duas pastas na sua home, sem `sudo`.
- Um bloco por vez. Cada bloco termina com uma conferência; se ela falhar, pare.
- O host-agent é validado **sozinho** antes de a API existir.
- **Não alteramos:** UFW, SSH, a configuração do daemon Docker, nem o Hermes
  (containers, imagens, volumes, redes, arquivos de configuração). Isso é provado
  com `fingerprint.sh`: uma leitura antes de começar e outra depois de cada etapa
  que muda o host, com `diff` vazio.
- Efeito colateral esperado: ao publicar `127.0.0.1:8443`, o Docker cria as
  regras de NAT dele em tempo de execução, como faz para qualquer container com
  porta publicada. A configuração do daemon e as regras do UFW não mudam.

## Arquitetura no host

```
notebook ──ssh -L 8443:127.0.0.1:8443──▶ VPS
                                          │
  container koi-control-api               │  uid 10001, gid koi, sem capabilities,
  127.0.0.1:8443 → :8000                  │  rootfs read-only, sem docker.sock,
  projeto Compose "koi-control"           │  segredo em /run/secrets (root:koi 0440)
             │
             │ /run/koi (montado :ro) → agent.sock  koi-agent:koi 0660
             │ + SO_PEERCRED: só uid 10001 (e root) são atendidos
             ▼
  koi-agent.service  User=koi-agent (sem root), CapabilityBoundingSet= vazio,
                     ProtectSystem=strict, seccomp, só AF_UNIX, 128M / 20% CPU
```

## O que será criado no servidor

| Recurso | Identificação usada pelo rollback |
|---|---|
| `~/koi-control-src` (só `shared/`, `host-agent/`, `deployment/`) | `compose.yaml` com `name: koi-control` |
| `~/koi-control-image` (imagem exportada + checksums) | arquivo `koi-control-api.image-id` |
| `~/koi-control-audit` (impressões digitais) | **mantido** no rollback, para conferência |
| grupo `koi`, usuário `koi-agent` (sem login, sem home) | `.install-state` + GECOS `koi-control agent` |
| `/opt/koi-control/` (código do agent, venv, segredo, registro) | presença do `.install-state` |
| `/etc/systemd/system/koi-agent.service` | linha `Description=koi-control host agent` |
| `/run/koi/` | dono `koi-agent` |
| container, rede e volume Docker | rótulo `com.docker.compose.project=koi-control` |
| imagem `koi-control-api:latest` | rótulo `io.koi-control.project=koi-control` |
| pacote apt `python3-venv` (só se faltar) | **não** é removido (inofensivo) |

---

## Etapa 0 — Build e exportação da imagem (notebook)

```bash
cd ~/Documents/koi-control
rm -rf release
bash deployment/scripts/export-image.sh
cat release/MANIFEST.txt
```

O script faz:
1. build **sem cache** (bases fixadas por digest, dependências por hash);
2. roda os testes da API **dentro** da imagem;
3. confere arquitetura `amd64`, usuário 10001, o rótulo do projeto e a ausência do CLI do docker;
4. gera `release/koi-control-api.tar.gz`, o `.sha256`, o `.image-id` e o `MANIFEST.txt`.

## Etapa 1 — Transferência (notebook)

Os `mkdir` sem `-p` falham se as pastas já existirem: nada é sobrescrito.
Só vão para a VPS o código do agent e os arquivos de deploy; a API vai dentro da imagem.

```bash
cd ~/Documents/koi-control
ssh pedro@IP_DA_VPS 'mkdir ~/koi-control-src ~/koi-control-image ~/koi-control-audit'
tar --exclude=__pycache__ --exclude='*.egg-info' --exclude=build --exclude=.pytest_cache \
    --exclude=.env --exclude='compose.override*' \
    -czf - shared host-agent deployment \
  | ssh pedro@IP_DA_VPS 'tar -xzf - -C ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt \
    pedro@IP_DA_VPS:~/koi-control-image/
```

## Etapa 2 — Pré-checagem (VPS, primeira execução, só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/precheck.sh
```

Só prossiga com `RESULTADO: sem conflitos.` O script verifica:
- root e arquitetura x86_64;
- grupo `koi`, usuário `koi-agent` e uid 10001 livres;
- caminhos livres e porta 8443 livre;
- Docker >= 28 e plugin compose;
- nenhum recurso rotulado `koi-control`;
- Python >= 3.12;
- arquivos transferidos presentes;
- espaço em disco.

Ele também **lista sem alterar** os containers, as portas expostas e o UFW.

## Etapa 3 — Linha de base (VPS, só leitura)

O filtro que identifica o Hermes é gravado **uma vez** em
`~/koi-control-audit/hermes-match` e lido daí por **todas** as execuções do
fingerprint (etapas 3, 4.6, 7 e rollback), mesmo em outra sessão SSH.

```bash
echo hermes > ~/koi-control-audit/hermes-match          # filtro padrão (detecção automática)
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/00-antes.txt && echo "linha de base ok"
cat ~/koi-control-audit/00-antes.txt
```

Se aparecer `ERRO: não achei o Hermes` (o arquivo terá `NENHUM container`), descubra o nome
e grave-o no lugar do padrão. Depois repita **o mesmo** comando de leitura:

```bash
sudo docker ps -a --format '{{.Names}}\t{{.Image}}'
echo NOME_DO_CONTAINER > ~/koi-control-audit/hermes-match
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/00-antes.txt && echo "linha de base ok"
```

Confira que a seção `## Hermes (filtro: …)` lista **só** o(s) container(s) do
Hermes, e anote o `inicio=`. Se ele mudar em qualquer leitura, o Hermes reiniciou.
Não altere `hermes-match` depois desta etapa: o filtro faz parte da saída, e
leituras com filtros diferentes nunca dão `diff` vazio.

## Etapa 4 — Host-agent (VPS, um bloco por vez)

### 4.1 Diretório e registro de instalação
```bash
sudo install -d -m 0755 -o root -g root /opt/koi-control
printf 'KOI_GID=\nCREATED_GROUP=0\nCREATED_USER=0\nINSTALLED_AT=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  | sudo install -m 0600 -o root -g root /dev/stdin /opt/koi-control/.install-state
sudo cat /opt/koi-control/.install-state
```

### 4.2 Grupo e usuário do agent
```bash
sudo groupadd --system koi
KOI_GID=$(getent group koi | cut -d: -f3)
sudo sed -i "s/^KOI_GID=.*/KOI_GID=$KOI_GID/; s/^CREATED_GROUP=.*/CREATED_GROUP=1/" /opt/koi-control/.install-state
sudo useradd --system --gid koi --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin --comment "koi-control agent" koi-agent
sudo sed -i "s/^CREATED_USER=.*/CREATED_USER=1/" /opt/koi-control/.install-state
id koi-agent; sudo cat /opt/koi-control/.install-state
```

### 4.3 Código do agent (dono root, ninguém mais escreve)
```bash
sudo cp -r ~/koi-control-src /opt/koi-control/src
sudo chown -R root:root /opt/koi-control/src
sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src
```

### 4.4 venv do agent pelo lock com hashes
```bash
dpkg -s python3-venv >/dev/null 2>&1 || sudo apt-get install -y python3-venv
sudo python3 -m venv /opt/koi-control/agent/.venv
sudo /opt/koi-control/agent/.venv/bin/pip install --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
```

### 4.5 Serviço do agent
```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-agent.service \
  /etc/systemd/system/koi-agent.service
sudo systemctl daemon-reload
sudo systemctl enable --now koi-agent.service
systemctl status koi-agent.service --no-pager
```

### 4.6 Validação isolada do agent (a API ainda não existe)
```bash
sudo ls -ld /run/koi && sudo ls -l /run/koi                  # drwxr-x--- koi-agent koi / srw-rw---- koi-agent koi
ps -o user=,group=,cmd= -C koi-agent || ps -eo user,group,cmd | grep '[k]oi-agent'   # usuário koi-agent, nunca root
grep -E '^Cap(Prm|Eff|Bnd)' /proc/$(systemctl show -p MainPID --value koi-agent)/status   # todos 0
sudo systemd-analyze security koi-agent.service --no-pager | tail -1
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
python3 /opt/koi-control/src/deployment/scripts/agent-smoke.py --expect-denied   # como pedro: barrado
sudo journalctl -u koi-agent.service -n 20 --no-pager
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/04-agent.txt
diff ~/koi-control-audit/00-antes.txt ~/koi-control-audit/04-agent.txt && echo "Hermes/UFW/SSH/Docker intactos"
```

Esperado: smoke como root `RESULTADO: ok`; como `pedro`, "negado pelas permissões";
capabilities zeradas; `diff` vazio. **Se qualquer item falhar, pare e vá ao rollback.**

## Etapa 5 — Imagem da API (VPS)

```bash
cd ~/koi-control-image
cat MANIFEST.txt
sha256sum -c koi-control-api.tar.gz.sha256                     # koi-control-api.tar.gz: OK
sudo docker load -i koi-control-api.tar.gz
test "$(sudo docker image inspect --format '{{.Id}}' koi-control-api:latest)" = "$(cat koi-control-api.image-id)" \
  && echo "image ID confere com o do notebook" || echo "DIVERGENTE: pare"
sudo docker image inspect koi-control-api:latest \
  --format 'arch={{.Architecture}} user={{.Config.User}} projeto={{index .Config.Labels "io.koi-control.project"}}'
```

## Etapa 6 — Segredo e configuração da API (VPS)

```bash
KOI_GID=$(getent group koi | cut -d: -f3); echo "KOI_GID=$KOI_GID"   # não pode sair vazio
sudo install -d -m 0700 -o root -g root /opt/koi-control/secrets
sudo sh -c 'umask 0377; python3 -c "import secrets; print(secrets.token_urlsafe(48))" > /opt/koi-control/secrets/koi_secret_key'
sudo chown root:koi /opt/koi-control/secrets/koi_secret_key
sudo chmod 0440 /opt/koi-control/secrets/koi_secret_key
sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env.example /opt/koi-control/src/deployment/.env
sudo sed -i "s/^KOI_GID=.*/KOI_GID=$KOI_GID/" /opt/koi-control/src/deployment/.env
sudo stat -c '%a %U:%G %n' /opt/koi-control/secrets /opt/koi-control/secrets/koi_secret_key /opt/koi-control/src/deployment/.env
```

Esperado: `700 root:root`, `440 root:koi`, `600 root:root`. O segredo nunca é impresso.

## Etapa 7 — API (VPS)

`--no-build` e `pull_policy: never` garantem que só a imagem carregada é usada.

```bash
cd /opt/koi-control/src/deployment
sudo docker compose -p koi-control config --quiet && echo "compose válido"
sudo docker compose -p koi-control up -d --no-build
sleep 15 && sudo docker compose -p koi-control ps                               # healthy
ss -Hltn 'sport = :8443'                                                        # SOMENTE 127.0.0.1:8443
sudo docker inspect koi-control-api --format '{{range .Mounts}}{{.Destination}} rw={{.RW}}  {{end}}'
sudo docker inspect koi-control-api --format '{{json .Mounts}}' | grep -c docker.sock          # 0
sudo docker inspect koi-control-api --format '{{json .Config.Env}}' | grep -c 'KOI_SECRET_KEY=' # 0
sudo docker exec koi-control-api sh -c 'id; grep -E "^(CapEff|NoNewPrivs)" /proc/self/status'  # CapEff 0, NoNewPrivs 1
curl -s http://127.0.0.1:8443/api/health                                        # {"status":"ok"}
sudo docker exec koi-control-api python -c "import asyncio; from app.services.agent_client import AgentClient; print(asyncio.run(AgentClient().call('agent.ping')))"
sudo docker compose -p koi-control logs --tail 20 api                           # sem "agent indisponível"
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/07-api.txt
diff ~/koi-control-audit/00-antes.txt ~/koi-control-audit/07-api.txt && echo "Hermes/UFW/SSH/Docker intactos"
```

## Etapa 8 — Administrador (VPS)

```bash
sudo docker compose -p koi-control exec api python -m app.cli create-admin --username pedro
```

## Etapa 9 — Acesso e conferência final

No notebook:
```bash
ssh -N -L 8443:127.0.0.1:8443 pedro@IP_DA_VPS
# abrir http://localhost:8443. A porta local TEM de ser 8443, senão o Origin não bate.
nc -vz -w3 IP_DA_VPS 8443      # deve FALHAR: a porta não está exposta
```

Hermes funcionando (além do `diff` vazio):
1. Mande uma mensagem para o bot no Telegram e confira a resposta.
2. Na VPS, sem erros novos:
   (mesma regra do fingerprint: nome **ou** imagem contendo o filtro)
   ```bash
   for id in $(sudo docker ps -a --format '{{.ID}} {{.Names}} {{.Image}}' \
                 | grep -i -- "$(cat ~/koi-control-audit/hermes-match)" | awk '{print $1}'); do
     sudo docker logs --since 30m "$id" 2>&1 | tail -20
   done
   ```

Depois que tudo estiver ok, a cópia de transferência pode sair:
`rm -rf ~/koi-control-src ~/koi-control-image`. A pasta `~/koi-control-audit` fica
(inclusive o `hermes-match`, usado pelo rollback).

---

## Rollback (remove somente o koi-control)

Funciona em qualquer etapa, inclusive com instalação parcial. O script é copiado
para fora de `/opt` antes, porque ele apaga `/opt/koi-control`:

```bash
cp /opt/koi-control/src/deployment/scripts/rollback.sh /tmp/koi-rollback.sh 2>/dev/null \
  || cp ~/koi-control-src/deployment/scripts/rollback.sh /tmp/koi-rollback.sh
cp /opt/koi-control/src/deployment/scripts/fingerprint.sh /tmp/koi-fingerprint.sh 2>/dev/null \
  || cp ~/koi-control-src/deployment/scripts/fingerprint.sh /tmp/koi-fingerprint.sh
sudo bash /tmp/koi-rollback.sh            # 1º: simulação
sudo bash /tmp/koi-rollback.sh --apply    # 2º: só depois de conferir a simulação
sudo bash /tmp/koi-fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/99-pos-rollback.txt
diff ~/koi-control-audit/00-antes.txt ~/koi-control-audit/99-pos-rollback.txt && echo "host igual ao de antes"
rm /tmp/koi-rollback.sh /tmp/koi-fingerprint.sh
```

Garantias do script:
- **Docker:** filtra só pelos rótulos do projeto `koi-control`. Nunca usa nome,
  `prune` ou `-f` em imagem, e nunca roda `compose down` de outro projeto.
- **systemd, arquivos, usuário e grupo:** só saem se a identificação confere.
  O grupo `koi` só é removido se não tiver membros fora do koi-control.
- **Ficam:** `~/koi-control-audit` (prova do antes e depois) e `python3-venv`.

## Cuidados

- **Docker × UFW:** portas publicadas pelo Docker passam por fora do UFW. O
  compose publica só em `127.0.0.1`. Não altere esse bind.
- **Nunca ative `PrivateUsers=` na unit:** o agent passaria a recusar a API (ver comentário na unit).
- **Senha do painel ≠ senha do Linux.** O admin vive no SQLite da API (volume `koi-control_koi-data`).
- **Nova versão da API:** siga a seção "Atualizar a API" abaixo.
- **Atualizar dependências:** edite `deployment/requirements/*.in`, rode
  `deployment/requirements/lock.sh` e os testes (`backend/tests/test_locks.py`
  garante que o lock cobre o `pyproject`).

## Acesso pelo Tailscale (opcional)

Alternativa ao túnel SSH: o Tailscale Serve publica o painel com HTTPS **só dentro
do tailnet** e repassa para `127.0.0.1:8443`. A API continua sem porta exposta na
internet e o UFW não muda.

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8443
tailscale serve status        # tem de mostrar "(tailnet only)"
```

Acrescente a origem do Tailscale às permitidas e recrie o container:
```bash
sudo sed -i 's#^KOI_ALLOWED_ORIGINS=.*#KOI_ALLOWED_ORIGINS=http://localhost:8443,http://127.0.0.1:8443,https://MAQUINA.TAILNET.ts.net#' \
  /opt/koi-control/src/deployment/.env
cd /opt/koi-control/src/deployment && sudo docker compose -p koi-control up -d --no-build --force-recreate
```

Sem isso, o login responde 403 "origem não permitida" (na tela: "Não foi possível
falar com a API") e o WebSocket é recusado.

- **Nunca use `tailscale funnel`**: deixaria o painel público na internet.
- Com mais aparelhos no tailnet, restrinja a porta 443 da VPS aos seus dispositivos
  numa ACL do Tailscale.

## Atualizar a API (nova imagem)

O agent, o segredo, o banco (volume `koi-control_koi-data`) e as sessões são
mantidos. A API fica fora do ar só durante a recriação do container (segundos).

**U1. Notebook:** gerar a imagem e enviar a imagem e o script de atualização.
O `scp` substitui só esses arquivos.
```bash
cd ~/Documents/koi-control
rm -rf release && bash deployment/scripts/export-image.sh
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt \
    pedro@IP_DA_VPS:~/koi-control-image/
scp deployment/scripts/update-api.sh pedro@IP_DA_VPS:~/koi-control-src/deployment/scripts/
```

**U2. VPS:** atualizar. O script para na primeira falha e só pula se a imagem
enviada já estiver rodando e healthy. Ele confere checksum e image ID, troca o
container, espera o healthy, testa health e API→agent, e compara o fingerprint
com a linha de base. A versão anterior fica em `~/koi-control-audit/previous-image-id`.
```bash
sudo bash ~/koi-control-src/deployment/scripts/update-api.sh
```

**Voltar atrás** (se a versão nova der problema):
```bash
sudo docker tag "$(cat ~/koi-control-audit/previous-image-id)" koi-control-api:latest
cd /opt/koi-control/src/deployment && sudo docker compose -p koi-control up -d --no-build
```

**U3. VPS:** quando a versão nova estiver aprovada, remover a anterior. Só sai se
tiver o rótulo do koi-control e nenhum container a usar. Sem `-f`.
```bash
OLD_ID=$(cat ~/koi-control-audit/previous-image-id)
[ "$(sudo docker image inspect "$OLD_ID" --format '{{index .Config.Labels "io.koi-control.project"}}')" = koi-control ] \
  && [ -z "$(sudo docker ps -aq --filter ancestor="$OLD_ID")" ] \
  && sudo docker image rm "$OLD_ID" && rm ~/koi-control-audit/previous-image-id
```
