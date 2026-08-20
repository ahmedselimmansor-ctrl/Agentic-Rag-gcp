.PHONY: dev backend frontend migrate harness up down test

dev:
	docker compose up postgres -d
	cd backend && python -m alembic upgrade head
	cd backend && uvicorn app.main:app --reload --port 8000

backend:
	cd backend && uvicorn app.main:app --reload --port 8000

frontend:
	cd frontend && npm run dev

migrate:
	cd backend && python -m alembic upgrade head

harness:
	PYTHONPATH=. python -m harness.runner
	PYTHONPATH=. python -m harness.runner --live http://localhost:8000 || true

test:
	cd backend && python -m pytest -q

up:
	docker compose up --build

down:
	docker compose down
