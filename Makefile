.PHONY: setup demo test evals e2e lint up down

setup:
	uv sync

demo: setup
	@echo "Console at http://127.0.0.1:8000 (mock provider, no keys needed)"
	uv run agentops serve --host 127.0.0.1 --port 8000

test: setup
	uv run pytest

evals: setup
	uv run python evals/run.py --check

lint: setup
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

e2e:
	cd e2e && npm ci && npx playwright install chromium && npx playwright test

up:
	docker compose up

down:
	docker compose down
