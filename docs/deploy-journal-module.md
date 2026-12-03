# Deploy do leitor do journal (Fase 3) — sobre a instalação existente

> **Status: executado em 2026-12-03** (J0–J8, sudoers temporário removido no fim). API na imagem
> `e3f64170` (anterior `0bd3dd11` em `previous-image-id`); nova linha de base `00c-antes-journal.txt`;
> `systemd-analyze security` do leitor: 1.0 OK. `src.pre-journal` (em /opt e no home) aguarda aprovação.

## O que muda no servidor

| Mudança | Detalhe |
|---|---|
| grupo `koi-jreader` (novo) | dono do socket do leitor; só o koi-agent participa (via unit) |
| usuário `koi-journalro` (novo) | sem login, sem home, GECOS `koi-control journal reader`. **Não** entra no grupo `systemd-journal` no `/etc/group` |
| `koi-journal-reader.service` (novo) | `SupplementaryGroups=systemd-journal` **só neste serviço**; sem capabilities; seccomp; só `AF_UNIX` |
| `koi-agent.service` (alterado) | ganha `SupplementaryGroups=... koi-jreader` e o caminho do socket do leitor. **Nunca** `systemd-journal`/`adm` |
| código em `/opt/koi-control/src` | versão nova; a anterior fica em `/opt/koi-control/src.pre-journal` |
| imagem da API | nova, via `update-api.sh` (a atual fica em `previous-image-id`) |
| `fingerprint.sh` | ganha a seção "Grupos de leitura do journal" (membros de `systemd-journal` e `adm`) |
| limpeza aprovada | `/opt/koi-control/src.pre-processes` e `src.pre-services` são removidas |

**Não muda:** Hermes, UFW, SSH, `journald.conf`, membros de `systemd-journal`/`adm`/`docker`,
`daemon.json`, `.env`, segredo.

**Risco aceito:** o processo do leitor lê o journal inteiro. Contenção: só o uid do koi-agent
conecta, só a operação `journal.unit_logs` (unit validada, até 500 linhas, até 7 dias), `journalctl`
com argumentos fixos, allowlist de campos, só admin na API e cada leitura auditada.

---

## J0. Notebook: gerar e enviar

```bash
cd ~/Documents/koi-control
rm -rf release && bash deployment/scripts/export-image.sh
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.new && mkdir ~/koi-control-src.new'
tar --exclude=__pycache__ --exclude='*.egg-info' --exclude=build --exclude=.pytest_cache \
    --exclude=.env --exclude='compose.override*' \
    -czf - shared host-agent deployment \
  | ssh pedro@IP_DA_VPS 'tar -xzf - -C ~/koi-control-src.new'
ssh pedro@IP_DA_VPS 'rm -rf ~/koi-control-src.pre-journal && mv ~/koi-control-src ~/koi-control-src.pre-journal && mv ~/koi-control-src.new ~/koi-control-src'
scp release/koi-control-api.tar.gz release/koi-control-api.tar.gz.sha256 \
    release/koi-control-api.image-id release/MANIFEST.txt pedro@IP_DA_VPS:~/koi-control-image/
```
Conferência: sha256 da imagem e dos arquivos, local × VPS.

## J1. Pré-checagem (só leitura)

```bash
sudo bash ~/koi-control-src/deployment/scripts/precheck-journal-module.sh
```
Só segue com `RESULTADO: sem conflitos.`

## J2. Linha de base antiga confirmada e linha de base nova (só leitura)

O fingerprint novo tem uma seção a mais, então a referência deste deploy é uma leitura nova.
Antes, a leitura com o script **anterior** tem de bater com `00b`:
```bash
sudo bash ~/koi-control-src.pre-journal/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/J2-antes-script-antigo.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/J2-antes-script-antigo.txt && echo "igual a 00b"
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/00c-antes-journal.txt && echo "linha de base nova ok"
grep -A2 '^## Grupos de leitura do journal' ~/koi-control-audit/00c-antes-journal.txt
```

## J3. Grupo e usuário do leitor

```bash
sudo groupadd --system koi-jreader
JREADER_GID=$(getent group koi-jreader | cut -d: -f3)
printf 'JREADER_GID=%s\nCREATED_JREADER_GROUP=1\nCREATED_JREADER_USER=0\n' "$JREADER_GID" \
  | sudo tee -a /opt/koi-control/.install-state >/dev/null
sudo useradd --system --gid koi-jreader --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin --comment "koi-control journal reader" koi-journalro
sudo sed -i 's/^CREATED_JREADER_USER=.*/CREATED_JREADER_USER=1/' /opt/koi-control/.install-state
id koi-journalro                                  # SEM systemd-journal
getent group systemd-journal adm                  # membros iguais aos da pré-checagem
```

## J4. Código novo (a versão anterior fica guardada)

```bash
sudo rm -rf /opt/koi-control/src.pre-processes /opt/koi-control/src.pre-services   # limpeza aprovada
sudo rm -rf /opt/koi-control/src.new
sudo cp -r ~/koi-control-src /opt/koi-control/src.new
sudo chown -R root:root /opt/koi-control/src.new && sudo chmod -R u+rwX,go+rX,go-w /opt/koi-control/src.new
sudo install -m 0600 -o root -g root /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env
sudo cmp /opt/koi-control/src/deployment/.env /opt/koi-control/src.new/deployment/.env && echo ".env preservado"
sudo mv /opt/koi-control/src /opt/koi-control/src.pre-journal
sudo mv /opt/koi-control/src.new /opt/koi-control/src
sudo /opt/koi-control/agent/.venv/bin/pip install -q --require-hashes --only-binary=:all: \
  -r /opt/koi-control/src/deployment/requirements/agent.lock
sudo /opt/koi-control/agent/.venv/bin/pip install -q --force-reinstall --no-deps --no-index --no-build-isolation \
  /opt/koi-control/src/shared /opt/koi-control/src/host-agent
sudo /opt/koi-control/agent/.venv/bin/pip check
ls -l /opt/koi-control/agent/.venv/bin/koi-journal-reader
```
O agent em execução continua com o código antigo carregado até o reinício em J6.

## J5. Leitor — validado SOZINHO

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-journal-reader.service \
  /etc/systemd/system/koi-journal-reader.service
sudo systemd-analyze verify /etc/systemd/system/koi-journal-reader.service
sudo systemctl daemon-reload
sudo systemctl enable --now koi-journal-reader.service
systemctl status koi-journal-reader.service --no-pager | head -8
sudo ls -ld /run/koi-journal && sudo ls -l /run/koi-journal     # koi-journalro:koi-jreader 0750 / 0660
P=$(systemctl show -p MainPID --value koi-journal-reader)
ps -o user=,group=,supgrp=,cmd= -p "$P"                          # koi-journalro koi-jreader systemd-journal
grep -E '^Cap(Prm|Eff|Bnd|Amb)|^NoNewPrivs|^Seccomp:' /proc/$P/status   # Cap* 0, NoNewPrivs 1, Seccomp 2
sudo systemd-analyze security koi-journal-reader.service --no-pager | tail -1
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --journal-reader --unit=ssh.service
# isolamento: fora do serviço, nem koi-journalro nem koi-agent leem o journal do sistema; pedro não alcança o leitor
sudo -u koi-journalro journalctl -q -u ssh.service -n 1 --no-pager | wc -l     # 0
sudo -u koi-agent     journalctl -q -u ssh.service -n 1 --no-pager | wc -l     # 0
python3 /opt/koi-control/src/deployment/scripts/agent-smoke.py --expect-denied /run/koi-journal/reader.sock
sudo journalctl -u koi-journal-reader.service -n 20 --no-pager -o cat
sudo bash ~/koi-control-src/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/J5-leitor.txt
diff ~/koi-control-audit/00c-antes-journal.txt ~/koi-control-audit/J5-leitor.txt && echo "Hermes/UFW/SSH/Docker/grupos intactos"
```
Esperado: smoke `RESULTADO: ok` com linhas reais do `ssh.service` (prova que o grupo funciona só
dentro da unit), operações e unit hostil recusadas; os dois `wc -l` em 0; `pedro` barrado; diff vazio.
**Se algo falhar: pare e rode o rollback do módulo.** O agent e a API ainda estão na versão anterior.

## J6. Agent com o grupo do leitor

```bash
sudo install -m 0644 -o root -g root /opt/koi-control/src/deployment/systemd/koi-agent.service \
  /etc/systemd/system/koi-agent.service
sudo systemctl daemon-reload
sudo systemctl restart koi-agent.service
sleep 2 && systemctl is-active koi-agent
P=$(systemctl show -p MainPID --value koi-agent)
ps -o user=,group=,supgrp=,cmd= -p "$P"        # koi-agent koi koi-reader,koi-jreader (NUNCA docker/systemd-journal)
grep -E '^Cap(Prm|Eff|Bnd|Amb)' /proc/$P/status
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --docker
sudo /opt/koi-control/agent/.venv/bin/python /opt/koi-control/src/deployment/scripts/agent-smoke.py --journal --unit=ssh.service
curl -s http://127.0.0.1:8443/api/health
```

## J7. API nova

```bash
sudo bash ~/koi-control-src/deployment/scripts/update-api.sh --baseline ~/koi-control-audit/00c-antes-journal.txt
```

## J8. Conferência final

No navegador: **Serviços** → `ssh.service` → "carregar logs". Na VPS:
```bash
sudo docker exec koi-control-api python -c "
import sqlite3; c = sqlite3.connect('file:/data/koi.db?mode=ro', uri=True)
for r in c.execute(\"select ts, actor, target, success, detail from audit_log where action='journal.logs.read' order by id desc limit 3\"): print(r)"
grep '^container /hermes' ~/koi-control-audit/00-antes.txt "$(ls -t ~/koi-control-audit/U-*.txt | head -1)"
```
A auditoria mostra a leitura (linhas, período, quantas voltaram) **sem o conteúdo**; a linha do
Hermes segue igual. Depois de aprovar: `sudo rm -rf /opt/koi-control/src.pre-journal` e
`rm -rf ~/koi-control-src.pre-journal`.

---

## Rollback só do módulo

```bash
cp /opt/koi-control/src/deployment/scripts/rollback-journal-module.sh /tmp/koi-rb-journal.sh
sudo bash /tmp/koi-rb-journal.sh             # simulação
sudo bash /tmp/koi-rb-journal.sh --apply     # só depois de conferir
sudo bash ~/koi-control-src.pre-journal/deployment/scripts/fingerprint.sh --match "$(cat ~/koi-control-audit/hermes-match)" \
  > ~/koi-control-audit/99-pos-rollback-journal.txt
diff ~/koi-control-audit/00b-antes-docker.txt ~/koi-control-audit/99-pos-rollback-journal.txt && echo "host igual ao de antes"
rm /tmp/koi-rb-journal.sh
```
O rollback **completo** (`rollback.sh`) também conhece o leitor, o usuário e o grupo novos.
