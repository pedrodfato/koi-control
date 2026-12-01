#!/usr/bin/env bash
# Atualiza a API para a imagem em ~/koi-control-image. Para na primeira falha.
#   sudo bash ~/koi-control-src/deployment/scripts/update-api.sh [--baseline ARQUIVO]
# --baseline: fingerprint de referência (padrão ~/koi-control-audit/00-antes.txt)
# Não remove a imagem anterior: o ID dela fica em ~/koi-control-audit/previous-image-id
# para voltar atrás ou removê-la depois (ver docs/deploy.md, "Atualizar a API").
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "rode com sudo"; exit 2; }
home=$(getent passwd "${SUDO_USER:?rode via sudo a partir do seu usuário}" | cut -d: -f6)
IMG_DIR=$home/koi-control-image
AUDIT=$home/koi-control-audit
DEPLOY=/opt/koi-control/src/deployment
FP=$home/koi-control-src/deployment/scripts/fingerprint.sh

BASELINE=$AUDIT/00-antes.txt
if [[ ${1:-} == --baseline ]]; then
  BASELINE=${2:?informe o arquivo de --baseline}
fi
[[ -f $BASELINE ]] || { echo "baseline não encontrado: $BASELINE"; exit 2; }

step() { printf '\n== %s\n' "$*"; }

step "imagem atual"
OLD_ID=$(docker inspect koi-control-api --format '{{.Image}}')
echo "$OLD_ID"

step "conferência do arquivo"
cat "$IMG_DIR/MANIFEST.txt"
(cd "$IMG_DIR" && sha256sum -c koi-control-api.tar.gz.sha256)
EXPECTED=$(cat "$IMG_DIR/koi-control-api.image-id")
# Só pula se o container já estiver RODANDO e healthy na imagem enviada. Se uma
# tentativa anterior deixou o container parado na imagem nova, segue e recria.
STATE=$(docker inspect koi-control-api --format '{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{end}}')
if [[ $EXPECTED == "$OLD_ID" && $STATE == running/healthy ]]; then
  echo "a imagem enviada já está rodando e healthy; nada a fazer"; exit 0
fi
echo "estado do container: $STATE"

step "docker load"
docker load -i "$IMG_DIR/koi-control-api.tar.gz"
NEW_ID=$(docker image inspect --format '{{.Id}}' koi-control-api:latest)
[[ $NEW_ID == "$EXPECTED" ]] || { echo "ID divergente: $NEW_ID != $EXPECTED"; exit 1; }
echo "image ID confere: $NEW_ID"
# guarda a versão anterior só numa troca real; numa nova tentativa após falha
# (container já na imagem nova), mantém o registro da última versão boa
if [[ $OLD_ID != "$NEW_ID" ]]; then
  echo "$OLD_ID" >"$AUDIT/previous-image-id"
  chown "$SUDO_USER": "$AUDIT/previous-image-id"
fi

step "troca do container"
cd "$DEPLOY"
docker compose -p koi-control up -d --no-build
for _ in $(seq 1 30); do
  [[ $(docker inspect koi-control-api --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>/dev/null) == healthy ]] && break
  sleep 2
done
docker compose -p koi-control ps
[[ $(docker inspect koi-control-api --format '{{.Image}}') == "$NEW_ID" ]] || { echo "container não está na imagem nova"; exit 1; }
[[ $(docker inspect koi-control-api --format '{{.State.Health.Status}}') == healthy ]] || { echo "container não ficou healthy"; exit 1; }
echo "container na imagem nova e healthy"

step "conferências"
curl -fsS http://127.0.0.1:8443/api/health; echo
docker exec koi-control-api python -c "import asyncio; from app.services.agent_client import AgentClient; print('API->agent', asyncio.run(AgentClient().call('agent.ping')))"
ss -Hltn 'sport = :8443'

step "fingerprint"
out=$AUDIT/U-$(date -u +%Y%m%dT%H%M%SZ).txt
bash "$FP" --match "$(cat "$AUDIT/hermes-match")" >"$out"
chown "$SUDO_USER": "$out"
diff "$BASELINE" "$out" && echo "Hermes/UFW/SSH/Docker intactos (comparado com $(basename "$BASELINE"))"

step "pronto"
echo "versão anterior (para voltar atrás): $(cat "$AUDIT/previous-image-id" 2>/dev/null || echo nenhuma)"
