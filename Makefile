.PHONY: dev test up down logs rebuild-check

dev:
	PYTHONPATH=backend .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port $${WORKLOG_PORT:-8080}

.PHONY: doctor static collect offline compose release-check
doctor static test collect offline compose:
	.venv/bin/python -IB scripts/quality.py $@

release-check:
	.venv/bin/python -IB scripts/quality.py release

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f
