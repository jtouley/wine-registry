# make help lists the targets.
.DEFAULT_GOAL := help
RUN := uv run wine-registry
.PHONY: help setup hooks lint test test-fast ingest dbt-build validate-odcs codegen fetch sync-hf serve-mcp

help:            ## this list
	@grep -hE '^[a-z-]+: *.*##' $(MAKEFILE_LIST) | sed -E 's/: *.*## */\t/' | expand -t 16

setup:           ## install the locked environment
	uv sync --locked

hooks: setup     ## install the pre-commit hooks
	uv run pre-commit install

lint:            ## every pre-commit hook on every file
	uv run pre-commit run --all-files

test:            ## every test
	uv run pytest -n auto

test-fast:       ## the tests that do not build the warehouse
	uv run pytest -n auto -m "not dbt"

# make ingest PHOTOS="IMG_1.jpg IMG_2.heic" ROLE=front_label
ingest:          ## store and read photos: PHOTOS="a.jpg b.jpg" ROLE=front_label [ARGS="--storage-unit ..."]
	$(RUN) ingest $(PHOTOS) --role $(ROLE) $(ARGS)

dbt-build:       ## rebuild the tables and test every contract
	$(RUN) build

validate-odcs:   ## contracts, ontology, generated dbt files and exported tables
	$(RUN) validate

codegen:         ## write the dbt files that follow from the contracts
	$(RUN) codegen --write

fetch:           ## download the pinned open datasets
	$(RUN) fetch

sync-hf:         ## send new files to the private dataset
	$(RUN) sync

serve-mcp:       ## run the MCP server over stdio
	uv run wine-registry-mcp
