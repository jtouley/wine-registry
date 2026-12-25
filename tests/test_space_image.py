"""space/: what the online server's image is built from, and what may never be in it."""

import re

import yaml

from wine_registry import online, settings, warehouse

SPACE = settings.ROOT / "space"
LINES = [
    line
    for line in (SPACE / "Dockerfile").read_text(encoding="utf-8").replace("\\\n", "").splitlines()
    if line and not line.startswith("#")
]


def those(instruction: str) -> list[str]:
    return [line.split(maxsplit=1)[1] for line in LINES if line.startswith(f"{instruction} ")]


def test_every_image_is_pinned_and_the_commit_is_left_to_whoever_deploys():
    images = [*those("FROM"), *(c for c in those("COPY") if c.startswith("--from=ghcr.io"))]
    assert len(images) == 3
    assert not [image for image in images if not re.search(r"@sha256:[0-9a-f]{64}( |$)", image)]
    assert "COMMIT=" in those("ARG")


def test_the_image_knows_how_old_its_code_is():
    """There is no git in it, so the date is written down where the commit was checked out."""
    [checkout] = [run for run in those("RUN") if "git checkout" in run]
    assert checkout.endswith("&& git log -1 --format=%cI > CODE_DATE")


def test_git_is_in_the_image_only_while_covenant_is_fetched():
    """uv.lock names a commit of covenant's repository, which uv needs git for. The server has no use for git."""
    [install] = [run for run in those("RUN") if "uv sync" in run]
    steps = [
        install.index(step)
        for step in ("--no-install-recommends git", "uv sync --frozen", "--auto-remove git")
    ]
    assert steps == sorted(steps)


def test_it_does_not_run_as_root():
    last = max(n for n, line in enumerate(LINES) if line.startswith("USER "))
    assert LINES[last] == "USER user"
    assert not [line for line in LINES[last:] if line.startswith(("RUN", "COPY", "ADD"))]


def test_a_build_gets_no_key():
    given = " ".join([*those("ARG"), *those("ENV")])
    assert not re.search("TOKEN|SECRET|KEY|CLIENT|OWNER|DATASET", given)


def test_the_image_has_every_folder_that_shapes_the_tables_and_nothing_but_code(lake, monkeypatch):
    """Which ones, the program says. Without one of them the server would take the dataset's tables for ones made by
    other code. A folder that is in the image and shapes no table fails here too: it has to be allowed by hand."""
    read = []
    monkeypatch.setattr(warehouse, "file_sha256", lambda path: read.append(path) or "")
    warehouse.definitions(lake)
    needed = {path.relative_to(settings.ROOT).parts[0] for path in read}
    ours = [c.split()[1:] for c in those("COPY") if c.startswith("--from=source ")]
    folders = {source: target for *sources, target in ours for source in sources if target != "./"}
    assert folders == {f"/source/{name}": f"./{name}" for name in needed}
    files = {source for *sources, target in ours for source in sources if target == "./"}
    assert files == {
        f"/source/{name}" for name in ("pyproject.toml", "uv.lock", "README.md", "LICENSE", "CODE_DATE")
    }


def test_the_text_model_is_in_the_image_checked_file_by_file():
    """Without it the server keeps its tables to itself. A name in the list that is not there stops the build."""
    assert [run for run in those("RUN") if "fetch model" in run and "sha256sum --check --strict" in run]
    listed = [line.split() for line in (SPACE / "text-model.sha256").read_text(encoding="utf-8").splitlines()]
    assert all(re.fullmatch("[0-9a-f]{64}", checksum) for checksum, _ in listed)
    assert {"model.safetensors", "tokenizer.json", "config.json"} <= {name for _, name in listed}


def test_the_space_has_the_sign_in_and_the_port_of_the_server():
    about = yaml.safe_load((SPACE / "README.md").read_text(encoding="utf-8").split("---")[1])
    assert about["sdk"] == "docker" and about["hf_oauth"] is True
    assert about["app_port"] == online.PORT == int(those("EXPOSE")[0])
