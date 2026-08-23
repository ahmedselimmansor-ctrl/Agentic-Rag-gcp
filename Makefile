.PHONY: help setup dev backend frontend migrate revision test test-pg lint fmt harness baseline \
        up down logs clean user stats

PY := cd backend && python
COMPOSE := docker compose

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

setup: ## Install backend + frontend dependencies
	pip install -r backend/requirements-dev.txt
	cd frontend && npm ci

dev: ## Postgres + migrations + API with reload
	$(COMPOSE) up postgres -d
	$(PY) -m alembic upgrade head
	$(PY) -m uvicorn app.main:app --reload --port 8000

backend: ## API only (assumes Postgres is up and migrated)
	$(PY) -m uvicorn app.main:app --reload --port 8000

frontend: ## Vite dev server
	cd frontend && npm run dev

migrate: ## Apply migrations
	$(PY) -m alembic upgrade head

revision: ## Autogenerate a migration: make revision m="add widgets"
	$(PY) -m alembic revision --autogenerate -m "$(m)"

user: ## Create an account: make user e=you@example.com
	$(PY) -m app.cli create-user $(e) --admin

stats: ## Index health, grouped by embedding model
	$(PY) -m app.cli stats

test: ## Backend + frontend tests (no services needed)
	cd backend && python -m pytest -q
	cd frontend && npm run test

test-pg: ## Integration tests against real Postgres (pgvector, GIN, tenancy SQL)
	$(COMPOSE) up postgres -d
	@until $(COMPOSE) exec -T postgres pg_isready -U rag -d agentic_rag >/dev/null 2>&1; do sleep 1; done
	DATABASE_URL=postgresql+psycopg://rag:rag@localhost:5432/agentic_rag $(PY) -m alembic upgrade head
	cd backend && TEST_DATABASE_URL=postgresql+psycopg://rag:rag@localhost:5432/agentic_rag \
		python -m pytest -q -m postgres

lint: ## Lint everything
	ruff check backend harness
	ruff format --check backend harness
	cd frontend && npm run lint

fmt: ## Autoformat and autofix
	ruff format backend harness
	ruff check --fix backend harness

harness: ## RAG evaluation with regression gate
	python -m harness.runner --compare-baseline

baseline: ## Record the current eval scores as the new baseline
	python -m harness.runner --update-baseline

up: ## Full stack: http://localhost:8080
	$(COMPOSE) up --build

down: ## Stop the stack
	$(COMPOSE) down

logs: ## Tail service logs
	$(COMPOSE) logs -f backend frontend

clean: ## Stop and delete volumes (destroys local data)
	$(COMPOSE) down -v
