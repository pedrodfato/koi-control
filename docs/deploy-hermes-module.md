# Deploy do leitor do Hermes (Fase 6) — sobre a instalação existente

> **Status: executado em 2026-12-03** (H0–H8, sudoers removido no fim). API `4fe3de3f` (anterior `90e0cd5f`);
> `systemd-analyze security` do leitor: 1.0 OK; isolamento provado (logs legíveis; `.env`/`config.yaml` negados;
> bind só leitura). Logs reais: 0 linhas não reconhecidas após o ajuste do aviso de reconexão do Telegram.
> `src.pre-hermes` (/opt e home) aguarda aprovação.

## O que muda no servidor

| Mudança | Detalhe |
|---|---|
| grupo `koi-hreader` (novo) | dono do socket do leitor; só o koi-agent participa (via unit) |
| usuário `koi-hermesro` (novo) | sem login, sem home, GECOS `koi-control hermes reader`, nenhum grupo extra |
| `koi-hermes-reader.service` (novo) | `BindReadOnlyPaths=/home/pedro/.hermes/logs:/run/koi-hermes-logs` + `ProtectHome=yes`; sem capabilities; seccomp; só `AF_UNIX` |
| `koi-agent.service` (alterado) | ganha `koi-hreader` em `SupplementaryGroups` e o caminho do socket |
| código em `/opt/koi-control/src` | versão nova; a anterior fica em `/opt/koi-control/src.pre-hermes` |
| imagem da API | nova, via `update-api.sh` |

**Não muda:** nada do Hermes (compose, `config.yaml`, `.env`, container, permissões de `~/.hermes`),
UFW, SSH, Docker, journald.

**Contenção:** o leitor só enxerga a pasta `logs/` montada só leitura; `.env` e `config.yaml` seguem
inacessíveis (provado em H5). Ele devolve só eventos classificados, nunca texto, usuário, chat ou sessão.

---

## H0. Notebook: gerar e enviar

```bash
cd ~/Documents/koi-control
rm -rf release && bash deployment/scripts/export-image.sh
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.new && mkdir ~/koi-control-src.new'
tar --exclude=__pycache__ --exclude='*.egg-info' --exclude=build --exclude=.pytest_cache \
    --exclude=.env --exclude='compose.override*' \
    -czf - shared host-agent deployment \
  | ssh pedro@IP_DA_VPS 'tar -xzf - -C ~/koi-control-src.new'
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.pre-hermes && mv ~/koi-control-src ~/koi-control-src.pre-hermes && mv ~/koi-control-src.new ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt pedro@IP_DA_VPS:~/koi-control-image/
```
Conferência: sha256 da imagem e dos arquivos, local × VPS.

## H1. Pré-checagem (só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/precheck-hermes-module.sh
```
Só segue com `RESULTADO: sem conflitos.`

## H2. Linha de base (só leitura)

O fingerprint não muda nesta fase; a referência continua `00c-antes-journal.txt`.
```bash
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/H2-antes-hermes.txt
diff ~/koi-control-audit/00c-antes-journal.txt ~/koi-control-audit/H2-antes-hermes.txt && echo "igual a 00c"
```

## H3. Grupo e usuário do leitor

```bash
sudo groupadd --system koi-hreader
HREADER_GID=$(getent group koi-hreader | cut -d: -f3)
printf 'HREADER_GID=%s\nCREATED_HREADER_GROUP=1\nCREATED_HREADER_USER=0\n' "$HREADER_GID" \
  | sudo tee -a /opt/koi-control/.install-state >/dev/null
sudo useradd --system --gid koi-hreader --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin --comment "koi-control hermes reader" koi-hermesro
sudo sed -i 's/^CREATED_HREADER_USER=.*/CREATED_HREADER_USER=1/' /opt/koi-control/.install-state
id koi-hermesro                                   # só koi-hreader
```

## H4. Código novo (a versão anterior fica guardada)

```bash
sudo rm -rf /opt/koi-control/src.new
sudo cp -r ~/koi-control-src /opt/koi-control/src.new
sudo chown -R root:root /opt/koi-control/src.new && sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src.new
sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env
sudo cmp /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env && echo ".env preservado"
sudo mv /opt/koi-control/src /opt/koi-control/src.pre-hermes
sudo mv /opt/koi-control/src.new /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
ls -l /opt/koi-control/agent/.venv/bin/koi-hermes-reader
```
O agent em execução continua com o código antigo carregado até o reinício em H6.

## H5. Leitor — validado SOZINHO, com prova de isolamento

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-hermes-reader.service \
  /etc/systemd/system/koi-hermes-reader.service
sudo systemd-analyze verify /etc/systemd/system/koi-hermes-reader.service
sudo systemctl daemon-reload
sudo systemctl enable --now koi-hermes-reader.service
systemctl is-active koi-hermes-reader
P=$(systemctl show -p MainPID --value koi-hermes-reader)
ps -o user=,group=,supgrp=,cmd= -p "$P"                          # koi-hermesro koi-hreader (sem outros grupos)
grep -E '^Cap(Prm|Eff|Bnd|Amb)|^NoNewPrivs|^Seccomp:' /proc/$P/status
sudo systemd-analyze security koi-hermes-reader.service --no-pager | tail -1
# isolamento, visto de DENTRO do namespace do leitor e com a identidade dele:
U=$(id -u koi-hermesro); G=$(getent group koi-hreader | cut -d: -f3)
sudo nsenter -t "$P" -m -S "$U" -G "$G" sh -c 'ls /run/koi-hermes-logs | head -3'             # lista os logs
sudo nsenter -t "$P" -m -S "$U" -G "$G" sh -c 'cat /home/pedro/.hermes/.env' 2>&1 | tail -1   # Permission denied
sudo nsenter -t "$P" -m -S "$U" -G "$G" sh -c 'cat /home/pedro/.hermes/config.yaml' 2>&1 | tail -1
sudo nsenter -t "$P" -m -S "$U" -G "$G" sh -c 'touch /run/koi-hermes-logs/x' 2>&1 | tail -1  # Read-only file system
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --hermes-reader
python3 /opt/koi-control/src/deployment/scripts/agent-smoke.py --expect-denied /run/koi-hermes/reader.sock
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/H5-leitor.txt
diff ~/koi-control-audit/00c-antes-journal.txt ~/koi-control-audit/H5-leitor.txt && echo "Hermes/UFW/SSH/Docker intactos"
```
Esperado: o leitor lista os logs, mas leva "Permission denied" no `.env` e no `config.yaml` e
"Read-only file system" ao tentar escrever; smoke com eventos reais das últimas 24 h, modelo/provedor
e **não reconhecidas = 0** (se houver linhas não reconhecidas, os esqueletos mascarados são revisados
antes de seguir); `pedro` barrado; diff vazio. **Se algo falhar: rollback do módulo.**

## H6. Agent com o grupo do leitor

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-agent.service \
  /etc/systemd/system/koi-agent.service
sudo systemctl daemon-reload
sudo systemctl restart koi-agent.service
sleep 2 && systemctl is-active koi-agent
P=$(systemctl show -p MainPID --value koi-agent)
ps -o user=,group=,supgrp=,cmd= -p "$P"        # koi-agent koi koi-reader,koi-jreader,koi-hreader (NUNCA docker/systemd-journal)
grep -E '^Cap(Prm|Eff|Bnd|Amb)' /proc/$P/status
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --docker
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --journal --unit=ssh.service
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --hermes
curl -s http://127.0.0.1:8443/api/health
```

## H7. API nova

```bash
sudo bash ~/koi-control-src/deployment/scripts/update-api.sh --baseline ~/koi-control-audit/00c-antes-journal.txt
```

## H8. Conferência final

No navegador: **Hermes** (tecla 7) com container, gateway, Telegram, modelo/provedor, atividade e
linha do tempo; nenhum nome, chat ou texto de conversa. Depois de aprovar:
`sudo rm -rf /opt/koi-control/src.pre-hermes` e `rm -rf ~/koi-control-src.pre-hermes`.

---

## Rollback só do módulo

```bash
cp /opt/koi-control/src/deployment/scripts/rollback-hermes-module.sh /tmp/koi-rb-hermes.sh
sudo bash /tmp/koi-rb-hermes.sh             # simulação
sudo bash /tmp/koi-rb-hermes.sh --apply     # só depois de conferir
sudo bash ~/koi-control-src.pre-hermes/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/99-pos-rollback-hermes.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/99-pos-rollback-hermes.txt && echo "host igual ao de antes"
rm /tmp/koi-rb-hermes.sh
```
O rollback **completo** (`rollback.sh`) também conhece o leitor, o usuário e o grupo novos.
