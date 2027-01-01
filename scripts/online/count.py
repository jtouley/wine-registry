"""Counts of the dataset, only reading. `count.py save FILE` before a change, `count.py check FILE` after it."""

import json
import sys
import tempfile
from pathlib import Path

import duckdb
from huggingface_hub import HfApi

api = HfApi()
d = api.whoami()["name"] + "/wine-registry-data"
info = api.repo_info(d, repo_type="dataset")
assert info.private, "the dataset is not private"
files = {
    f.path: f.blob_id
    for f in api.list_repo_tree(d, repo_type="dataset", revision=info.sha, recursive=True)
    if hasattr(f, "size")
}
with tempfile.TemporaryDirectory() as tmp:

    def get(n):
        return api.hf_hub_download(d, n, repo_type="dataset", revision=info.sha, local_dir=tmp)

    m = json.loads(Path(get("manifest.json")).read_text())
    t = {
        n: get(f"warehouse/{n}.parquet")
        for n in (
            "fct_cellar_inventory",
            "mart_cellar_current",
            "mart_drink_now",
            "mart_on_order",
            "fct_tasting_notes",
            "fct_taste_aspects",
            "dim_wines",
        )
    }

    def q(s):
        return duckdb.sql(s).fetchall()

    n = {k: q(f"SELECT count(*) FROM '{v}'")[0][0] for k, v in t.items()}
    n["status"] = dict(
        q(
            f"SELECT status, count(*) FROM '{t['fct_cellar_inventory']}' WHERE is_current GROUP BY 1 ORDER BY 1"
        )
    )
    n["orders"] = q(f"SELECT count(DISTINCT order_id) FROM '{t['fct_cellar_inventory']}'")[0][0]
    if "warehouse/mart_review_words.parquet" in files:
        n["review_words"] = q(f"SELECT count(*) FROM '{get('warehouse/mart_review_words.parquet')}'")[0][0]
    cannot = 0
    for name in files:
        if name.startswith(("raw/bottle_events/", "raw/taste_readings/")) and name.endswith(".jsonl"):
            with Path(get(name)).open() as rows:
                for line in rows:
                    row = json.loads(line)
                    cannot += (
                        row.get("event_type") in ("corked", "flawed_other")
                        or row.get("name_is") == "understood"
                    )
lines = {k: v for k, v in files.items() if k.startswith(("raw/", "blobs/"))}
in_no_table = sorted(k for k in lines if k.endswith(".jsonl") and k not in m["raw_files"])
now = {
    "commit": info.sha,
    "definitions": m["definitions_sha256"][:12],
    "tables": len(m["tables"]),
    "counts": n,
    "lines": lines,
}
print(
    "dataset",
    info.sha[:12],
    "| definitions",
    now["definitions"],
    "|",
    now["tables"],
    "tables | files of lines and photos",
    len(lines),
    "| lines in no table",
    len(in_no_table),
)
print("lines that 16e4651 cannot read (more than 0: going back breaks it):", cannot)
print("sources", {k: v for k, v in m["sources"].items() if v})
print("counts", n)
if sys.argv[1] == "save":
    Path(sys.argv[2]).write_text(json.dumps(now))
else:
    was = json.loads(Path(sys.argv[2]).read_text())
    gone = [k for k, v in was["lines"].items() if lines.get(k) != v]
    print(
        "earlier lines and photos gone or changed:", len(gone), "| new:", len(set(lines) - set(was["lines"]))
    )
    print(
        "counts that differ:", {k: (v, n.get(k)) for k, v in was["counts"].items() if n.get(k) != v} or "none"
    )
