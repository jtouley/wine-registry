"""The files of other projects are as they were, but for the changes that third_party/taken_over.yaml names."""

from __future__ import annotations

import hashlib

from wine_registry import settings

LISTED = settings.read_yaml(settings.ROOT / "third_party/taken_over.yaml")


def test_a_file_taken_over_is_the_original_but_for_the_changes_that_are_named():
    for source in LISTED:
        for file in source["files"]:
            first, _, text = (settings.ROOT / file["path"]).read_text(encoding="utf-8").partition("\n")
            for said in (source["project"], source["version"], file["original"], source["licence"]):
                assert said in first, f"{file['path']} does not say where it is from"
            for change in file.get("changes", []):
                assert change["why"] and text.count(change["ours"]) == 1, file["path"]
                text = text.replace(change["ours"], change["theirs"])
            assert hashlib.sha256(text.encode()).hexdigest() == file["sha256"], f"{file['path']} is another"


def test_every_file_taken_over_is_listed():
    folders = [settings.DBT / "macros/health_data_registry", settings.DBT / "packages"]
    there = {p.relative_to(settings.ROOT).as_posix() for f in folders for p in f.rglob("*.sql")}
    assert there == {file["path"] for source in LISTED for file in source["files"]}
