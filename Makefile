# Ops Intel — developer shortcuts. Windows without make: see scripts/ops.ps1 (same targets).
-include .env
POSTGRES_USER ?= opsintel
POSTGRES_PASSWORD ?= opsintel_dev_password
POSTGRES_DB ?= opsintel
API_HOST_PORT ?= 8080
API := http://localhost:$(API_HOST_PORT)
TEST_DB_URL := postgresql+asyncpg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@db:5432/opsintel_test

.PHONY: help up down logs ps reseed brief test test-local lint psql n8n n8n-import open

help:          ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

up:            ## Build and start db + api (dashboard at http://localhost:8080)
	@test -f .env || cp .env.example .env
	docker compose up --build -d
	@echo "Dashboard: $(API)   API docs: $(API)/docs"

down:          ## Stop everything (data volume is kept)
	docker compose --profile n8n down

logs:          ## Follow API logs
	docker compose logs -f api

ps:            ## Container status
	docker compose ps

reseed:        ## Wipe tickets and regenerate the 80-ticket demo story relative to now
	docker compose exec api python -m app.seed --force

brief:         ## Force-generate a fresh executive brief and print it
	curl -s -X POST $(API)/api/reports/executive-brief -H "Content-Type: application/json" \
	  -H "X-API-Key: $(API_KEY)" -d '{"force_regenerate": true}'

test:          ## Run the full test suite inside Docker against a disposable database
	@docker compose exec -T db psql -U $(POSTGRES_USER) -d postgres -tAc \
	  "SELECT 1 FROM pg_database WHERE datname='opsintel_test'" | grep -q 1 || \
	  docker compose exec -T db psql -U $(POSTGRES_USER) -d postgres -c "CREATE DATABASE opsintel_test"
	docker compose run --rm --no-deps --user root --entrypoint sh -v "$(CURDIR)/backend:/srv" \
	  -e TEST_DATABASE_URL=$(TEST_DB_URL) api \
	  -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider"

test-local:    ## Unit tests on your machine (DB tests run if TEST_DATABASE_URL is set)
	cd backend && python -m pytest -q

lint:          ## Ruff lint
	cd backend && ruff check .

psql:          ## Open psql in the database container
	docker compose exec db psql -U $(POSTGRES_USER) -d $(POSTGRES_DB)

n8n:           ## Start with the optional n8n automation service (http://localhost:5678)
	docker compose --profile n8n up --build -d

n8n-import:    ## Import the three workflow templates into the running n8n
	docker compose exec n8n n8n import:workflow --separate --input=/workflows
