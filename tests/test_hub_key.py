"""The owner's Hugging Face key opens the private dataset. No download of a public file carries it.

That a sync does carry it is tested in test_lake.py.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import pkgutil
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import httpx2
import pytest
from huggingface_hub import constants
from huggingface_hub.utils import build_hf_headers

from wine_registry import enrichment, settings
from wine_registry.enrichment import embeddings

KEY = "hf_invented"
FILE = b"{}"


@pytest.fixture(params=["HF_TOKEN", "a saved login"])
def signed_in(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A computer with a key in one of the places where the client of the Hub looks by itself."""
    login = tmp_path / "token"
    monkeypatch.setattr(constants, "HF_TOKEN_PATH", str(login))
    monkeypatch.setattr(constants, "HF_HUB_DISABLE_IMPLICIT_TOKEN", False)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    if request.param == "HF_TOKEN":
        monkeypatch.setenv("HF_TOKEN", KEY)
    else:
        login.write_text(KEY)
    assert KEY in str(build_hf_headers()), "a call that does not say sends the key"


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
            return library.Response(404, request=request)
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


def keyless(requests: list[Any]) -> bool:
    return not any("authorization" in r.headers or KEY in str(r.headers.raw) for r in requests)


# --- what is sent ---


def test_the_model_is_downloaded_without_the_key(signed_in: None, site: Site) -> None:
    folder = Path(embeddings._snapshot(offline=False))
    assert (folder / "config.json").read_bytes() == FILE
    asked = " ".join(r.url.path for r in site.requests)
    assert "/tree/" in asked and "/resolve/" in asked, "the list of files, and each file"
    assert keyless(site.requests)


@pytest.mark.parametrize("host", ["huggingface.co", "hf.co", "example.org"])
def test_a_pinned_file_is_downloaded_without_the_key(
    signed_in: None, site: Site, tmp_path: Path, host: str
) -> None:
    file = {"url": f"https://{host}/datasets/a/b/resolve/1/wines", "sha256": hashlib.sha256(FILE).hexdigest()}
    assert enrichment.download(file, tmp_path).read_bytes() == FILE
    assert host in [r.url.host for r in site.requests]
    assert keyless(site.requests)


def test_a_model_the_hub_limits_says_to_wait(site: Site) -> None:
    site.limits = True
    with pytest.raises(
        embeddings.ModelMissing, match="could not be downloaded .* wait a few minutes"
    ) as error:
        embeddings.fetch()
    assert "HF_TOKEN" not in str(error.value), "a key would change nothing"


# --- every call in the package ---


def silent_calls(source: str) -> list[str]:
    """The calls of whatever takes a `token`, in any package, that do not say which: such a call picks up the key."""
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
