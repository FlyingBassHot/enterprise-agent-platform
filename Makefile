.PHONY: install dev test lint migrate seed demo build build-user up down

install:
	cd backend && uv sync
	cd frontend && npm ci --legacy-peer-deps
	# The user app reuses one dependency tree through this symlink.
	cd frontend-user && ln -sfn ../frontend/node_modules node_modules

dev:
	cd backend && APP_WORKSPACE_ROOTS="$$HOME" uv run uvicorn app.main:app --reload --port 8000

# Backend suite only; frontend type checks run in build / build-user.
test:
	cd backend && uv run pytest -q

lint:
	cd backend && uv run ruff check app tests

migrate:
	cd backend && uv run alembic upgrade head

seed:
	cd backend && uv run python scripts/seed.py

demo: seed

# Admin console (port 8080 by default).
build:
	cd frontend && npm run build

# Ordinary-user console (port 8081 by default); needs `make install` first.
build-user:
	cd frontend-user && npm run build

up:
	docker compose up --build

down:
	docker compose down
