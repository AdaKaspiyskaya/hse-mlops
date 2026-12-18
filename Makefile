.DEFAULT_GOAL := help
CONFIG ?= baseline
CONCURRENCY ?= 4
COMPOSE := docker compose

help:
	@echo "up | health | seed | test | eval CONFIG=baseline | load CONFIG=baseline CONCURRENCY=4 | down | clean"

up:
	$(COMPOSE) build agent
	$(COMPOSE) up -d --no-build --wait --wait-timeout 300

health:
	$(COMPOSE) exec -T agent python -m tools.manage health

seed:
	$(COMPOSE) exec -T agent python -m tools.manage seed

test:
	$(COMPOSE) exec -T agent python -m pytest tests -q

eval:
	$(COMPOSE) exec -T domain python -m tools.evaluate --config $(CONFIG) --split eval --repeats 2

load:
	$(COMPOSE) exec -T domain python -m tools.load --config $(CONFIG) --concurrency $(CONCURRENCY) --requests 30

switch:
	CONFIG=$(CONFIG) $(COMPOSE) up -d --no-build --force-recreate --wait agent

release-check: test

real-regression:
	$(COMPOSE) exec -T domain python -m tools.evaluate --config $(CONFIG) --split dev --repeats 1 --no-custom --strict-automatic --case-ids dev-11 dev-14 dev-16 dev-17 dev-19 dev-21

down:
	$(COMPOSE) down

clean:
	$(COMPOSE) down -v

.PHONY: help up health seed test eval load switch release-check real-regression down clean
