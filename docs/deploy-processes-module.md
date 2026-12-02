# Deploy do módulo Processes (somente leitura) — sobre a instalação existente

> **Status: executado em 2026-12-02** (P0–P5, sudoers temporário removido no fim). API na imagem
> `b630e3f1`; versão anterior `22f706cd` em `previous-image-id`; fingerprint igual a `00b-antes-docker.txt`.
> Ainda na VPS até você aprovar a versão: `/opt/koi-control/src.pre-processes` e `~/koi-control-src.pre-processes`.

## O que muda no servidor

| Mudança | Detalhe |
|---|---|
| código em `/opt/koi-control/src` | versão nova; a anterior fica em `/opt/koi-control/src.pre-processes` |
| pacotes do agent (`koi-shared`, `koi-agent`) | reinstalados na venv do agent, sem dependências novas |
| `koi-agent.service` | só **reiniciado** (a unit não muda) |
| imagem da API | nova, via `update-api.sh` (a atual fica em `previous-image-id`) |
| banco da API | ganha a tabela `process_samples` (criada sozinha na subida) |

**Não muda:** unit do agent e do reader, usuários, grupos, permissões, `.env`, segredo,
Hermes, UFW, SSH, daemon Docker. O agent continua sem root e sem capabilities.

**Por que funciona sem privilégio:** o `/proc` da VPS não usa `hidepid` (conferido em
2026-12-02), então o `koi-agent` enxerga todos os processos. Campos que exigem privilégio
(`exe` de processos de outros usuários) voltam vazios, como previsto.

---

## P0. Notebook: gerar e enviar

```bash
cd ~/Documents/koi-control
rm -rf release && bash deployment/scripts/export-image.sh
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.new && mkdir ~/koi-control-src.new'
tar --exclude=__pycache__ --exclude='*.egg-info' --exclude=build --exclude=.pytest_cache \
    --exclude=.env --exclude='compose.override*' \
    -czf - shared host-agent deployment \
  | ssh pedro@IP_DA_VPS 'tar -xzf - -C ~/koi-control-src.new'
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.pre-processes && mv ~/koi-control-src ~/koi-control-src.pre-processes && mv ~/koi-control-src.new ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt pedro@IP_DA_VPS:~/koi-control-image/
```
Conferência: sha256 da imagem e dos arquivos `.py` de `shared/` e `host-agent/`, local × VPS.

## P1. Linha de base (só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/P1-antes-processes.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/P1-antes-processes.txt && echo "igual à linha de base"
```
Só segue com diff vazio.

## P2. Código novo do agent (a versão anterior fica guardada)

```bash
sudo rm -rf /opt/koi-control/src.new /opt/koi-control/src.pre-processes
sudo cp -r ~/koi-control-src /opt/koi-control/src.new
sudo chown -R root:root /opt/koi-control/src.new && sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src.new
# o .env entra DEPOIS do chmod -R (senão ganharia go+r); preserva as origens do Tailscale
sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env
sudo find /opt/koi-control/src.new -name .env -exec stat -c '%a %U:%G %n' {} \;   # 600 root:root
sudo mv /opt/koi-control/src /opt/koi-control/src.pre-processes
sudo mv /opt/koi-control/src.new /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
diff <(sudo cat /opt/koi-control/src.pre-processes/deployment/systemd/koi-agent.service) \
     /opt/koi-control/src/deployment/systemd/koi-agent.service && echo "unit sem mudanças"
```

## P3. Reiniciar o agent e validar

```bash
sudo systemctl restart koi-agent.service
sleep 2 && systemctl is-active koi-agent
P=$(systemctl show -p MainPID --value koi-agent)
ps -o user=,group=,supgrp=,cmd= -p "$P"                         # koi-agent koi koi-reader (NUNCA docker)
grep -E '^Cap(Prm|Eff|Bnd|Amb)|^NoNewPrivs' /proc/$P/status      # Cap* 0, NoNewPrivs 1
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --docker
curl -s http://127.0.0.1:8443/api/health                         # a API atual continua no ar
```
Esperado no smoke: `processes: N zumbis Z campos extras nenhum`, `processes.list com params:
invalid_params` e `RESULTADO: ok` nas duas execuções. A API antiga ainda não conhece
`/api/processes`, mas continua funcionando.
**Se algo falhar: rollback do agent (abaixo).**

## P4. API nova

```bash
sudo bash ~/koi-control-src/deployment/scripts/update-api.sh --baseline ~/koi-control-audit/00b-antes-docker.txt
```
O script confere checksum e image ID, troca o container, espera healthy, testa health e
API→agent e compara o fingerprint com a linha de base (tem de sair vazio).

## P5. Conferência final

No navegador (Tailscale ou túnel): tela **Processos** com a lista, busca por PID, ordenação
e, depois de ~2 min, o gráfico de histórico. Na VPS:
```bash
sudo docker exec koi-control-api python -c "
import sqlite3; c = sqlite3.connect('file:/data/koi.db?mode=ro', uri=True)
print(c.execute('select count(distinct ts), count(*) from process_samples').fetchone())"
```
Depois de aprovar a versão: `sudo rm -rf /opt/koi-control/src.pre-processes` e
`rm -rf ~/koi-control-src.pre-processes`.

---

## Rollback

**Só a API:**
```bash
sudo docker tag "$(cat ~/koi-control-audit/previous-image-id)" koi-control-api:latest
cd /opt/koi-control/src/deployment && sudo docker compose -p koi-control up -d --no-build
```
A tabela `process_samples` fica no banco sem uso; a API antiga a ignora.

**Agent (código anterior):**
```bash
sudo mv /opt/koi-control/src /opt/koi-control/src.processes-falhou
sudo mv /opt/koi-control/src.pre-processes /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo systemctl restart koi-agent.service
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
```
