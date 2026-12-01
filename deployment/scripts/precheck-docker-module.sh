#!/usr/bin/env bash
# Pré-checagem da atualização "módulo Docker" sobre uma instalação existente.
# SOMENTE LEITURA. Sai com código 1 se houver conflito.
#   sudo bash precheck-docker-module.sh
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
[[ $(docker inspect koi-control-api --format '{{.State.Health.Status}}' 2>/dev/null) == healthy ]] \
  && ok "API healthy" || fail "API não está healthy"
[[ -x /opt/koi-control/agent/.venv/bin/koi-agent ]] && ok "venv do agent presente" || fail "venv do agent ausente"

section "Identidades novas"
getent group docker >/dev/null && ok "grupo docker existe (gid $(getent group docker | cut -d: -f3))" || fail "grupo docker não existe"
echo "  [info] membros atuais do grupo docker: [$(getent group docker | cut -d: -f4)] (não serão alterados)"
getent group koi-reader >/dev/null && fail "grupo 'koi-reader' já existe" || ok "grupo 'koi-reader' livre"
getent passwd koi-dockerro >/dev/null && fail "usuário 'koi-dockerro' já existe" || ok "usuário 'koi-dockerro' livre"

section "Caminhos"
for p in /run/koi-docker /etc/systemd/system/koi-docker-reader.service; do
  [[ -e $p ]] && fail "$p já existe" || ok "$p livre"
done
[[ -S /run/docker.sock ]] && ok "/run/docker.sock presente ($(stat -c '%U:%G %a' /run/docker.sock))" || fail "/run/docker.sock ausente"

section "Arquivos transferidos (home de ${SUDO_USER:-?})"
home=$(getent passwd "${SUDO_USER:-}" | cut -d: -f6)
[[ -n $home && -f $home/koi-control-src/host-agent/koi_docker_reader/client.py ]] && ok "código novo em ~/koi-control-src" \
  || fail "~/koi-control-src não tem o código do reader"
[[ -n $home && -f $home/koi-control-image/koi-control-api.image-id ]] && ok "imagem nova em ~/koi-control-image" \
  || fail "~/koi-control-image incompleto"

echo
if (( FAILS > 0 )); then echo "RESULTADO: $FAILS conflito(s). NÃO prossiga."; exit 1; fi
echo "RESULTADO: sem conflitos."
