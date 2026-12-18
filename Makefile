.PHONY: up down migrate test replay run

up:
	docker compose up -d

down:
	docker compose down

migrate:
	@set -a; [ -f .env ] && . ./.env; set +a; uv run python scripts/migrate.py

test:
	@set -a; [ -f .env ] && . ./.env; set +a; uv run pytest

replay:
	@uv run python scripts/replay.py --expect $${EXPECT:-fresh}

run:
	@set -a; [ -f .env ] && . ./.env; set +a; uv run uvicorn app.main:app --host 127.0.0.1 --port $${PORT:-8000}
