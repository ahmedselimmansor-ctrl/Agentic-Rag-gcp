#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
docker compose up postgres -d
export PYTHONPATH="$ROOT/backend:$ROOT/.pydeps"
cd "$ROOT/backend"
python3 -m alembic upgrade head
python3 -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
