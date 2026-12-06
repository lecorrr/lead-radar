.DEFAULT_GOAL := help
.PHONY: help install env check format test eval serve up down n8n-setup airtable logs

# A global PYTHONPATH (a sourced ROS 2 setup sets one) would shadow the virtual environment.
unexport PYTHONPATH
EVAL_MODEL ?= baseline
SET ?= dev

help:
	@echo "install    install dependencies from uv.lock"
	@echo "env        create .env and fill its generated secrets"
	@echo "check      everything CI runs: format, lint, types, tests with coverage, workflow tests"
	@echo "format     format and auto-fix lint findings"
	@echo "test       Python tests only"
	@echo "eval       the eval on the saved websites (EVAL_MODEL=openai|ollama|baseline, SET=dev|test|all)"
	@echo "serve      run the service here, without Docker"
	@echo "up         build the image and start the service and n8n"
	@echo "down       stop them (data volumes are kept)"
	@echo "n8n-setup  load the credentials and workflows into the running n8n and publish them"
	@echo "airtable   create the Leads table in your Airtable base"
	@echo "logs       follow both containers' logs"

install:
	uv sync --locked

env:
	uv run --locked lead-radar make-env

check:
	uv run --locked ruff format --check src tests
	uv run --locked ruff check src tests
	uv run --locked mypy src
	uv run --locked coverage run -m pytest -q
	uv run --locked coverage report
	node --test n8n/tests/*.test.mjs

format:
	uv run --locked ruff format src tests
	uv run --locked ruff check --fix src tests

test:
	uv run --locked pytest -q

eval:
	uv run --locked lead-radar eval --model $(EVAL_MODEL) --set $(SET)

serve:
	uv run --locked lead-radar serve

up:
	docker compose up -d --build --wait

down:
	docker compose down

n8n-setup:
	bash scripts/n8n-setup.sh

airtable:
	uv run --locked lead-radar airtable-setup

logs:
	docker compose logs -f
