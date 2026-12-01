# Imagem da API + front estático. Roda como usuário sem privilégio.
# Build a partir da raiz do repositório:
#   docker build -f deployment/Dockerfile -t koi-control-api .
#
# Reprodutível: imagens base fixadas por digest, npm via package-lock (integrity
# sha512) e Python via api.lock (--require-hashes). Para atualizar uma base,
# troque tag e digest juntos.

FROM node:24-alpine@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund --ignore-scripts
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS api
LABEL io.koi-control.project="koi-control" \
      io.koi-control.component="api"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# 1) terceiros: só wheels, só o que está no lock, cada arquivo conferido por hash
COPY deployment/requirements/api.lock /tmp/api.lock
RUN pip install --require-hashes --only-binary=:all: -r /tmp/api.lock && rm /tmp/api.lock

# 2) pacotes locais: sem índice e sem resolver dependências (nada vem do PyPI aqui)
COPY shared/ /src/shared/
COPY backend/ /src/backend/
RUN pip install --no-deps --no-index --no-build-isolation /src/shared /src/backend \
    && pip check \
    && rm -rf /src

COPY --from=web /web/dist /app/frontend
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin koi \
    && mkdir -p /data && chown 10001 /data && chmod 0700 /data

ENV KOI_ENV=prod \
    KOI_DATABASE_URL=sqlite+aiosqlite:////data/koi.db \
    KOI_AGENT_SOCKET=/run/koi/agent.sock \
    KOI_SECRET_KEY_FILE=/run/secrets/koi_secret_key \
    KOI_FRONTEND_DIST=/app/frontend

WORKDIR /app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ws-max-size", "65536", "--no-server-header", "--no-proxy-headers"]
