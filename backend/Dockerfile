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
