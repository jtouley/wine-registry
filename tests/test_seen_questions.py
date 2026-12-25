"""Sixty questions as people ask them, over an invented cellar and invented outside wines: see seen_questions.yaml."""

from __future__ import annotations

import json
import re
from datetime import datetime, time
from pathlib import Path

import duckdb
import pytest
import yaml

from wine_registry import contracts, settings, warehouse
from wine_registry.enrichment import corpora, embeddings
from wine_registry.ingest import cellar
from wine_registry.lake import Lake
from wine_registry.recs import config, reminders, shelf, similar
from wine_registry.recs.pairing import pair
from wine_registry.recs.reference import Limits

pytestmark = pytest.mark.dbt
SEEN = yaml.safe_load((Path(__file__).parent / "seen_questions.yaml").read_text())
A_SCORE = re.compile(r"\b(score|rating|points|out of (5|10|100)|\d+ ?%|\d/(5|10|100))\b", re.IGNORECASE)
# "Which wine did you love lately" and "what you like is not known" are no claims.
A_TASTE_NOBODY_STATED = re.compile(
    r"(?<!did )(?<!hat )\byou (like|love|enjoy|prefer)\b|\byour (taste|palate)"
)


def questions(kind):
    return pytest.mark.parametrize("q", SEEN[kind], ids=lambda q: re.sub(r"\W+", "-", q["ask"])[:50])


def outside(kind):
    """As many wines of a kind as there are makers, from three quarters to one and a half times the price around which they
    lie."""
    label = kind["place"]
    for i, maker in enumerate(SEEN["makers"]):
        name = " ".join(
            ["Maison", maker, "2013", f"{maker}berg", kind.get("title") or kind["variety"], f"({label})"]
        )
        price = round(kind["around"] * (0.75 + 0.75 * i / (len(SEEN["makers"]) - 1)))
        yield {
            "reference_id": f"winemag:{label}-{kind['variety']}-{i}",
            "corpus": "winemag",
            "title": name,
        } | {
            "producer": f"Maison {maker} {label}",
            "vintage": 2013,
            "variety": kind["variety"],
            "country": kind["country"],
            "appellation_label": label,
            "price_usd": price,
            "colour": kind["colour"],
        }


def stage_outside(lake, staged):
    columns = contracts.load("dim_reference_wines").columns
    kept = {c: columns[c] for c in settings.config("corpora")["staged_columns"]}
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t ({', '.join(f'{c} {t}' for c, t in kept.items())})")
    for row in (r for kind in SEEN["outside"] for r in outside(kind)):
        con.execute(
            f"INSERT INTO t ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", [*row.values()]
        )
    con.execute(f"COPY t TO {contracts.literal(str(staged / 'corpus.parquet'))} (FORMAT parquet)")


def fill(lake):
    """Put the cellar in the lake. The answer names each bottle by its key."""
    keys = {}
    for key, stated in SEEN["cellar"].items():
        wine = {k: v for k, v in stated.items() if k not in ("opened", "gone")}
        bottle = cellar.add_bottle(lake, purchase_date=SEEN["bought"], **wine)["bottle_id"]
        keys[bottle] = key
        if status := "opened" if "opened" in stated else stated.get("gone"):
            on = stated.get("opened") or SEEN["as_of"]
            cellar.log_tasting(lake, bottle, status, occurred_at=datetime.combine(on, time()))
    return keys


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    """The tables, and the key of each bottle. Without the text model: which wines are alike goes by how they are built."""

    def no_model(offline):
        raise FileNotFoundError("no model")

    root = tmp_path_factory.mktemp("seen") / "lake"
    root.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("WINE_REGISTRY_LAKE", str(root))
        patch.setenv("WINE_REGISTRY_AS_OF", SEEN["as_of"].isoformat())
        patch.setattr(corpora, "stage", stage_outside)
        patch.setattr(embeddings, "_snapshot", no_model)
        lake = Lake(root)
        keys = fill(lake)
        warehouse.build(lake)
        yield warehouse.connect(lake), keys


def keys_of(seen, bottles):
    return [seen[1][b["bottle_id"]] for b in bottles]


def those(names):
    """The bottles meant by keys and names of groups."""
    return {key for name in names for key in SEEN["groups"].get(name, [name])}


def text_of(answer):
    return json.dumps(answer, ensure_ascii=False, default=str)


def check_what_it_says(q, answer):
    said = text_of(answer)
    for pattern in q.get("says", []):
        assert re.search(pattern, said), pattern
    for pattern in q.get("silent", []):
        assert not re.search(pattern, said), pattern
    assert not A_SCORE.search(said) and not A_TASTE_NOBODY_STATED.search(said)


@questions("dishes")
def test_a_question_about_a_dish(seen, q):
    answer = pair(seen[0], q["ask"], limit=4)
    picks = keys_of(seen, answer["pairings"])
    never = those(["OLD", *([] if "is_dessert" in q else ["SWEET"]), *q.get("none", [])])
    assert picks and not never.intersection(picks)
    if "first" in q:
        assert picks[0] in those(q["first"])
    check_what_it_says(q, answer)


@questions("queue")
def test_a_question_about_what_to_open(seen, q):
    answer = reminders.with_queue(seen[0], limit=q["limit"], style=q.get("style"))
    now, over, unknown = (
        keys_of(seen, answer[group]) for group in ("queue", "past_their_window", "without_a_window")
    )
    assert "first" not in q or now[0] in q["first"]
    assert {*q.get("now", [])} <= {*now} and {*q.get("over", [])} <= {*over}
    assert {*q.get("unknown", [])} <= {*unknown}
    assert "only" not in q or {*now, *over, *unknown} <= those(q["only"])
    check_what_it_says(q, answer)


def test_a_question_about_bottles_without_a_year(seen):
    asked = [{seen[1][b["bottle_id"]] for b in r["bottles"]} for r in reminders.missing_vintages(seen[0])]
    assert sorted(asked, key=min) == [{key} for key in sorted(SEEN["no_year"]["about"])]


@questions("similar")
def test_a_question_about_wines_like_another(seen, q):
    con, keys = seen
    wines = dict(con.sql("SELECT bottle_id, wine_id FROM mart_cellar_current").fetchall())
    seed = next((wines[b] for b, key in keys.items() if key == q.get("like")), None)
    asked = Limits(max_price_usd=q.get("max_price_usd"), leave_out=tuple(q.get("leave_out", ())))
    words = None if seed or q.get("nothing") else q["ask"]
    answer = similar.recommend(con, seed_wine_id=seed, tasting_notes=words, asked=asked)
    found, each = answer["recommendations"], q.get("each", {})
    assert (len(found) == 0) if q.get("nothing") else (2 <= len(found) <= 5)
    for wine in found:
        assert "colour" not in each or wine["colour"] == each["colour"]
        assert wine["is_sparkling"] is each.get("is_sparkling", False)
        assert "places" not in each or any(p in wine["title"] for p in each["places"])
        assert not any(name in wine["title"] for name in each.get("not", []))
        most = each.get("max_price")
        assert most is None or wine["price_usd"] * config()["prices"]["winemag"]["factor"] <= most
    if "mostly" in q:
        assert sum(any(name in w["title"] for name in q["mostly"]) for w in found) >= 4
    check_what_it_says(q, answer)


@questions("shelves")
def test_a_question_about_a_shelf(seen, q):
    labels = [{"legibility": "clear", "grapes": []} | one for one in q["labels"]]
    answer = shelf.judge(seen[0], labels, asked=Limits(max_price_usd=q.get("max_price_usd")))
    verdicts = answer["verdicts"]
    assert answer["best_buy"] is None and answer["question"] or q.get("max_price_usd")
    assert len(verdicts) == q.get("count", len(labels))
    assert "last" not in q or q["last"] in verdicts[-1]["label"]
    assert all(v["verdict"] in ("UNSURE", "PASS") for v in verdicts)
    check_what_it_says(q, answer)
