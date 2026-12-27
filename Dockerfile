# syntax=docker/dockerfile:1
# ArrJanitor image: frontend build -> backend venv -> slim runtime. See docs/SPEC.md section 11.
# Base images are pinned by digest; bump tag and digest together
# (`docker buildx imagetools inspect <image:tag>` prints the index digest).

ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
ARG NODE_IMAGE=node:26-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f

FROM ${UV_IMAGE} AS uv

# ---- 1. frontend: npm ci from package-lock.json, vite build -> /src/frontend/dist --------------------------
# Built on the build host's platform: the output is static files, identical for every target arch.
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS frontend
WORKDIR /src/frontend
ENV npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend/ ./
# gen:api is not run here: src/api/schema.d.ts is committed and CI checks openapi.json is current.
RUN npm run build

# ---- 2. backend: uv sync --frozen --no-dev from uv.lock into /app/.venv ------------------------------------
FROM ${PYTHON_IMAGE} AS backend
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src/backend
# Dependencies first (cached layer), then the project itself, installed non-editable.
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable
# Built UI goes inside the installed package (arrjanitor/web/static), where config.py looks by default.
COPY --from=frontend /src/frontend/dist /app/static
RUN set -eu; \
    pkg="$(/app/.venv/bin/python -c 'import arrjanitor, os; print(os.path.dirname(arrjanitor.__file__))')"; \
    rm -rf "$pkg/web/static"; mv /app/static "$pkg/web/static"; \
    test -f "$pkg/web/static/index.html"

# ---- 3. runtime -------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ARG VERSION=dev
LABEL org.opencontainers.image.title="ArrJanitor" \
      org.opencontainers.image.description="Removes superseded Sonarr/Radarr torrents once private-tracker rules allow it." \
      org.opencontainers.image.source="https://github.com/nickbrecht/arrjanitor" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

COPY --from=backend /app/.venv /app/.venv
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY docker/healthcheck.py /usr/local/bin/healthcheck.py
COPY LICENSE /app/LICENSE

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ARRJANITOR_CONFIG_DIR=/config \
    ARRJANITOR_HOST=0.0.0.0 \
    ARRJANITOR_PORT=8484 \
    PUID=99 \
    PGID=100 \
    UMASK=022 \
    TZ=Etc/UTC

RUN chmod 0755 /usr/local/bin/entrypoint.sh /usr/local/bin/healthcheck.py \
    && mkdir -p /config \
    && /app/.venv/bin/python -c "import arrjanitor.app"

VOLUME ["/config"]
EXPOSE 8484
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python3", "/usr/local/bin/healthcheck.py"]
# Starts as root only to fix /config ownership, then drops to PUID:PGID (setpriv) before the app starts.
# Also works with `docker run --user UID:GID` (no privilege change needed).
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["arrjanitor"]
