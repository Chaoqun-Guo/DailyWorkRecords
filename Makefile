.PHONY: dev test up down logs rebuild-check

dev:
	PYTHONPATH=backend .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port $${WORKLOG_PORT:-8080}

test:
	.venv/bin/pytest tests/ -v

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f
