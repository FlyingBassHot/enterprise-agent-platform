FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_HTTP_TIMEOUT=300 \
    UV_CONCURRENT_DOWNLOADS=2

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-install-project

# Optional Debian mirror override for slow official sources. Empty (default)
# keeps the image's official deb.debian.org/security.debian.org sources.
# Explicit examples:
#   --build-arg DEBIAN_MIRROR=mirrors.aliyun.com
#   --build-arg DEBIAN_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
# When a scheme is supplied it replaces the scheme too; a bare host keeps the
# existing scheme and only swaps the host.
ARG DEBIAN_MIRROR=""

# Document/image parsing runtime: LibreOffice converts legacy DOC/XLS/PPT,
# tesseract+poppler provide the OCR fallback, and Noto CJK keeps PDF rendering
# and OCR usable for Chinese documents.
RUN if [ -n "$DEBIAN_MIRROR" ]; then \
        _mirror="${DEBIAN_MIRROR%/}"; \
        case "$_mirror" in \
            *://*) _scheme="${_mirror%%://*}"; _host="${_mirror#*://}"; _host="${_host%%/*}";; \
            *)     _scheme=""; _host="${_mirror%%/*}";; \
        esac; \
        for _file in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do \
            [ -f "$_file" ] || continue; \
            if [ -n "$_scheme" ]; then \
                sed -i -E "s#https?://(deb|security)\.debian\.org#${_scheme}://${_host}#g" "$_file"; \
            else \
                sed -i -E "s#https?://(deb|security)\.debian\.org#http://${_host}#g" "$_file"; \
            fi; \
        done; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer \
        libreoffice-calc \
        libreoffice-impress \
        tesseract-ocr \
        tesseract-ocr-chi-sim \
        poppler-utils \
        fonts-noto-cjk \
        libgl1 \
        libmagic1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./
COPY backend/scripts ./scripts
COPY backend/seed ./seed
COPY backend/entrypoint.sh ./
COPY builtin_skills ./builtin_skills

RUN mkdir -p /data/files /data/skills
ENV PATH="/app/.venv/bin:$PATH" \
    APP_DATABASE_URL="sqlite+aiosqlite:////data/platform.db" \
    APP_STORAGE_DIR="/data/files" \
    APP_SKILL_ROOT="/data/skills" \
    APP_SKILL_BUILTIN_DIR="/app/builtin_skills" \
    APP_AUTO_CREATE_TABLES="false"

EXPOSE 8000
CMD ["./entrypoint.sh"]
