.DEFAULT_GOAL := help
.NOTPARALLEL:
.PHONY: help init install setup start stop restart status logs

ifeq ($(OS),Windows_NT)
PYTHON ?= python
else
PYTHON ?= python3
endif
DOCKER ?= docker
COMPOSE = $(DOCKER) compose -p personal-harness-jarvis -f compose.yaml -f compose.jarvis.yaml

help:
	@echo "make setup    Prepare credentials, build and start the local workspace"
	@echo "make install  Prepare credentials and build without starting"
	@echo "make init     Create .docker.env only if missing"
	@echo "make start    Start the installed workspace on http://127.0.0.1:8788"
	@echo "make stop     Stop services and keep all data"
	@echo "make restart  Restart services and reload .docker.env"
	@echo "make status   Show service health"
	@echo "make logs     Show the last 80 lines of local service logs"

init:
	"$(PYTHON)" scripts/init-docker-env.py

install: init
	$(COMPOSE) build app model-accounts

setup: install start

start: init
	$(COMPOSE) up -d --wait --no-build app
	@echo "Open http://127.0.0.1:8788 and use HARNESS_TOKEN from .docker.env"

stop:
	$(COMPOSE) stop app model-accounts

restart: stop start

status:
	$(COMPOSE) ps

logs:
	$(COMPOSE) logs --tail 80
