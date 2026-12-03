# Deploy do módulo Services (somente leitura) — sobre a instalação existente

> **Status: executado em 2026-12-02** (P0–P5, sudoers temporário removido no fim). API na imagem
> `0bd3dd11`; versão anterior `b630e3f1` em `previous-image-id`; fingerprint igual a `00b-antes-docker.txt`.
> `services.list` validado no sandbox real do agent (258 units). Cópias `src.pre-services` aguardam aprovação.

## O que muda no servidor

| Mudança | Detalhe |
|---|---|
| código em `/opt/koi-control/src` | versão nova; a anterior fica em `/opt/koi-control/src.pre-services` |
| pacotes do agent (`koi-shared`, `koi-agent`) | reinstalados na venv do agent, sem dependências novas |
| `koi-agent.service` | só **reiniciado** (a unit não muda) |
| imagem da API | nova, via `update-api.sh` (a atual fica em `previous-image-id`) |
| banco da API | ganha a tabela `service_events` (criada sozinha na subida) |

**Não muda:** unit do agent e do reader, usuários, grupos, permissões, `.env`, segredo,
Hermes, UFW, SSH, daemon Docker. O agent continua sem root e sem capabilities.

**Novidade de execução:** o agent passa a executar `/usr/bin/systemctl` com argumentos fixos
(`show` e `list-unit-files`), como usuário comum, só leitura pelo D-Bus. Nenhum parâmetro vem
do navegador.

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
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.pre-services && mv ~/koi-control-src ~/koi-control-src.pre-services && mv ~/koi-control-src.new ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt pedro@IP_DA_VPS:~/koi-control-image/
```
Conferência: sha256 da imagem e dos arquivos `.py` de `shared/` e `host-agent/`, local × VPS.

## P1. Linha de base (só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/P1-antes-services.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/P1-antes-services.txt && echo "igual à linha de base"
```
Só segue com diff vazio.

## P2. Código novo do agent (a versão anterior fica guardada)

```bash
sudo rm -rf /opt/koi-control/src.new /opt/koi-control/src.pre-services
sudo cp -r ~/koi-control-src /opt/koi-control/src.new
sudo chown -R root:root /opt/koi-control/src.new && sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src.new
# o .env entra DEPOIS do chmod -R (senão ganharia go+r); preserva as origens do Tailscale
sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env
sudo find /opt/koi-control/src.new -name .env -exec stat -c '%a %U:%G %n' {} \;   # 600 root:root
sudo mv /opt/koi-control/src /opt/koi-control/src.pre-services
sudo mv /opt/koi-control/src.new /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
diff <(sudo cat /opt/koi-control/src.pre-services/deployment/systemd/koi-agent.service) \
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
Esperado no smoke: `services: N com falha F campos extras nenhum` (prova que o `systemctl`
funciona dentro do sandbox real do agent), `services.list com params: invalid_params`, a linha de
`processes` como antes e `RESULTADO: ok` nas duas execuções. A API antiga ainda não conhece
`/api/services`, mas continua funcionando. Se `services.list` falhar com `systemd_unavailable`,
**pare e faça o rollback do agent**: o módulo Processes continua no ar com o código anterior.
**Se algo falhar: rollback do agent (abaixo).**

## P4. API nova

```bash
sudo bash ~/koi-control-src/deployment/scripts/update-api.sh --baseline ~/koi-control-audit/00b-antes-docker.txt
```
O script confere checksum e image ID, troca o container, espera healthy, testa health e
API→agent e compara o fingerprint com a linha de base (tem de sair vazio).

## P5. Conferência final

No navegador (Tailscale ou túnel): tela **Serviços** com os destaques (docker, containerd,
ssh.socket + ssh.service "sob demanda", tailscaled, koi-agent, koi-docker-reader), filtros e
detalhe. Na VPS, a API registra só transições (nenhuma na primeira leitura):
```bash
sudo docker exec koi-control-api python -c "
import sqlite3; c = sqlite3.connect('file:/data/koi.db?mode=ro', uri=True)
print(c.execute('select count(*) from service_events').fetchone())"
```
Depois de aprovar a versão: `sudo rm -rf /opt/koi-control/src.pre-services` e
`rm -rf ~/koi-control-src.pre-services`.

---

## Rollback

**Só a API:**
```bash
sudo docker tag "$(cat ~/koi-control-audit/previous-image-id)" koi-control-api:latest
cd /opt/koi-control/src/deployment && sudo docker compose -p koi-control up -d --no-build
```
A tabela `service_events` fica no banco sem uso; a API antiga a ignora.

**Agent (código anterior):**
```bash
sudo mv /opt/koi-control/src /opt/koi-control/src.services-falhou
sudo mv /opt/koi-control/src.pre-services /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo systemctl restart koi-agent.service
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
```
