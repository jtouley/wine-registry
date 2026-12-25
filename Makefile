# make help lists the targets.
.DEFAULT_GOAL := help
RUN := uv run wine-registry
.PHONY: help setup hooks lint fmt sprawl sprawl-update sprawl-accept-new test test-fast smoke ingest dbt-build validate-odcs codegen fetch sync-hf serve-mcp

help:            ## this list
	@grep -hE '^[a-z-]+: *.*##' $(MAKEFILE_LIST) | sed -E 's/: *.*## */\t/' | expand -t 20

setup:           ## install the locked environment
	uv sync --locked

hooks: setup     ## install the pre-commit hooks
	uv run pre-commit install

lint:            ## every pre-commit hook on every file
	uv run pre-commit run --all-files

fmt:             ## fix lint findings and format the code
	uv run ruff check --fix src scripts tests
	uv run ruff format src scripts tests

sprawl:          ## no new test-to-test imports, duplicate fixtures, dead code, dead fixtures or copy-paste
	uv run python scripts/check_sprawl.py --ci
	uv run python scripts/jscpd.py --baseline .jscpd-baseline.json --fail-on-new-clones --new-only
	uv run python scripts/check_jscpd_baseline.py

sprawl-update:   ## after fixing findings: drop them from both baselines (never adds an entry)
	uv run python scripts/check_sprawl.py --update
	uv run python scripts/jscpd.py --baseline .jscpd-baseline.json --fail-on-new-clones --new-only
	uv run python scripts/jscpd.py --baseline .jscpd-baseline.json --update-baseline --silent

sprawl-accept-new: ## add today's new findings to both baselines and record changed settings (say why in the PR)
	uv run python scripts/check_sprawl.py --accept-new
	uv run python scripts/jscpd.py --baseline .jscpd-baseline.json --update-baseline

test:            ## every test, with the coverage floor of pyproject.toml
	uv run pytest -n auto --cov --cov-report=term:skip-covered

test-fast:       ## the tests that do not build the warehouse
	uv run pytest -n auto -m "not dbt"

smoke:           ## a new lake with one invented bottle: build it and ask what to drink
	uv run python scripts/smoke.py

# make ingest PHOTOS="IMG_1.jpg IMG_2.heic" ROLE=front_label
ingest:          ## store photos: PHOTOS="a.jpg b.jpg" ROLE=front_label [ARGS="--read-with-api --storage-unit ..."]
	$(RUN) ingest $(PHOTOS) --role $(ROLE) $(ARGS)

dbt-build:       ## rebuild the tables and test every contract
	$(RUN) build

validate-odcs:   ## contracts, ontology, generated dbt files and exported tables
	$(RUN) validate

codegen:         ## write the dbt files that follow from the contracts
	$(RUN) codegen --write

fetch:           ## bring the outside data from your dataset, and the text model
	$(RUN) fetch

sync-hf:         ## send new files to the private dataset
	$(RUN) sync

serve-mcp:       ## run the MCP server over stdio
	uv run wine-registry-mcp
