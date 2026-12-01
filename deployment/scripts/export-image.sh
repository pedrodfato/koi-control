#!/usr/bin/env bash
# Roda NO NOTEBOOK. Build definitivo da imagem da API, testes dentro dela e
# exportação para release/ (fora do git), pronta para `docker load` na VPS.
#   bash deployment/scripts/export-image.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

IMAGE=koi-control-api:latest
OUT=release
NAME=koi-control-api

if [[ -e $OUT ]] && [[ -n $(ls -A "$OUT") ]]; then
  echo "release/ não está vazio. Apague antes para não misturar versões: rm -rf release"
  exit 1
fi
mkdir -p "$OUT"

echo "== 1/5 build limpo (sem cache; bases fixadas por digest, deps por hash)"
docker build --no-cache --pull=false -f deployment/Dockerfile -t "$IMAGE" .

echo "== 2/5 testes da API dentro da imagem (container descartável, a imagem não muda)"
docker run --rm -u 0 -v "$PWD":/repo:ro --entrypoint sh "$IMAGE" -c '
  set -e
  mkdir -p /tmp/r && cd /repo
  tar --exclude=.venv --exclude=node_modules --exclude=frontend/dist --exclude=release -cf - . | tar -xf - -C /tmp/r
  pip install -q pytest httpx >/dev/null 2>&1
  cd /tmp/r/backend && python -m pytest -q -p no:warnings -p no:cacheprovider'

echo "== 3/5 conferências da imagem"
arch=$(docker image inspect --format '{{.Architecture}}' "$IMAGE")
user=$(docker image inspect --format '{{.Config.User}}' "$IMAGE")
label=$(docker image inspect --format '{{index .Config.Labels "io.koi-control.project"}}' "$IMAGE")
[[ $arch == amd64 ]] || { echo "arquitetura inesperada: $arch"; exit 1; }
[[ $user == 10001 ]] || { echo "usuário inesperado: $user"; exit 1; }
[[ $label == koi-control ]] || { echo "rótulo do projeto ausente"; exit 1; }
if docker run --rm --entrypoint sh "$IMAGE" -c 'command -v docker' >/dev/null; then
  echo "a imagem contém o CLI do docker"; exit 1
fi
echo "   arch=$arch user=$user label=$label, sem CLI do docker"
# cada .py instalado na imagem tem de ser idêntico ao código-fonte deste diretório
src_sums=$( { (cd shared && find koi_shared -name '*.py' -exec sha256sum {} +); (cd backend && find app -name '*.py' -exec sha256sum {} +); } | sort -k2)
img_sums=$(docker run --rm --entrypoint sh "$IMAGE" -c '
  site=$(python -c "import site;print(site.getsitepackages()[0])"); cd "$site"
  find koi_shared app -name "*.py" -exec sha256sum {} +' | sort -k2)
if [[ "$src_sums" != "$img_sums" ]]; then
  echo "código na imagem difere do código-fonte:"; diff <(echo "$src_sums") <(echo "$img_sums") | head; exit 1
fi
echo "   $(echo "$src_sums" | wc -l) arquivos .py idênticos ao código-fonte"

echo "== 4/5 exportação"
docker save "$IMAGE" | gzip -6 >"$OUT/$NAME.tar.gz"
docker image inspect --format '{{.Id}}' "$IMAGE" >"$OUT/$NAME.image-id"
(cd "$OUT" && sha256sum "$NAME.tar.gz" >"$NAME.tar.gz.sha256")

echo "== 5/5 manifesto"
{
  echo "imagem:      $IMAGE"
  echo "image-id:    $(cat "$OUT/$NAME.image-id")"
  echo "arquivo:     $NAME.tar.gz ($(du -h "$OUT/$NAME.tar.gz" | cut -f1))"
  echo "sha256:      $(cut -d' ' -f1 "$OUT/$NAME.tar.gz.sha256")"
  echo "arquitetura: $arch"
  echo "gerado em:   $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} | tee "$OUT/MANIFEST.txt"
