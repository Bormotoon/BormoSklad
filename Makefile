.PHONY: help setup rust-dev lint format typecheck arch-check test-rust test-python test-integration test-all check db-up db-down run-api run-worker

UV ?= uv
CARGO ?= cargo
export PYO3_PYTHON ?= $(CURDIR)/.venv/bin/python

help: ## Show available commands
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

setup: ## Sync Python dependencies and compile Rust bormosklad-core extension
	$(UV) sync --group dev
	$(UV) run maturin develop -m crates/bormosklad-core/Cargo.toml

rust-dev: ## Rebuild Rust PyO3 extension (bormosklad-core) into active .venv
	$(UV) run maturin develop -m crates/bormosklad-core/Cargo.toml

lint: ## Run Ruff lint/format check and Cargo clippy (-D warnings)
	$(UV) run ruff check backend crates/bormosklad-core/python
	$(UV) run ruff format --check backend crates/bormosklad-core/python
	$(CARGO) clippy --workspace --all-targets -- -D warnings

format: ## Auto-format Python (Ruff) and Rust (rustfmt)
	$(UV) run ruff check --fix backend crates/bormosklad-core/python
	$(UV) run ruff format backend crates/bormosklad-core/python
	$(CARGO) fmt --all

typecheck: ## Run basedpyright in strict mode
	$(UV) run basedpyright

arch-check: ## Verify modular monolith boundaries via import-linter
	$(UV) run lint-imports

test-rust: ## Run Rust unit tests and proptest property-based suites
	$(CARGO) test --workspace

test-python: ## Run fast Python unit & Hypothesis tests (no DB required)
	$(UV) run pytest -m unit

test-integration: ## Run PostgreSQL 18 integration tests (requires `make db-up`)
	$(UV) run pytest -m integration

test-all: test-rust ## Run all Rust and Python tests
	$(UV) run pytest

check: lint typecheck arch-check test-rust test-python ## Full local CI gate (run before finishing any task)

db-up: ## Start local PostgreSQL 18 dev container
	docker compose -f docker-compose.dev.yml up -d --wait

db-down: ## Stop local PostgreSQL 18 dev container
	docker compose -f docker-compose.dev.yml down

run-api: ## Run BormoSklad API locally via Granian
	MALLOC_ARENA_MAX=2 $(UV) run granian --interface asgi bormosklad.api.app:app --host 0.0.0.0 --port 8000 --reload

run-worker: ## Run Procrastinate background worker locally
	MALLOC_ARENA_MAX=2 $(UV) run procrastinate --app=bormosklad.workers.app.worker_app worker
