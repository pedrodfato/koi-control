#!/usr/bin/env bash
# Gera os locks com hashes (inclui dependências transitivas).
# Requer `uv` (só para gerar; a instalação usa pip --require-hashes).
set -euo pipefail
cd "$(dirname "$0")"

# API: exatamente o Python e a plataforma da imagem (python:3.13-slim, glibc x86_64)
uv pip compile api.in --generate-hashes --no-header --python-version 3.13 \
  --python-platform x86_64-manylinux_2_28 -o api.lock

# agent: venv do Python do sistema do Ubuntu. Resolução universal (>=3.12)
# para não depender da versão exata; a pré-checagem confere a versão real.
uv pip compile agent.in --generate-hashes --no-header --universal --python-version 3.12 -o agent.lock
