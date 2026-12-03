#!/usr/bin/env bash
# Pré-checagem da atualização "leitor do journal" sobre uma instalação existente.
# SOMENTE LEITURA. Sai com código 1 se houver conflito.
#   sudo bash precheck-journal-module.sh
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
[[ $(docker inspect koi-control-api --format '{{.State.Health.Status}}' 2>/dev/null) == healthy ]] \
  && ok "API healthy" || fail "API não está healthy"
[[ -x /opt/koi-control/agent/.venv/bin/koi-agent ]] && ok "venv do agent presente" || fail "venv do agent ausente"

section "Journal"
getent group systemd-journal >/dev/null && ok "grupo systemd-journal existe (gid $(getent group systemd-journal | cut -d: -f3))" \
  || fail "grupo systemd-journal não existe"
echo "  [info] membros atuais de systemd-journal: [$(getent group systemd-journal | cut -d: -f4)] e de adm: [$(getent group adm | cut -d: -f4)] (não serão alterados)"
[[ -x /usr/bin/journalctl ]] && ok "/usr/bin/journalctl presente" || fail "/usr/bin/journalctl ausente"
[[ -d /var/log/journal ]] && ok "journal persistente em /var/log/journal" || warn "journal só em memória (/run/log/journal)"

section "Identidades novas"
getent group koi-jreader >/dev/null && fail "grupo 'koi-jreader' já existe" || ok "grupo 'koi-jreader' livre"
getent passwd koi-journalro >/dev/null && fail "usuário 'koi-journalro' já existe" || ok "usuário 'koi-journalro' livre"

section "Caminhos"
for p in /run/koi-journal /etc/systemd/system/koi-journal-reader.service /opt/koi-control/src.pre-journal; do
  [[ -e $p ]] && fail "$p já existe" || ok "$p livre"
done

section "Arquivos transferidos (home de ${SUDO_USER:-?})"
home=$(getent passwd "${SUDO_USER:-}" | cut -d: -f6)
[[ -n $home && -f $home/koi-control-src/host-agent/koi_journal_reader/journal.py ]] && ok "código novo em ~/koi-control-src" \
  || fail "~/koi-control-src não tem o código do leitor do journal"
[[ -n $home && -f $home/koi-control-image/koi-control-api.image-id ]] && ok "imagem nova em ~/koi-control-image" \
  || fail "~/koi-control-image incompleto"

echo
if (( FAILS > 0 )); then echo "RESULTADO: $FAILS conflito(s). NÃO prossiga."; exit 1; fi
echo "RESULTADO: sem conflitos."
