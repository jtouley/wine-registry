"""space/: what the online server's image is built from, and what may never be in it."""

import re

import yaml

from wine_registry import online, settings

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


def test_it_does_not_run_as_root():
    last = max(n for n, line in enumerate(LINES) if line.startswith("USER "))
    assert LINES[last] == "USER user"
    assert not [line for line in LINES[last:] if line.startswith(("RUN", "COPY", "ADD"))]


def test_a_build_gets_no_key_and_nothing_but_code():
    given = " ".join([*those("ARG"), *those("ENV")])
    assert not re.search("TOKEN|SECRET|KEY|CLIENT|OWNER|DATASET", given)
    ours = [c.split()[1:-1] for c in those("COPY") if c.startswith("--from=source ")]
    copied = {path.removeprefix("/source/") for paths in ours for path in paths}
    assert copied == {
        *("pyproject.toml", "uv.lock", "README.md", "LICENSE"),
        *("src", "contracts", "ontology", "config", "dbt"),
    }
    assert not [name for name in copied if not (settings.ROOT / name).exists()]


def test_the_space_has_the_sign_in_and_the_port_of_the_server():
    about = yaml.safe_load((SPACE / "README.md").read_text(encoding="utf-8").split("---")[1])
    assert about["sdk"] == "docker" and about["hf_oauth"] is True
    assert about["app_port"] == online.PORT == int(those("EXPOSE")[0])
