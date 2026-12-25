"""The owner's Hugging Face key opens the private dataset. No download of a public file carries it.

That a sync does carry it is tested in test_lake.py.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import os
import pkgutil
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import fsspec
import httpx
import httpx2
import pytest
from huggingface_hub import constants
from huggingface_hub.utils import build_hf_headers

from wine_registry import enrichment, settings
from wine_registry.enrichment import embeddings

FILE = b"{}"


@pytest.fixture
def careless(signed_in: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """The key, and a client that sends it with every call that does not say, as it does outside this package."""
    monkeypatch.setattr(constants, "HF_HUB_DISABLE_IMPLICIT_TOKEN", False)
    assert signed_in in build_hf_headers()["authorization"]
    return signed_in


class Site:
    """Stands in for every site, below the HTTP libraries: sees each request as it would leave this computer."""

    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.limits = False

    def answer(self, library: ModuleType, request: Any) -> Any:
        self.requests.append(request)
        path = request.url.path
        if "/tree/" in path:
            listed = [{"type": "file", "path": "config.json", "size": len(FILE), "oid": "1" * 40}]
            return library.Response(200, json=listed, request=request)
        if "/resolve/" not in path:
            return library.Response(404, headers={"X-Error-Code": "RepoNotFound"}, request=request)
        if self.limits:
            return library.Response(429, request=request)
        headers = {"ETag": '"1"', "X-Repo-Commit": path.split("/resolve/")[1].split("/")[0]}
        return library.Response(200, content=FILE, headers=headers, request=request)


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    made = Site()
    for library in (httpx, httpx2):  # the package uses the first, the client of the Hub the second
        monkeypatch.setattr(
            library.HTTPTransport, "handle_request", lambda _, request, lib=library: made.answer(lib, request)
        )
    monkeypatch.setattr(constants, "HF_HUB_CACHE", str(tmp_path / "cache"))
    return made


def carry(requests: list[Any], key: str) -> bool:
    return any("authorization" in r.headers or key in str(r.headers.raw) for r in requests)


# --- what is sent ---


def test_the_model_is_downloaded_without_the_key(careless: str, site: Site) -> None:
    folder = Path(embeddings._snapshot(offline=False))
    assert (folder / "config.json").read_bytes() == FILE
    asked = " ".join(r.url.path for r in site.requests)
    assert "/tree/" in asked and "/resolve/" in asked, "the list of files, and each file"
    assert not carry(site.requests, careless)


@pytest.mark.parametrize("host", ["huggingface.co", "example.org"])
def test_a_pinned_file_is_downloaded_without_the_key(
    careless: str, site: Site, tmp_path: Path, host: str
) -> None:
    file = {"url": f"https://{host}/datasets/a/b/resolve/1/wines", "sha256": hashlib.sha256(FILE).hexdigest()}
    assert enrichment.download(file, tmp_path).read_bytes() == FILE
    (request,) = site.requests
    assert request.url.host == host and request.headers["user-agent"] == settings.USER_AGENT
    assert not carry(site.requests, careless)


def test_a_library_that_cannot_say_sends_no_key(signed_in: str, site: Site) -> None:
    with pytest.raises(FileNotFoundError):
        fsspec.open("hf://datasets/a/b/wines.csv", skip_instance_cache=True).open()
    assert site.requests and not carry(site.requests, signed_in)


def test_the_package_tells_the_client_before_it_is_loaded() -> None:
    """In a fresh interpreter, since the client reads its settings once; and whatever the owner's shell says."""
    code = "import wine_registry.lake, huggingface_hub.utils as u; print(u.build_hf_headers())"
    env = os.environ | {"HF_TOKEN": "hf_invented", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "0"}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)  # noqa: S603 - this Python, invented input
    assert "user-agent" in done.stdout and "hf_invented" not in done.stdout


def test_hugging_face_is_not_told_which_assistant_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("huggingface_hub.utils._headers.detect_agent", lambda: "some-assistant")
    assert "some-assistant" not in build_hf_headers(token=False)["user-agent"]


def test_a_model_the_hub_limits_says_what_to_do(site: Site) -> None:
    site.limits = True
    words = "Hugging Face limits .* wait a few minutes and try again; .* another connection. .* fetch model`"
    with pytest.raises(embeddings.ModelMissing, match=words):
        embeddings.fetch()


# --- every call in the package ---


def silent_calls(source: str) -> list[str]:
    """The calls of whatever takes a `token`, in any package, that do not say which.

    It does not see a function that is renamed, passed on or looked up by name, nor which of two functions a file
    imports under one name, nor a library that takes no `token`. Such a call sends no key all the same, since
    settings.py keeps the client from picking one up. What nothing here sees is lake.py using its own client, which
    has the key, for something public.
    """
    tree = ast.parse(source)
    imported = {name: pkgutil.resolve_name(path) for name, path in imports(tree).items()}
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    return [
        f"line {call.lineno}: {ast.unparse(call.func)}"
        for call in calls
        if takes_a_key(called(call.func, imported)) and not says(call)
    ]


def imports(tree: ast.Module) -> dict[str, str]:
    """The names a file imports from other packages, anywhere in it, and what each stands for."""
    paths: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:  # `import a.b` gives the name a, `import a.b as c` gives a.b
                path = name.name if name.asname else name.name.partition(".")[0]
                paths[name.asname or path] = path
        elif isinstance(node, ast.ImportFrom) and not node.level:
            paths |= {name.asname or name.name: f"{node.module}.{name.name}" for name in node.names}
    return paths


def called(func: ast.expr, imported: dict[str, Any]) -> Any:
    if isinstance(func, ast.Attribute):
        return getattr(called(func.value, imported), func.attr, None)
    return imported.get(func.id) if isinstance(func, ast.Name) else None


def takes_a_key(thing: Any) -> bool:
    try:
        return "token" in inspect.signature(thing.__init__ if isinstance(thing, type) else thing).parameters
    except (TypeError, ValueError):  # not something to call, or built in
        return False


def says(call: ast.Call) -> bool:
    given = [k.value for k in call.keywords if k.arg == "token"]
    return bool(given) and not (isinstance(given[0], ast.Constant) and given[0].value is None)


def test_every_call_in_the_package_says_whether_the_key_goes_along() -> None:
    package = settings.ROOT / "src"
    silent = {
        path.relative_to(package).as_posix(): calls
        for path in package.rglob("*.py")
        if (calls := silent_calls(path.read_text(encoding="utf-8")))
    }
    assert not silent, "say token=False for a public file; the key is for the private dataset (lake.py)"


def test_only_the_lake_handles_the_key() -> None:
    """No other file reads it, asks for it by `token=True`, or uses the lake's client, which has it."""
    handles = re.compile(r"HF_TOKEN|HUGGING_FACE_HUB_TOKEN|get_token|token=True|\b_api\b")
    package = settings.ROOT / "src"
    files = [p.name for p in package.rglob("*.py") if handles.search(p.read_text(encoding="utf-8"))]
    assert files == ["lake.py"]


@pytest.mark.parametrize(
    ("source", "silent"),
    [
        ("from huggingface_hub import snapshot_download\nsnapshot_download('a/b')", 1),
        ("from huggingface_hub import snapshot_download\nsnapshot_download('a/b', token=False)", 0),
        ("from huggingface_hub import hf_hub_download as get\nget('a/b', 'c', token=None)", 1),
        ("from huggingface_hub import hf_hub_download as get\nget('a/b', 'c', **options)", 1),
        ("import huggingface_hub\nhuggingface_hub.HfApi().model_info('a/b')", 1),
        ("import huggingface_hub as hub\nhub.HfApi(token=False).model_info('a/b')", 0),
        ("import huggingface_hub.utils\nhuggingface_hub.utils.build_hf_headers()", 1),
        ("def f():\n    from huggingface_hub import HfFileSystem\n    HfFileSystem()", 1),
        ("from model2vec import StaticModel\nStaticModel.from_pretrained('a/b')", 1),
        ("import httpx\nhttpx.get('https://huggingface.co/a/b')", 0),
    ],
)
def test_a_call_that_does_not_say_is_found(source: str, silent: int) -> None:
    assert len(silent_calls(source)) == silent
