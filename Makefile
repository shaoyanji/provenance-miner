# provenance-miner monorepo. The library's own targets (demo, mine, serve, cov)
# live in packages/core/Makefile.

COMPOSE ?= docker compose
PYTHON  ?= python3
DEPS    := postgres redis minio

.PHONY: help install up down logs migrate stripe-setup seed test test-core test-apps lint format smoke clean

help:
	@echo "make up        build and start api, worker, postgres, redis, minio"
	@echo "make down      stop the stack (add ARGS=-v to drop volumes)"
	@echo "make migrate   apply database migrations and create the report bucket"
	@echo "make stripe-setup   create the Stripe meter and prices (needs STRIPE_SECRET_KEY)"
	@echo "make seed      create a tenant and print its first API key"
	@echo "make test      library tests + app tests (starts postgres, redis, minio)"
	@echo "make lint      ruff and mypy"
	@echo "make smoke     end-to-end curl test against the running stack"

install:
	$(PYTHON) -m pip install -r requirements-dev.txt

up:
	$(COMPOSE) up --build -d --wait
	@echo "API ready on http://localhost:$${API_PORT:-8000} - run 'make seed' for an API key"

down:
	$(COMPOSE) down $(ARGS)

logs:
	$(COMPOSE) logs -f api worker

migrate:
	$(COMPOSE) run --rm migrate

seed:
	$(COMPOSE) exec api pm-admin create-tenant --name "$${TENANT_NAME:-Demo}" --plan "$${TENANT_PLAN:-free}"

stripe-setup:
	$(COMPOSE) run --rm api pm-admin stripe-setup

test: test-core test-apps

test-core:
	cd packages/core && $(PYTHON) -m pytest

test-apps:
	$(COMPOSE) --profile test up -d --wait $(DEPS) stripe-mock
	$(PYTHON) -m pytest

lint:
	cd packages/core && ruff check src tests
	ruff check .
	ruff format --check .
	mypy packages/common/src apps/api/src apps/worker/src

format:
	ruff check --fix .
	ruff format .

smoke:
	./scripts/smoke.sh

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
