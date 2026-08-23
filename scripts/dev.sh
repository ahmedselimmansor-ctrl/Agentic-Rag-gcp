#!/usr/bin/env bash
# Local development: Postgres in Docker, API on the host with reload.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ ! -f .env ]; then
    echo "creating .env from .env.example"
    cp .env.example .env
fi

docker compose up postgres -d

echo "waiting for postgres…"
until docker compose exec -T postgres pg_isready -U rag -d agentic_rag >/dev/null 2>&1; do
    sleep 1
done

export PYTHONPATH="$ROOT/backend:$ROOT"
cd "$ROOT/backend"

python3 -m alembic upgrade head

echo
echo "API      http://localhost:8000"
echo "Docs     http://localhost:8000/docs"
echo "Frontend run 'make frontend' in another terminal"
echo

exec python3 -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
