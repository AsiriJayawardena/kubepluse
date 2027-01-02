# kubepulse-core image (ADR-0006). Build context: the repository root (it needs kb/).
#
#   docker build -f core/Dockerfile -t kubepulse-core:0.0.0-dev .
#
# Runs as UID 65532 with a read-only root filesystem: the writable paths are the data directory
# (/var/lib/kubepulse-core, the PVC) and /tmp (emptyDir), both mounted by the chart.

# python:3.12-slim-bookworm (multi-arch index digest, pulled 2027-01-02; the one before lacked 18 Debian security updates).
ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

# uv is copied from the official image, pinned by multi-arch index digest (ghcr.io/astral-sh/uv:0.11.3,
# pulled 2026-12-15), not installed with an unhashed pip.
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.3@sha256:90bbb3c16635e9627f49eec6539f956d70746c409209041800a0280b93152823

# Node 22 LTS (node:22-bookworm-slim, multi-arch index digest, pulled 2026-12-15) builds the dashboard.
# pnpm comes through corepack at the version pinned by ui/package.json "packageManager".
# Every ARG used in a FROM line is declared here, before the first FROM (global scope).
ARG NODE_IMAGE=node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070

FROM ${UV_IMAGE} AS uv

FROM ${NODE_IMAGE} AS ui
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
    CI=true
WORKDIR /src/ui
COPY ui/package.json ui/pnpm-lock.yaml ./
RUN corepack enable \
 && corepack prepare "$(node -p "require('./package.json').packageManager")" --activate \
 && pnpm install --frozen-lockfile
COPY ui/ ./
RUN pnpm build

FROM ${PYTHON_IMAGE} AS build
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/kubepulse/venv \
    PIP_DISABLE_PIP_VERSION_CHECK=1
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /src/core
# Dependencies first (cached unless the lock changes), then the project itself, installed
# non-editable so the venv is self-contained. Runtime dependencies only: no dev group.
COPY core/pyproject.toml core/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable
COPY core/kubepulse ./kubepulse
RUN uv sync --frozen --no-dev --no-editable

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="kubepulse-core" \
      org.opencontainers.image.description="KubePulse core service" \
      org.opencontainers.image.licenses="Apache-2.0"
RUN groupadd --gid 65532 kubepulse \
 && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin kubepulse \
 && install -d -o 65532 -g 65532 -m 0750 /var/lib/kubepulse-core
COPY --from=build /opt/kubepulse/venv /opt/kubepulse/venv
# Bundled KB (docs/specs/config.md: intelligence.preChange.kb.source bundled), schema included.
COPY kb /opt/kubepulse/kb
# The dashboard bundle, served at / (kubepulse serve --ui-dir, default /opt/kubepulse/ui).
COPY --from=ui /src/ui/dist /opt/kubepulse/ui
# The git commit `make images` builds from (GET /api/v1/about `commit`); late, so it busts no cache.
ARG COMMIT=""
ENV KUBEPULSE_COMMIT=${COMMIT} \
    PATH=/opt/kubepulse/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TMPDIR=/tmp
USER 65532:65532
EXPOSE 8080 8081
ENTRYPOINT ["kubepulse", "serve"]
CMD ["--config", "/etc/kubepulse/config.yaml", "--data-dir", "/var/lib/kubepulse-core", "--kb", "/opt/kubepulse/kb"]
