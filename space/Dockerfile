# The online server (src/wine_registry/online.py) as a Hugging Face Docker Space. The Space holds this folder only.
#
# The code comes from the public repository, at the one commit written in below: git checks what it fetches against it.
# COMMIT is empty here on purpose, and a build without it stops. Only a commit of main belongs there.
#
# Nothing secret and nothing of the cellar is in a build. The keys are secrets of the Space, read when the server starts.
# The cellar and the outside data (some of it for private use only) come from the private dataset, then too.
ARG REPOSITORY=https://github.com/jtouley/wine-registry.git
ARG COMMIT=

# Pinned by digest, the tag in front is for people. Dependabot proposes newer ones.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS source
ARG REPOSITORY
ARG COMMIT
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates
WORKDIR /source
RUN test -n "$COMMIT" || { echo "COMMIT is empty: write in the commit of main to build" >&2; exit 1; }
RUN git init -q . && git fetch -q --depth 1 "$REPOSITORY" "$COMMIT" && git checkout -q --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "$COMMIT" && git log -1 --format=%cI > CODE_DATE

FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv

# Owned by root, so that the server cannot change its own code.
WORKDIR /app
# CODE_DATE is when the commit was made: with it the server can tell tables that newer code made from older ones.
COPY --from=source /source/pyproject.toml /source/uv.lock /source/README.md /source/LICENSE /source/CODE_DATE ./
COPY --from=source /source/src ./src
COPY --from=source /source/contracts ./contracts
COPY --from=source /source/ontology ./ontology
COPY --from=source /source/config ./config
COPY --from=source /source/catalog ./catalog
COPY --from=source /source/dbt ./dbt
COPY --from=source /source/covenant.yaml ./covenant.yaml
# covenant comes from its public repository, at the commit uv.lock names. Git is here for that alone, and leaves with this layer.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 uv sync --frozen --no-dev --no-cache \
    && apt-get purge -y --auto-remove git && rm -rf /var/lib/apt/lists/*
# The text model that the tables need: the server never downloads it. The contract of mart_wine_embeddings names its revision,
# and a file that is not the one written down here stops the build.
ENV HF_HUB_CACHE=/app/text-model
COPY text-model.sha256 ./
RUN .venv/bin/wine-registry fetch model && chmod -R a+rX "$HF_HUB_CACHE" \
    && cd "$HF_HUB_CACHE"/models--*/snapshots/* && sha256sum --check --strict /app/text-model.sha256

# Spaces run a container as user 1000. This disk is emptied at every restart; /data is the bucket, which is not.
RUN useradd --create-home --uid 1000 user
USER user
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    DO_NOT_TRACK=1 \
    WINE_REGISTRY_LAKE=/home/user/lake \
    WINE_REGISTRY_STATE=/data/sign-ins
WORKDIR /home/user
EXPOSE 7860
CMD ["python", "-m", "wine_registry.online"]
