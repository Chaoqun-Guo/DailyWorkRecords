PYTHON := .venv/bin/python -IB
GATES := doctor static test collect offline compose frontend backend integration consistency e2e context webdav dev
.PHONY: $(GATES) resume trace release-check up down logs

$(GATES):
	$(PYTHON) scripts/quality.py $@

trace resume:
	$(PYTHON) scripts/checkpoint.py $@

release-check:
	$(PYTHON) scripts/quality.py release

up down:
	@echo 'Mixed production workspace. Use the authorized runbook in docs/OPERATIONS.md.' >&2
	@exit 2

logs:
	docker compose logs -f
