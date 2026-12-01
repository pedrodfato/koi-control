#!/usr/bin/env bash
# Remove SOMENTE o que pertence ao koi-control. Por padrão só SIMULA.
#   sudo bash rollback.sh            # mostra o que seria removido
#   sudo bash rollback.sh --apply    # remove
#
# Cada recurso só é removido se for identificado como do koi-control:
#   Docker   → rótulo com.docker.compose.project=koi-control (containers, volumes,
#              redes) ou io.koi-control.project=koi-control (imagem). Nunca por nome.
#              A imagem chega por `docker load`; nenhuma imagem base é baixada na VPS.
#   systemd  → unit cuja Description é a do koi-control.
#   arquivos → /opt/koi-control só com o registro .install-state presente.
#   usuário/grupo → só se o registro diz que a instalação os criou e tudo confere.
# Nunca usa prune, nunca usa -f em imagem, nunca toca em outro projeto Compose.
set -euo pipefail

PROJECT=koi-control
COMPOSE_LABEL="com.docker.compose.project=$PROJECT"
IMAGE_LABEL="io.koi-control.project=$PROJECT"
STATE=/opt/koi-control/.install-state
UNIT=/etc/systemd/system/koi-agent.service
UNIT_MARKER="Description=koi-control host agent"
AGENT_GECOS="koi-control agent"

APPLY=0
[[ ${1:-} == "--apply" ]] && APPLY=1

run()  { if ((APPLY)); then echo "  + $*"; "$@"; else echo "  [simulação] $*"; fi; }
keep() { echo "  - mantido: $*"; }
section() { printf '\n== %s ==\n' "$*"; }

# Lê o registro sem executá-lo (nada de `source`): só CHAVE=valor simples.
declare -A ST=()
if [[ -f $STATE ]]; then
  while IFS='=' read -r k v; do
    [[ $k =~ ^[A-Z_]+$ && $v =~ ^[A-Za-z0-9_.:-]*$ ]] && ST[$k]=$v
  done <"$STATE"
fi

((APPLY)) && echo "MODO: remoção" || echo "MODO: simulação (nada será alterado; use --apply)"

section "Docker"
if command -v docker >/dev/null; then
  for id in $(docker ps -aq --filter "label=$COMPOSE_LABEL"); do
    run docker rm -f "$id"   # -f só para containers já filtrados pelo rótulo do projeto
  done
  for v in $(docker volume ls -q --filter "label=$COMPOSE_LABEL"); do run docker volume rm "$v"; done
  for n in $(docker network ls -q --filter "label=$COMPOSE_LABEL"); do run docker network rm "$n"; done
  for i in $(docker images -q --filter "label=$IMAGE_LABEL" | sort -u); do run docker image rm "$i"; done

fi

section "systemd"
if [[ -f $UNIT ]] && grep -qF "$UNIT_MARKER" "$UNIT"; then
  run systemctl disable --now koi-agent.service
  run rm -f "$UNIT"
  run systemctl daemon-reload
  run systemctl reset-failed koi-agent.service || true
elif [[ -e $UNIT ]]; then
  keep "$UNIT (não tem a assinatura do koi-control)"
else
  keep "nenhuma unit koi-agent"
fi

section "Arquivos"
if [[ -d /run/koi ]] && [[ $(stat -c %U /run/koi) == koi-agent ]]; then
  run rm -rf /run/koi
else
  keep "/run/koi (ausente ou não pertence a koi-agent)"
fi
if [[ -f $STATE ]]; then
  run rm -rf /opt/koi-control
else
  keep "/opt/koi-control (sem registro .install-state)"
fi
src_home=$(getent passwd "${SUDO_USER:-}" | cut -d: -f6 || true)
if [[ -n $src_home && -f $src_home/koi-control-src/deployment/compose.yaml ]] \
  && grep -qx 'name: koi-control' "$src_home/koi-control-src/deployment/compose.yaml"; then
  run rm -rf "$src_home/koi-control-src"
else
  keep "cópia de transferência (~/koi-control-src ausente ou não reconhecida)"
fi
if [[ -n $src_home && -f $src_home/koi-control-image/koi-control-api.image-id ]]; then
  run rm -rf "$src_home/koi-control-image"
else
  keep "imagem transferida (~/koi-control-image ausente ou não reconhecida)"
fi
keep "~/koi-control-audit (impressões digitais: servem para conferir o rollback)"

section "Usuário e grupo"
if [[ ${ST[CREATED_USER]:-0} == 1 ]] && getent passwd koi-agent >/dev/null \
  && [[ $(getent passwd koi-agent | cut -d: -f5) == "$AGENT_GECOS" ]]; then
  run userdel koi-agent
else
  keep "usuário koi-agent (não criado por esta instalação ou não confere)"
fi
if [[ ${ST[CREATED_GROUP]:-0} == 1 ]] && [[ $(getent group koi | cut -d: -f3) == "${ST[KOI_GID]:-x}" ]]; then
  members=$(getent group koi | cut -d: -f4)
  primary=$(awk -F: -v g="${ST[KOI_GID]}" '$4==g && $1!="koi-agent"{print $1}' /etc/passwd)
  if [[ -z $members && -z $primary ]]; then
    run groupdel koi
  else
    keep "grupo koi (tem membros fora do koi-control: ${members}${primary:+ $primary})"
  fi
else
  keep "grupo koi (não criado por esta instalação ou gid não confere)"
fi

section "Conferência"
if command -v docker >/dev/null; then
  echo "  containers que continuam no host:"
  docker ps -a --format '    {{.Names}}  [{{.Status}}]  projeto={{.Label "com.docker.compose.project"}}'
fi
