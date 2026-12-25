# make help lists the targets.
.DEFAULT_GOAL := help
RUN := uv run wine-registry
.PHONY: help setup hooks lint fmt sprawl sprawl-update sprawl-accept-new test test-fast ingest dbt-build validate-odcs codegen fetch sync-hf serve-mcp

help:            ## this list
	@grep -hE '^[a-z-]+: *.*##' $(MAKEFILE_LIST) | sed -E 's/: *.*## */\t/' | expand -t 20

setup:           ## install the locked environment
	uv sync --locked

hooks: setup     ## install the pre-commit hooks
	uv run pre-commit install

lint:            ## every pre-commit hook on every file
	uv run pre-commit run --all-files

fmt:             ## fix lint findings and format the code
	uv run ruff check --fix src tests
	uv run ruff format src tests

# `uv run covenant lint` runs every gate, `uv run covenant lint types` one of them; covenant's README lists them.
sprawl:          ## no new test-to-test imports, duplicate fixtures, dead code, dead fixtures or copy-paste
	uv run covenant lint sprawl
	uv run covenant lint dead-fixtures
	uv run covenant lint copies

sprawl-update:   ## after fixing findings: drop them from both baselines (never adds an entry); ruff fixes what it can
	uv run covenant lint --fix sprawl
	uv run covenant lint copies

sprawl-accept-new: ## add today's new findings to both baselines and record changed settings (say why in the PR)
	uv run covenant lint --accept-new sprawl
	uv run covenant lint copies

test:            ## every test
	uv run pytest -n auto

test-fast:       ## the tests that do not build the warehouse
	uv run pytest -n auto -m "not dbt"

# make ingest PHOTOS="IMG_1.jpg IMG_2.heic" ROLE=front_label
ingest:          ## store photos: PHOTOS="a.jpg b.jpg" ROLE=front_label [ARGS="--read-with-api --storage-unit ..."]
	$(RUN) ingest $(PHOTOS) --role $(ROLE) $(ARGS)

dbt-build:       ## rebuild the tables and test every contract
	$(RUN) build

validate-odcs:   ## contracts, ontology, generated dbt files and exported tables
	$(RUN) validate

codegen:         ## write the dbt files that follow from the contracts (covenant does, as covenant.yaml says)
	$(RUN) codegen --write

fetch:           ## download the pinned open datasets and the text model
	$(RUN) fetch

sync-hf:         ## send new files to the private dataset
	$(RUN) sync

serve-mcp:       ## run the MCP server over stdio
	uv run wine-registry-mcp
