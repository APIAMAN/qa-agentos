.PHONY: help up down dev-api dev-web test lint migrate bootstrap

# Compose looks for .env next to the compose file, so pass the root one explicitly when it exists.
# The app itself reads .env from the current directory, so its targets run from the repo root.
COMPOSE = docker compose $(if $(wildcard .env),--env-file .env) -f deploy/docker-compose.yml -f deploy/docker-compose.dev.yml

help:
	@echo "QA AgentOS — Makefile Commands"
	@echo "  make up          - Start local Docker Compose stack"
	@echo "  make down        - Stop Docker Compose stack"
	@echo "  make dev-api     - Run FastAPI dev server"
	@echo "  make dev-web     - Run Next.js dev server"
	@echo "  make test        - Run Python backend tests"
	@echo "  make lint        - Run linters and type checkers"
	@echo "  make migrate     - Run database migrations"
	@echo "  make bootstrap    - Seed default admin user and demo project"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

dev-api:
	python -m uvicorn qa_agentos.main:app --app-dir apps/api/src --reload --reload-dir apps/api/src --port 8000

dev-web:
	pnpm --filter web dev

test:
	python -m pytest apps/api/tests

lint:
	python -m ruff check apps/api
	python -m mypy apps/api/src
	pnpm --filter web lint
	pnpm --filter web typecheck

migrate:
	python -m alembic -c apps/api/alembic.ini upgrade head

bootstrap:
	python -m qa_agentos.core.bootstrap
