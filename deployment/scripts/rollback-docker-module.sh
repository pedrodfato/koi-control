#!/usr/bin/env bash
# Desfaz SÓ o módulo Docker, voltando à instalação anterior (agent + API sem Docker).
# Por padrão só SIMULA.
#   sudo bash rollback-docker-module.sh            # mostra o que seria feito
#   sudo bash rollback-docker-module.sh --apply    # executa
#
# Ordem: API volta para a imagem anterior -> reader sai -> agent volta para o
# código anterior (/opt/koi-control/src.pre-docker) -> usuário/grupo do reader saem.
# Cada passo só age se a identificação confere (rótulos, marcadores, registro).
set -euo pipefail

APPLY=0
[[ ${1:-} == "--apply" ]] && APPLY=1
run()  { if ((APPLY)); then echo "  + $*"; "$@"; else echo "  [simulação] $*"; fi; }
keep() { echo "  - mantido: $*"; }
section() { printf '\n== %s\n' "$*"; }

[[ $EUID -eq 0 ]] || { echo "rode com sudo"; exit 2; }
home=$(getent passwd "${SUDO_USER:?rode via sudo a partir do seu usuário}" | cut -d: -f6)
STATE=/opt/koi-control/.install-state
SRC=/opt/koi-control/src
PRE=/opt/koi-control/src.pre-docker
VENV=/opt/koi-control/agent/.venv
READER_UNIT=/etc/systemd/system/koi-docker-reader.service

declare -A ST=()
if [[ -f $STATE ]]; then
  while IFS='=' read -r k v; do
    [[ $k =~ ^[A-Z_]+$ && $v =~ ^[A-Za-z0-9_.:-]*$ ]] && ST[$k]=$v
  done <"$STATE"
fi
((APPLY)) && echo "MODO: execução" || echo "MODO: simulação (use --apply)"

section "API: imagem anterior"
prev_file=$home/koi-control-audit/previous-image-id
if [[ -f $prev_file ]]; then
  prev=$(cat "$prev_file")
  if [[ $(docker image inspect "$prev" --format '{{index .Config.Labels "io.koi-control.project"}}' 2>/dev/null) == koi-control ]]; then
    run docker tag "$prev" koi-control-api:latest
    run bash -c "cd $SRC/deployment && docker compose -p koi-control up -d --no-build"
  else
    keep "API (imagem $prev ausente ou sem rótulo do koi-control)"
  fi
else
  keep "API (sem previous-image-id)"
fi

section "koi-docker-reader"
if [[ -f $READER_UNIT ]] && grep -qF "Description=koi-control docker reader" "$READER_UNIT"; then
  run systemctl disable --now koi-docker-reader.service
  run rm -f "$READER_UNIT"
  run systemctl daemon-reload
  run systemctl reset-failed koi-docker-reader.service || true
else
  keep "unit do reader (ausente ou sem a assinatura)"
fi
if [[ -d /run/koi-docker ]] && [[ $(stat -c %U /run/koi-docker) == koi-dockerro ]]; then
  run rm -rf /run/koi-docker
fi

section "koi-agent: código e unit anteriores"
if [[ -d $PRE && -f $PRE/deployment/systemd/koi-agent.service ]]; then
  run cp -p "$SRC/deployment/.env" "$PRE/deployment/.env"
  run mv "$SRC" /opt/koi-control/src.docker-module
  run mv "$PRE" "$SRC"
  run "$VENV/bin/pip" install -q --force-reinstall --no-deps --no-index --no-build-isolation "$SRC/shared" "$SRC/host-agent"
  run install -m 0644 -o root -g root "$SRC/deployment/systemd/koi-agent.service" /etc/systemd/system/koi-agent.service
  run systemctl daemon-reload
  run systemctl restart koi-agent.service
  run rm -rf /opt/koi-control/src.docker-module
else
  keep "agent (sem $PRE: nada a restaurar)"
fi

section "Usuário e grupo do reader"
if [[ ${ST[CREATED_READER_USER]:-0} == 1 ]] && getent passwd koi-dockerro >/dev/null \
  && [[ $(getent passwd koi-dockerro | cut -d: -f5) == "koi-control docker reader" ]]; then
  run userdel koi-dockerro
else
  keep "usuário koi-dockerro"
fi
if [[ ${ST[CREATED_READER_GROUP]:-0} == 1 ]] && [[ $(getent group koi-reader | cut -d: -f3) == "${ST[READER_GID]:-x}" ]] \
  && [[ -z $(getent group koi-reader | cut -d: -f4) ]]; then
  run groupdel koi-reader
else
  keep "grupo koi-reader"
fi
if [[ -f $STATE ]]; then
  run sed -i '/^\(CREATED_READER_USER\|CREATED_READER_GROUP\|READER_GID\)=/d' "$STATE"
fi

section "Conferência"
echo "  agent: $(systemctl is-active koi-agent 2>/dev/null || true) · reader: $(systemctl is-active koi-docker-reader 2>/dev/null || true)"
docker ps --format '  {{.Names}}  [{{.Status}}]'
