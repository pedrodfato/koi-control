#!/usr/bin/env bash
# Pré-checagem da atualização "leitor do Hermes" sobre uma instalação existente.
# SOMENTE LEITURA. Sai com código 1 se houver conflito.
#   sudo bash precheck-hermes-module.sh
set -uo pipefail
FAILS=0
ok()   { printf '  [ ok ] %s\n' "$*"; }
warn() { printf '  [aviso] %s\n' "$*"; }
fail() { printf '  [FALHA] %s\n' "$*"; FAILS=$((FAILS + 1)); }
section() { printf '\n== %s ==\n' "$*"; }

[[ $EUID -eq 0 ]] && ok "rodando como root" || fail "rode com sudo"

section "Instalação atual"
[[ -f /opt/koi-control/.install-state ]] && ok "registro de instalação presente" || fail "/opt/koi-control/.install-state ausente"
systemctl is-active --quiet koi-agent && ok "koi-agent ativo" || fail "koi-agent não está ativo"
systemctl is-active --quiet koi-docker-reader && ok "koi-docker-reader ativo" || fail "koi-docker-reader não está ativo"
systemctl is-active --quiet koi-journal-reader && ok "koi-journal-reader ativo" || fail "koi-journal-reader não está ativo"
[[ $(docker inspect koi-control-api --format '{{.State.Health.Status}}' 2>/dev/null) == healthy ]] \
  && ok "API healthy" || fail "API não está healthy"
[[ -x /opt/koi-control/agent/.venv/bin/koi-agent ]] && ok "venv do agent presente" || fail "venv do agent ausente"

section "Hermes"
# outra VPS: HERMES_LOGS=/caminho/.hermes/logs sudo -E bash precheck-hermes-module.sh (e o drop-in da unit)
HERMES_LOGS=${HERMES_LOGS:-/home/pedro/.hermes/logs}
[[ -d $HERMES_LOGS ]] && ok "pasta de logs do Hermes existe: $HERMES_LOGS ($(stat -c '%U:%G %a' "$HERMES_LOGS"))" \
  || fail "$HERMES_LOGS não existe (o bind da unit falharia)"
for f in gateway.log agent.log; do
  [[ -f $HERMES_LOGS/$f ]] && ok "$f presente ($(stat -c '%a %s bytes' "$HERMES_LOGS/$f"))" || warn "$f ausente"
done
[[ $(docker inspect hermes --format '{{.State.Status}}' 2>/dev/null) == running ]] && ok "container hermes rodando" || warn "container hermes não está rodando"

section "Identidades novas"
getent group koi-hreader >/dev/null && fail "grupo 'koi-hreader' já existe" || ok "grupo 'koi-hreader' livre"
getent passwd koi-hermesro >/dev/null && fail "usuário 'koi-hermesro' já existe" || ok "usuário 'koi-hermesro' livre"

section "Caminhos"
for p in /run/koi-hermes /etc/systemd/system/koi-hermes-reader.service /opt/koi-control/src.pre-hermes; do
  [[ -e $p ]] && fail "$p já existe" || ok "$p livre"
done

section "Arquivos transferidos (home de ${SUDO_USER:-?})"
home=$(getent passwd "${SUDO_USER:-}" | cut -d: -f6)
[[ -n $home && -f $home/koi-control-src/host-agent/koi_hermes_reader/logs.py ]] && ok "código novo em ~/koi-control-src" \
  || fail "~/koi-control-src não tem o código do leitor do Hermes"
[[ -n $home && -f $home/koi-control-image/koi-control-api.image-id ]] && ok "imagem nova em ~/koi-control-image" \
  || fail "~/koi-control-image incompleto"

echo
if (( FAILS > 0 )); then echo "RESULTADO: $FAILS conflito(s). NÃO prossiga."; exit 1; fi
echo "RESULTADO: sem conflitos."
