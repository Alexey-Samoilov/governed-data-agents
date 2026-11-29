# Everything runs in Docker; only `make env` needs a local python3 (stdlib).
COMPOSE      := docker compose
COMPOSE_JWT  := docker compose -f docker-compose.yml -f docker-compose.jwt.yml
UID_GID      := $(shell id -u):$(shell id -g)
# ./runs is created first: a bind-mount source Docker creates itself is owned by root on Linux.
RUN_AGENTS   := mkdir -p runs && $(COMPOSE) run --rm --user $(UID_GID) agents

.PHONY: help env up down reset probe demo run tools apply-mart psql logs keys up-jwt probe-jwt demo-jwt test lint

help:            ## show the targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | expand -t 16

env:             ## create .env with random local secrets
	@python3 scripts/make_env.py

up:              ## build and start Postgres + the MCP server
	$(COMPOSE) up -d --build --wait

down:            ## stop everything and delete the database volume
	$(COMPOSE) down -v

reset:           ## wipe what the agents wrote (keeps data and request DG-142)
	$(COMPOSE) exec -T db psql -q -U meridian_admin -d meridian < db/reset.sql

probe:           ## access matrix per agent, enforced by Postgres (no LLM)
	$(RUN_AGENTS) probe

demo:            ## the whole team with scripted playbooks instead of an LLM (no API key)
	$(RUN_AGENTS) run --scripted

run:             ## the whole team driven by YOUR LLM (set LLM_* in .env)
	$(RUN_AGENTS) run

tools:           ## the server's tools, local risk levels and which agents may use them
	$(RUN_AGENTS) tools

apply-mart:      ## the human step: build the approved, minimised marketing mart
	$(COMPOSE) exec -T db psql -U meridian_admin -d meridian < db/apply_approved_mart.sql

psql:            ## a psql shell as the database admin
	$(COMPOSE) exec db psql -U meridian_admin -d meridian

logs:            ## follow the MCP server log (metadata only)
	$(COMPOSE) logs -f mcp

keys:            ## dev key pair for JWT mode (./keys, git-ignored)
	mkdir -p keys
	$(COMPOSE) run --rm --no-deps --user $(UID_GID) -v "$(CURDIR)/keys:/app/keys" agents keys --out keys

up-jwt: keys     ## restart the MCP server in JWT mode
	$(COMPOSE_JWT) up -d --build --wait

probe-jwt:       ## access matrix with per-agent JWTs (+ forged-header check)
	$(COMPOSE_JWT) run --rm agents probe

demo-jwt:        ## scripted team run with per-agent JWTs
	mkdir -p runs && $(COMPOSE_JWT) run --rm --user $(UID_GID) agents run --scripted

test:            ## unit tests (+ integration tests when the stack is up)
	python3 -m pytest -q

lint:
	python3 -m ruff check .
