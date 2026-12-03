#!/usr/bin/env bash
# Pré-checagem do deploy do koi-control. SOMENTE LEITURA: não cria, altera nem
# remove nada. Sai com código 1 se encontrar qualquer conflito.
#   sudo bash precheck.sh
set -uo pipefail

PROJECT=koi-control
FAILS=0

ok()   { printf '  [ ok ] %s\n' "$*"; }
warn() { printf '  [aviso] %s\n' "$*"; }
fail() { printf '  [FALHA] %s\n' "$*"; FAILS=$((FAILS + 1)); }
info() { printf '  [info] %s\n' "$*"; }
section() { printf '\n== %s ==\n' "$*"; }

section "Execução"
[[ $EUID -eq 0 ]] && ok "rodando como root" || fail "rode com sudo: sem root o Docker e o UFW não são lidos por completo"
arch=$(uname -m)
[[ $arch == x86_64 ]] && ok "arquitetura x86_64 (igual à imagem amd64 gerada no notebook)" || fail "arquitetura $arch: a imagem foi gerada para amd64"

section "Identidades"
getent group koi >/dev/null && fail "grupo 'koi' já existe: $(getent group koi)" || ok "grupo 'koi' livre"
getent passwd koi-agent >/dev/null && fail "usuário 'koi-agent' já existe" || ok "usuário 'koi-agent' livre"
getent group koi-reader >/dev/null && fail "grupo 'koi-reader' já existe" || ok "grupo 'koi-reader' livre"
getent passwd koi-dockerro >/dev/null && fail "usuário 'koi-dockerro' já existe" || ok "usuário 'koi-dockerro' livre"
getent group koi-jreader >/dev/null && fail "grupo 'koi-jreader' já existe" || ok "grupo 'koi-jreader' livre"
getent passwd koi-journalro >/dev/null && fail "usuário 'koi-journalro' já existe" || ok "usuário 'koi-journalro' livre"
getent group koi-hreader >/dev/null && fail "grupo 'koi-hreader' já existe" || ok "grupo 'koi-hreader' livre"
getent passwd koi-hermesro >/dev/null && fail "usuário 'koi-hermesro' já existe" || ok "usuário 'koi-hermesro' livre"
if getent passwd 10001 >/dev/null; then
  warn "uid 10001 existe no host ($(getent passwd 10001 | cut -d: -f1)). O socket ainda exige o grupo koi, mas revise."
else
  ok "uid 10001 livre no host"
fi

section "Caminhos"
for p in /opt/koi-control /run/koi /run/koi-docker /run/koi-journal /run/koi-hermes /etc/systemd/system/koi-agent.service \
         /etc/systemd/system/koi-docker-reader.service /etc/systemd/system/koi-journal-reader.service \
         /etc/systemd/system/koi-hermes-reader.service; do
  [[ -e $p ]] && fail "$p já existe" || ok "$p livre"
done

section "Rede"
if ss -Hltn 'sport = :8443' | grep -q .; then fail "porta 8443 em uso: $(ss -Hltnp 'sport = :8443')"; else ok "porta 8443 livre"; fi
info "portas TCP em escuta fora do loopback:"
ss -Hltnp | awk '$4 !~ /^(127\.|\[::1\])/ {print "         " $4 "  " $6}'

section "Docker"
if ! command -v docker >/dev/null; then
  fail "docker não encontrado"
else
  ver=$(docker version --format '{{.Server.Version}}' 2>/dev/null || echo 0)
  major=${ver%%.*}
  if [[ $major =~ ^[0-9]+$ ]] && (( major >= 28 )); then ok "Docker $ver (>= 28)"; else fail "Docker $ver: precisa >= 28 (porta em 127.0.0.1 alcançável pelo L2 em versões antigas)"; fi
  docker compose version >/dev/null 2>&1 && ok "plugin compose: $(docker compose version --short)" || fail "plugin 'docker compose' ausente"

  label="label=com.docker.compose.project=$PROJECT"
  n=$( { docker ps -aq --filter "$label"; docker volume ls -q --filter "$label"; docker network ls -q --filter "$label"; } | wc -l)
  (( n == 0 )) && ok "nenhum recurso com o rótulo do projeto $PROJECT" || fail "$n recurso(s) já rotulados como projeto $PROJECT"
  docker ps -aq --filter name='^/koi-control-api$' | grep -q . && fail "container koi-control-api já existe" || ok "nome koi-control-api livre"
  docker image inspect koi-control-api:latest >/dev/null 2>&1 && fail "imagem koi-control-api:latest já existe" || ok "imagem koi-control-api livre"

  info "containers existentes e portas publicadas (preservados pelo deploy):"
  docker ps -a --format '         {{.Names}}  [{{.Status}}]  {{.Ports}}  projeto={{.Label "com.docker.compose.project"}}'
  if docker ps --format '{{.Ports}}' | grep -Eq '(0\.0\.0\.0|\[::\]):'; then
    warn "há portas publicadas em 0.0.0.0/[::]. O Docker ignora o UFW: essas portas estão expostas. Só um aviso; nada será alterado."
  fi
fi

section "Python do sistema (venv do agent)"
if command -v python3 >/dev/null; then
  pv=$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])')
  python3 -c 'import sys;sys.exit(sys.version_info<(3,12))' && ok "python3 $pv" || fail "python3 $pv: precisa >= 3.12"
  dpkg -s python3-venv >/dev/null 2>&1 && ok "python3-venv instalado" || warn "falta python3-venv (a etapa 4.4 instala com apt)"
else
  fail "python3 não encontrado"
fi

section "Arquivos transferidos (home de ${SUDO_USER:-?})"
home=$(getent passwd "${SUDO_USER:-}" | cut -d: -f6)
for d in koi-control-src koi-control-image; do
  [[ -n $home && -d $home/$d ]] && ok "~/$d presente" || fail "~/$d ausente (faça a transferência antes)"
done

section "Disco"
for d in /opt /var/lib/docker; do
  [[ -d $d ]] || continue
  free=$(df -Pm "$d" | awk 'NR==2{print $4}')
  (( free >= 2048 )) && ok "$d: ${free} MB livres" || fail "$d: só ${free} MB livres (mínimo 2048)"
done

section "Firewall (informativo)"
command -v ufw >/dev/null && ufw status verbose | sed 's/^/         /' || info "ufw não encontrado"

echo
if (( FAILS > 0 )); then echo "RESULTADO: $FAILS conflito(s). NÃO prossiga."; exit 1; fi
echo "RESULTADO: sem conflitos."
