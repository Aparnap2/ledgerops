SHELL := /bin/bash
.DEFAULT_GOAL := help

.PHONY: help install format format-check lint typecheck test test-integration test-web-unit e2e-web gates db-migrate db-roles up down ps hooks

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "%-18s %s\n", $$1, $$2}'

install: ## Install python and web dependencies
	uv sync
	pnpm install

format: ## Format python and web sources
	uv run ruff format backend apps tests
	pnpm -C apps/web biome format --write .

format-check: ## Verify formatting without writing
	uv run ruff format --check backend apps tests
	pnpm -C apps/web biome format .

lint: ## Lint python and web sources
	uv run ruff check backend apps tests
	pnpm -C apps/web biome check .

typecheck: ## Run static type checks
	uv run mypy backend apps
	pnpm -C apps/web tsc --noEmit

test: ## Run unit tests only
	uv run pytest -m "not integration and not e2e and not security and not eval"

test-integration: ## Run integration and security tests (requires docker services)
	uv run pytest -m "integration or security"

test-web-unit: ## Run web unit tests
	pnpm -C apps/web test:unit

e2e-web: ## Run Playwright web E2E (seeds a throwaway firm, starts API + web)
	pnpm -C apps/web exec playwright test

gates: ## Run the full local gate sequence
	./scripts/gates.sh

db-migrate: ## Apply database migrations
	uv run alembic upgrade head

db-roles: ## Activate the application database role
	uv run python -m scripts.bootstrap_roles

up: ## Start local postgres, redis and minio
	docker compose up -d --wait

down: ## Stop local services
	docker compose down

ps: ## Show local service status
	docker compose ps

hooks: ## Install git hooks
	./scripts/install-hooks.sh
