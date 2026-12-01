# Deploy do módulo Docker (somente leitura) — sobre a instalação existente

> **Status: aguardando aprovação.** Nada deste documento foi executado na VPS.

## O que muda no servidor

| Mudança | Detalhe |
|---|---|
| grupo `koi-reader` (novo) | dono do socket do reader; só o koi-agent participa (via unit) |
| usuário `koi-dockerro` (novo) | sem login, sem home, GECOS `koi-control docker reader`. **Não** é adicionado ao grupo `docker` no `/etc/group` |
| `koi-docker-reader.service` (novo) | `SupplementaryGroups=docker` **só neste serviço**; sem capabilities; seccomp; só `AF_UNIX` |
| `koi-agent.service` (alterado) | ganha `SupplementaryGroups=koi-reader` e o caminho do socket do reader. **Nunca** o grupo `docker` |
| código em `/opt/koi-control/src` | versão nova; a anterior fica em `/opt/koi-control/src.pre-docker` para voltar atrás |
| imagem da API | nova, via `update-api.sh` (a atual fica em `previous-image-id`) |

**Não muda:** Hermes, UFW, SSH, `daemon.json`, `/etc/group` do Docker, o socket do Docker,
a imagem anterior da API (continua na VPS até sua aprovação).

**Risco aceito (decisão 1):** o processo do reader tem acesso ao socket do Docker,
o que equivale a root. Contenção: código mínimo só-GET com URLs fixas, entrada só do
uid do koi-agent, saída por allowlist, unit endurecida.

---

## M0. Notebook: gerar e enviar

```bash
cd ~/Documents/koi-control
rm -rf release && bash deployment/scripts/export-image.sh
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.new && mkdir ~/koi-control-src.new'
tar --exclude=__pycache__ --exclude='*.egg-info' --exclude=build --exclude=.pytest_cache \
    --exclude=.env --exclude='compose.override*' \
    -czf - shared host-agent deployment \
  | ssh pedro@IP_DA_VPS 'tar -xzf - -C ~/koi-control-src.new'
ssh pedro@IP_DA_VPS 'mv ~/koi-control-src ~/koi-control-src.pre-docker && mv ~/koi-control-src.new ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt pedro@IP_DA_VPS:~/koi-control-image/
```
Conferência: sha256 da imagem e de todos os arquivos, local × VPS (como nas etapas anteriores).

## M1. Pré-checagem (só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/precheck-docker-module.sh
```
Só segue com `RESULTADO: sem conflitos.` (instalação atual saudável, `koi-reader`/`koi-dockerro`
livres, `/run/koi-docker` e a unit do reader livres, código e imagem novos presentes).

## M2. Nova linha de base (só leitura)

O fingerprint ganhou a seção "Grupo docker", então a referência deste deploy é uma leitura nova:
```bash
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/00b-antes-docker.txt && echo "linha de base ok"
grep '^container /hermes' ~/koi-control-audit/00-antes.txt ~/koi-control-audit/00b-antes-docker.txt
```
A linha do Hermes tem de ser **igual** nas duas (mesmo `inicio`, `restarts=0`).

## M3. Grupo e usuário do reader

```bash
sudo groupadd --system koi-reader
READER_GID=$(getent group koi-reader | cut -d: -f3)
printf 'READER_GID=%s\nCREATED_READER_GROUP=1\nCREATED_READER_USER=0\n' "$READER_GID" \
  | sudo tee -a /opt/koi-control/.install-state >/dev/null
sudo useradd --system --gid koi-reader --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin --comment "koi-control docker reader" koi-dockerro
sudo sed -i 's/^CREATED_READER_USER=.*/CREATED_READER_USER=1/' /opt/koi-control/.install-state
id koi-dockerro                                   # SEM o grupo docker
getent group docker                               # membros iguais aos da pré-checagem
sudo cat /opt/koi-control/.install-state
```

## M4. Código novo (a versão anterior fica guardada)

```bash
sudo cp -r ~/koi-control-src /opt/koi-control/src.new
sudo chown -R root:root /opt/koi-control/src.new && sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src.new
# o .env entra DEPOIS do chmod -R (senão ganharia go+r)
sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env
sudo find /opt/koi-control/src.new -name .env -exec stat -c '%a %U:%G %n' {} \;   # 600 root:root
sudo mv /opt/koi-control/src /opt/koi-control/src.pre-docker
sudo mv /opt/koi-control/src.new /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
ls -l /opt/koi-control/agent/.venv/bin/koi-docker-reader
```
O agent em execução continua com o código antigo carregado até o reinício em M6.

## M5. Reader — validado SOZINHO

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-docker-reader.service \
  /etc/systemd/system/koi-docker-reader.service
sudo systemd-analyze verify /etc/systemd/system/koi-docker-reader.service
sudo systemctl daemon-reload
sudo systemctl enable --now koi-docker-reader.service
systemctl status koi-docker-reader.service --no-pager | head -8
sudo ls -ld /run/koi-docker && sudo ls -l /run/koi-docker     # koi-dockerro:koi-reader 0750 / 0660
P=$(systemctl show -p MainPID --value koi-docker-reader)
ps -o user=,group=,supgrp=,cmd= -p "$P"                         # koi-dockerro koi-reader docker
grep -E '^Cap(Prm|Eff|Bnd|Amb)|^NoNewPrivs|^Seccomp:' /proc/$P/status   # tudo 0, NoNewPrivs 1, Seccomp 2
sudo systemd-analyze security koi-docker-reader.service --no-pager | tail -1
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --reader
# isolamento: fora do serviço, nem koi-dockerro nem koi-agent alcançam o Docker; pedro não alcança o reader
sudo -u koi-dockerro python3 -c "import socket; socket.socket(socket.AF_UNIX).connect('/run/docker.sock')" 2>&1 | tail -1
sudo -u koi-agent    python3 -c "import socket; socket.socket(socket.AF_UNIX).connect('/run/docker.sock')" 2>&1 | tail -1
python3 /opt/koi-control/src/deployment/scripts/agent-smoke.py --expect-denied /run/koi-docker/reader.sock
sudo journalctl -u koi-docker-reader.service -n 20 --no-pager -o cat
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/M5-reader.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/M5-reader.txt && echo "Hermes/UFW/SSH/Docker intactos"
```
Esperado: smoke `RESULTADO: ok` (info, lista sem campos proibidos, `kill`/`exec`/`shell.exec`
e `system.snapshot` recusados); os dois `connect` dão `PermissionError`; `pedro` barrado; diff vazio.
**Se algo falhar: pare e rode o rollback do módulo.** O agent e a API ainda estão na versão anterior.

## M6. Agent com encaminhamento

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-agent.service \
  /etc/systemd/system/koi-agent.service
sudo systemctl daemon-reload
sudo systemctl restart koi-agent.service
sleep 2 && systemctl is-active koi-agent
P=$(systemctl show -p MainPID --value koi-agent)
ps -o user=,group=,supgrp=,cmd= -p "$P"                         # koi-agent koi koi-reader (NUNCA docker)
grep -E '^Cap(Prm|Eff|Bnd|Amb)' /proc/$P/status                  # tudo 0
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --docker
curl -s http://127.0.0.1:8443/api/health                         # a API atual continua no ar
```
A API antiga não conhece as rotas `/api/docker`, mas continua funcionando normalmente.

## M7. API nova

```bash
sudo bash ~/koi-control-src/deployment/scripts/update-api.sh --baseline ~/koi-control-audit/00b-antes-docker.txt
```
O script confere checksum e image ID, troca o container, espera healthy, testa health e
API→agent e compara o fingerprint com a linha de base nova.

## M8. Conferência final

No notebook (túnel aberto): tela **Docker** com containers, estado, health, CPU, memória,
rede e imagens; detalhe de um container; **logs só como admin**. Na VPS:
```bash
sudo docker exec koi-control-api python -c "
import sqlite3; c = sqlite3.connect('file:/data/koi.db?mode=ro', uri=True)
for r in c.execute(\"select ts, actor, action, target, success, detail from audit_log where action='docker.logs.read' order by id desc limit 3\"): print(r)"
grep '^container /hermes' ~/koi-control-audit/00-antes.txt "$(ls -t ~/koi-control-audit/U-*.txt | head -1)"
```
A auditoria mostra a leitura (tail, período, nº de linhas) **sem o conteúdo**; a linha do Hermes
segue igual à de antes do primeiro deploy. Depois, limpe as cópias:
`rm -rf ~/koi-control-src.pre-docker` (a de `/opt/koi-control/src.pre-docker` fica até você aprovar a versão).

---

## Rollback só do módulo

Volta à instalação anterior (API e agent sem Docker), removendo reader, usuário e grupo:
```bash
cp /opt/koi-control/src/deployment/scripts/rollback-docker-module.sh /tmp/koi-rb-docker.sh
sudo bash /tmp/koi-rb-docker.sh             # simulação
sudo bash /tmp/koi-rb-docker.sh --apply     # só depois de conferir
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/99-pos-rollback-docker.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/99-pos-rollback-docker.txt && echo "host igual ao de antes"
rm /tmp/koi-rb-docker.sh
```

O rollback **completo** (`rollback.sh`) também conhece o reader, o usuário e o grupo novos.
