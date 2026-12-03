#!/usr/bin/env bash
# Desfaz SÓ o leitor do journal, voltando à instalação anterior. Por padrão só SIMULA.
#   sudo bash rollback-journal-module.sh            # mostra o que seria feito
#   sudo bash rollback-journal-module.sh --apply    # executa
#
# Ordem: API volta para a imagem anterior -> leitor sai -> agent volta para o
# código e a unit anteriores (/opt/koi-control/src.pre-journal) -> usuário/grupo saem.
# Cada passo só age se a identificação confere (rótulos, assinatura, registro).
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
PRE=/opt/koi-control/src.pre-journal
VENV=/opt/koi-control/agent/.venv
JREADER_UNIT=/etc/systemd/system/koi-journal-reader.service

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

section "koi-journal-reader"
if [[ -f $JREADER_UNIT ]] && grep -qF "Description=koi-control journal reader" "$JREADER_UNIT"; then
  run systemctl disable --now koi-journal-reader.service
  run rm -f "$JREADER_UNIT"
  run systemctl daemon-reload
  run systemctl reset-failed koi-journal-reader.service || true
else
  keep "unit do leitor (ausente ou sem a assinatura)"
fi
if [[ -d /run/koi-journal ]] && [[ $(stat -c %U /run/koi-journal) == koi-journalro ]]; then
  run rm -rf /run/koi-journal
fi

section "koi-agent: código e unit anteriores"
if [[ -d $PRE && -f $PRE/deployment/systemd/koi-agent.service ]]; then
  run cp -p "$SRC/deployment/.env" "$PRE/deployment/.env"
  run mv "$SRC" /opt/koi-control/src.journal-module
  run mv "$PRE" "$SRC"
  run "$VENV/bin/pip" install -q --force-reinstall --no-deps --no-index --no-build-isolation "$SRC/shared" "$SRC/host-agent"
  run install -m 0644 -o root -g root "$SRC/deployment/systemd/koi-agent.service" /etc/systemd/system/koi-agent.service
  run systemctl daemon-reload
  run systemctl restart koi-agent.service
  run rm -rf /opt/koi-control/src.journal-module
else
  keep "agent (sem $PRE: nada a restaurar)"
fi

section "Usuário e grupo do leitor"
if [[ ${ST[CREATED_JREADER_USER]:-0} == 1 ]] && getent passwd koi-journalro >/dev/null \
  && [[ $(getent passwd koi-journalro | cut -d: -f5) == "koi-control journal reader" ]]; then
  run userdel koi-journalro
else
  keep "usuário koi-journalro"
fi
if [[ ${ST[CREATED_JREADER_GROUP]:-0} == 1 ]] && [[ $(getent group koi-jreader | cut -d: -f3) == "${ST[JREADER_GID]:-x}" ]] \
  && [[ -z $(getent group koi-jreader | cut -d: -f4) ]]; then
  run groupdel koi-jreader
else
  keep "grupo koi-jreader"
fi
if [[ -f $STATE ]]; then
  run sed -i '/^\(CREATED_JREADER_USER\|CREATED_JREADER_GROUP\|JREADER_GID\)=/d' "$STATE"
fi

section "Conferência"
echo "  agent: $(systemctl is-active koi-agent 2>/dev/null || true) · leitor do journal: $(systemctl is-active koi-journal-reader 2>/dev/null || true)"
echo "  systemd-journal membros: [$(getent group systemd-journal | cut -d: -f4)]"
docker ps --format '  {{.Names}}  [{{.Status}}]'
