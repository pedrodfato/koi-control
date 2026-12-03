#!/usr/bin/env bash
# Impressão digital de tudo que o deploy NÃO pode alterar: Hermes, UFW, SSH,
# daemon Docker e os demais containers. SOMENTE LEITURA. Não imprime segredos:
# variáveis de ambiente e arquivos de configuração aparecem só como sha256.
#
#   sudo bash fingerprint.sh > ~/koi-control-audit/00-antes.txt
#   sudo bash fingerprint.sh > ~/koi-control-audit/C5-depois.txt
#   diff ~/koi-control-audit/00-antes.txt ~/koi-control-audit/C5-depois.txt   # tem que sair vazio
#
# Containers do Hermes: nome ou imagem contendo o filtro (padrão "hermes").
# O deploy grava o filtro em ~/koi-control-audit/hermes-match e passa sempre
# --match "$(cat ~/koi-control-audit/hermes-match)", para todas as leituras
# usarem a mesma identificação. O filtro aparece no cabeçalho: leituras com
# filtros diferentes nunca produzem diff vazio.
set -uo pipefail

MATCH=hermes
if [[ ${1:-} == --match ]]; then
  MATCH=${2:-}
fi
if [[ ! $MATCH =~ ^[A-Za-z0-9_.-]{1,64}$ ]]; then
  echo "ERRO: filtro inválido '$MATCH' (use letras, números, _ . -)" >&2
  exit 2
fi

h() { sha256sum | cut -c1-16; }
file_hash() { if [[ -e $1 ]]; then printf '%s %s\n' "$(h <"$1")" "$1"; else echo "ausente $1"; fi; }

[[ $EUID -eq 0 ]] || echo "AVISO: rode com sudo; sem root a leitura fica incompleta" >&2

echo "## Hermes (filtro: $MATCH)"
# "none": host sem Hermes (instalação do template numa VPS nova). A seção fica registrada e vazia.
hermes=()
if [[ $MATCH != none ]]; then
  mapfile -t hermes < <(docker ps -a --format '{{.ID}} {{.Names}} {{.Image}}' | grep -i -- "$MATCH" | awk '{print $1}')
fi
if [[ $MATCH == none ]]; then
  echo "não monitorado neste host"
elif ((${#hermes[@]} == 0)); then
  echo "NENHUM container encontrado com '$MATCH'"
  echo "ERRO: não achei o Hermes com o filtro '$MATCH'; ajuste ~/koi-control-audit/hermes-match" >&2
  HERMES_MISSING=1
fi
# O JSON do inspect é lido em Python: campos opcionais (ex.: State.Health em
# container sem healthcheck) ficam "-" em vez de quebrar um template do Docker.
for id in "${hermes[@]}"; do
  if ! docker inspect "$id" | python3 -c '
import hashlib, json, os, re, sys

c = json.load(sys.stdin)[0]
st = c.get("State") or {}
cfg = c.get("Config") or {}
labels = cfg.get("Labels") or {}
mounts = c.get("Mounts") or []

def h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]

def fh(path):
    try:
        with open(path, "rb") as f:
            return "%s %s" % (hashlib.sha256(f.read()).hexdigest()[:16], path)
    except FileNotFoundError:
        return "ausente " + path

nets = {k: (v or {}).get("NetworkID") for k, v in ((c.get("NetworkSettings") or {}).get("Networks") or {}).items()}
print("container %s id=%s imagem=%s status=%s inicio=%s restarts=%s health=%s" % (
    c.get("Name"), c.get("Id"), c.get("Image"), st.get("Status"), st.get("StartedAt"),
    c.get("RestartCount"), (st.get("Health") or {}).get("Status", "-")))
print("  config=%s hostconfig=%s mounts=%s redes=%s" % (h(cfg), h(c.get("HostConfig")), h(mounts), h(nets)))
if labels.get("com.docker.compose.project"):
    print("  projeto compose: " + labels["com.docker.compose.project"])
for f in filter(None, labels.get("com.docker.compose.project.config_files", "").split(",")):
    print("  " + fh(f))
if labels.get("com.docker.compose.project.working_dir"):
    print("  " + fh(os.path.join(labels["com.docker.compose.project.working_dir"], ".env")))
# configuração dentro das montagens: só arquivos de config de primeiro nível.
# Estado (bancos, caches, locks, logs) muda sozinho e daria falso alarme.
conf = re.compile(r"^(config\.(ya?ml|json|toml)|\.env)$")
for m in sorted(mounts, key=lambda m: m.get("Destination", "")):
    if m.get("Type") == "volume":
        print("  volume %s driver=%s" % (m.get("Name"), m.get("Driver")))
    elif m.get("Type") == "bind" and os.path.isdir(m.get("Source", "")):
        for name in sorted(os.listdir(m["Source"])):
            if conf.match(name):
                print("  " + fh(os.path.join(m["Source"], name)))
'; then
    echo "ERRO: falha ao ler o container $id" >&2
    HERMES_MISSING=1
  fi
done

echo "## Outros containers (não podem reiniciar nem mudar de imagem)"
docker ps -a --format '{{.Names}}' | sort | while read -r n; do
  docker inspect "$n" --format '{{index .Config.Labels "com.docker.compose.project"}}' | grep -qx koi-control && continue
  docker inspect "$n" --format '  {{.Name}} imagem={{.Image}} status={{.State.Status}} inicio={{.State.StartedAt}} restarts={{.RestartCount}}'
done

echo "## Redes Docker de outros projetos"
docker network ls --format '{{.Name}}' | sort | while read -r n; do
  [[ $(docker network inspect "$n" --format '{{index .Labels "com.docker.compose.project"}}') == koi-control ]] && continue
  docker network inspect "$n" --format '  {{.Name}} id={{.Id}} driver={{.Driver}} subnets={{range .IPAM.Config}}{{.Subnet}} {{end}}'
done

echo "## Grupo docker (o koi-control não pode alterar)"
echo "membros: $(getent group docker | cut -d: -f4)"

echo "## Grupos de leitura do journal (o koi-control não pode alterar)"
echo "systemd-journal membros: $(getent group systemd-journal | cut -d: -f4)"
echo "adm membros: $(getent group adm | cut -d: -f4)"

echo "## Daemon Docker"
file_hash /etc/docker/daemon.json
for f in /etc/systemd/system/docker.service.d/*; do [[ -e $f ]] && file_hash "$f"; done
systemctl show docker.service -p MainPID -p ActiveEnterTimestamp -p ExecStart 2>/dev/null | h | sed 's/^/unit docker (pid, início, ExecStart) /'

echo "## SSH"
file_hash /etc/ssh/sshd_config
for f in /etc/ssh/sshd_config.d/*; do [[ -e $f ]] && file_hash "$f"; done
for u in ssh.service sshd.service ssh.socket; do
  systemctl cat "$u" >/dev/null 2>&1 || continue
  echo "unit $u $(systemctl show "$u" -p MainPID -p ActiveEnterTimestamp | h)"
done

echo "## UFW"
if command -v ufw >/dev/null; then
  echo "status $(ufw status verbose 2>/dev/null | h)"
  for f in /etc/default/ufw /etc/ufw/ufw.conf /etc/ufw/user.rules /etc/ufw/user6.rules /etc/ufw/before.rules /etc/ufw/after.rules; do file_hash "$f"; done
else
  echo "ufw não encontrado"
fi

# sem Hermes a leitura não serve de linha de base: falha (o arquivo gerado fica
# marcado com "NENHUM container" e o código de saída é 1)
exit "${HERMES_MISSING:-0}"
