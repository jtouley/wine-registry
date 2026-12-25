"""What is on record is worked out twice: in Python, for the tools that write, and in SQL, for the tables. Both are
compared here on a lake that random calls have written, the same ones in every run."""

import hashlib
import io
import random
import uuid
from collections import Counter
from datetime import datetime, timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings, warehouse
from wine_registry.enrichment import openfoodfacts
from wine_registry.ingest import cellar, corrections, mistakes, orders, undo, wines
from wine_registry.ingest.labels import ANOTHER, INSTEAD

NOBODY = "a bottle that nobody has"
PRODUCERS = ("Weingut Beispiel", "Weingut Beispiel und Söhne", "Bodega Ejemplo", "Domaine Fictif")
PURPOSES = ("cellar", "cellar", "cellar", "drinking", "elsewhere", "past", "looking", "ordered", None)
COLOURS = ("red", "blue", "green", "black", "white", "teal")


def stated(r, producers):
    said = {
        "producer": r.choice(producers),
        "cuvee": r.choice(["Steiler Hang", "Les Hauts Murs", None, None]),
        "appellation_label": r.choice(["Rioja", "Barolo", "Chablis"]),
        "vintage": r.choice([2015, 2019, 2020, None]),
        "colour": r.choice(["white", "red", None]),
    }
    if said["vintage"] is None:
        said["is_nv"] = r.choice([True, None, None])
    return {k: v for k, v in said.items() if v is not None}


def picture(colour):
    file = io.BytesIO()
    Image.new("RGB", (30, 40), colour).save(file, "PNG")
    return file.getvalue()


def send_a_photo(lake, r):
    """And then once more without a word, which must change nothing."""
    bottles, count = [*cellar.bottles(lake)], r.choice([1, 1, 2, 3])
    labels = [{"legibility": "clear"} | stated(r, (*PRODUCERS, None)) for _ in range(count)]
    photo = picture(r.choice(COLOURS))
    sha256 = hashlib.sha256(photo).hexdigest()
    before = wines.latest(lake, "raw_bottle_photos").get(sha256)
    if before and r.random() < 0.9:
        labels = before["extracted_json"]["labels"]
    numbers = range(1, len(labels) + 1)
    meant = [ANOTHER] * 5 + [INSTEAD] + r.sample(bottles, min(len(bottles), 2))
    answers = {n: r.choice(meant) for n in numbers if r.random() < 0.4}
    by_label = {str(n): r.choice(PURPOSES[:-1]) for n in numbers if r.random() < 0.2}
    said = {"purpose": r.choice(PURPOSES), "purpose_by_label": by_label, "answers": answers}
    if said["purpose"] in ("drinking", "elsewhere", "past"):
        over = said["purpose"] == "drinking" and r.random() < 0.5
        said["tasting"] = {"score": r.choice([None, 7, 9])} | ({"finished": True} if over else {})
    role = before["photo_role"] if before else "haul_group"
    done = cellar.ingest_photo(lake, photo, role, reading={"labels": labels, "unread_bottles": 0}, **said)
    if sha256 in wines.latest(lake, "raw_bottle_photos"):
        written = every_line(lake)
        again = cellar.ingest_photo(lake, photo, role, purpose=None)
        assert every_line(lake) == written, "the photo alone changed something"
        done = {"labels": done.get("labels", []) + again.get("labels", [])}
    return [label["result"] for label in done.get("labels", [])]


def something_about_a_bottle(lake, r):
    bottle = r.choice([*cellar.bottles(lake)] or [NOBODY])
    kind = r.choice(["opened", "consumed", "gifted", "flawed_premox"])
    change = r.choice([{"storage_unit": "kitchen_fridge"}, {"vintage": 2016}, {"no_year_on_label": True}])
    calls = {
        "log": lambda: cellar.log_tasting(lake, bottle, kind, score=r.choice([None, 8])),
        "update": lambda: cellar.update_bottle(lake, bottle, **change),
        "another wine": lambda: cellar.move_to_wine(lake, bottle, **stated(r, PRODUCERS)),
        "take back": lambda: mistakes.take_back_bottle(lake, bottle, confirmed=True),
    }
    calls[name := r.choice([*calls])]()
    return [name]


def something_taken_back(lake, r):
    """A bottle or a tasting goes, or one that was taken back returns."""
    events = wines.latest(lake, "raw_bottle_events").values()
    gone = [e["bottle_id"] for e in events if e["event_type"] == "entered_by_mistake"]
    notes = [*wines.latest(lake, "raw_tasting_notes").values()]
    if gone and r.random() < 0.5:
        mistakes.bring_back_bottle(lake, r.choice(gone))
        return ["bottle brought back"]
    if notes and (note := r.choice(notes))["taken_back"]:
        mistakes.bring_back_tasting(lake, note["note_id"])
        return ["tasting brought back"]
    if notes:
        mistakes.take_back_tasting(lake, note["note_id"], confirmed=True)
        return ["tasting taken back"]
    return []


def something_corrected(lake, r):
    """An event of a bottle gets another day, outcome or bottle, or never happened."""
    bottles, events = cellar.bottles(lake), [*wines.latest(lake, "raw_bottle_events").values()]
    drunk = [b for b, state in bottles.items() if state["status"] != "in_cellar"]
    one, other = r.choice(drunk or [NOBODY]), r.choice([*bottles] or [NOBODY])
    logged = [e["event_id"] for e in events if e["event_type"] not in ("acquired", "entered_by_mistake")]
    event = r.choice(logged or [NOBODY])
    said = r.choice(
        [{"status": r.choice(["opened", "flawed_premox"])}, {"bottle_id": other}, {"never_happened": True}]
    )
    calls = {
        "tasting moved": lambda: corrections.move_tasting(lake, one, other),
        "event corrected": lambda: corrections.correct_event(lake, event, **said),
    }
    calls[name := r.choice([*calls])]()
    return [name]


def what_is_on_record(lake):
    notes = wines.latest(lake, "raw_tasting_notes").items()
    states = {b: {k: v for k, v in s.items() if "recorded" not in k} for b, s in cellar.bottles(lake).items()}
    facts = wines.on_record(lake)
    return (
        states,
        {n: note["note_text"] for n, note in notes if not note["taken_back"]},
        {s["wine_id"]: facts.get(s["wine_id"]) for s in states.values()},
    )


def a_change_undone(lake, r):
    """Mostly the last one, and then sometimes brought back by undoing that."""
    before, starts = what_is_on_record(lake), []
    for at in sorted(line["recorded_at"] for table in undo.TABLES for line in lake.rows(table)):
        if not starts or datetime.fromisoformat(at) - datetime.fromisoformat(starts[-1]) > timedelta(
            minutes=1
        ):
            starts.append(at)
    if not starts:
        return []
    undo.take_back(lake, r.choice([None, None, r.choice(starts)]), confirmed=True)
    if r.random() < 0.5:
        undo.take_back(lake, confirmed=True)
        assert what_is_on_record(lake) == before, "undone and brought back, it is not what it was"
        return ["undone and brought back"]
    return ["undone"]


def something_new(lake, r):
    wine = stated(r, PRODUCERS)
    calls = {
        "add": lambda: cellar.add_bottle(lake, **wine, storage_unit="basement_fridge_1"),
        "add, no place": lambda: cellar.add_bottle(lake, **wine),
        "past": lambda: cellar.add_past_wines(lake, [wine]),
        "drunk elsewhere": lambda: cellar.log_drunk_elsewhere(lake, **wine, score=r.choice([None, 8])),
    }
    calls[name := r.choice([*calls])]()
    return [name]


def something_on_order(lake, r):
    """An order, what became of one, or a step of it that was a mistake."""
    many, held = r.choice([None, 1, 2]), cellar.bottles(lake)
    ordered = [b for b in held.values() if b["order_id"]]
    one = r.choice(ordered or [{"order_id": NOBODY, "bottle_id": NOBODY, "status": None}])
    told = {"order_id": one["order_id"], "bottles": many}
    came = r.choice([{}, {"instead": {"vintage": 2018}}, {"broken": 1}, {"storage_unit": "kitchen_fridge"}])
    steps = {"on_order": "ordered", "in_cellar": "acquired"}
    step = steps.get(one["status"], one["status"])
    wine = stated(r, PRODUCERS) | {"bottles": r.randint(1, 4), "price": 9}

    def more(call, *what, **said):
        """Often they say that it is more than what is on record."""
        known = call(lake, *what, **said).get("on_record")
        if known and r.random() < 0.7:
            call(lake, *what, **said, besides=known)

    calls = {
        "ordered": lambda: more(orders.add_order, [wine], shipping=10),
        "arrived": lambda: more(orders.record_arrival, **told, **came),
        "arrived too": lambda: more(orders.record_arrival, **told),
        "cancelled": lambda: more(orders.cancel_order, **told),
        "step taken back": lambda: orders.take_back(lake, [one["bottle_id"]], step, confirmed=True),
    }
    calls[name := r.choice([*calls])]()
    return [name]


def every_line(lake):
    return {table: [*lake.rows(table)] for table in contracts.names("raw") if table.startswith("raw_")}


CALLS = (
    *[send_a_photo] * 4,
    *[something_about_a_bottle] * 2,
    something_taken_back,
    something_new,
    *[something_on_order] * 2,
)
LATER = (send_a_photo, *[something_about_a_bottle, something_corrected] * 2)  # when there is more to correct


def any_call(r, so_far):
    """Events are corrected, and then whole changes undone, once enough is on record for that."""
    if so_far < 180:
        return r.choice(CALLS)
    return r.choice(LATER) if so_far < 220 or r.random() < 0.5 else a_change_undone


@pytest.fixture
def a_random_cellar(lake, monkeypatch):
    """A lake that random calls have written, and how often each of them did what. The clock and the ids are of the
    test too, so that every run writes the same."""
    r, now, did = random.Random(8), [datetime(2026, 5, 1)], Counter()

    def ticking():
        now[0] += timedelta(minutes=7)
        return now[0]

    with monkeypatch.context() as patch:
        patch.setattr(settings, "utcnow", ticking)
        patch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=r.getrandbits(128), version=4))
        patch.setattr(openfoodfacts, "lookup", lambda code: None)
        for so_far in range(245):
            written = every_line(lake)
            try:
                did.update(any_call(r, so_far)(lake, r))
            except ValueError:
                did["refused"] += 1
                assert every_line(lake) == written, "a call that was refused wrote something"
    return lake, did


@pytest.mark.dbt
def test_what_is_on_record_is_the_same_in_python_and_in_sql(a_random_cellar, no_text_model):
    lake, did = a_random_cellar
    kinds = {"new_bottle", "bottle_here", "drunk", "looked_at", "question", "taken_back", "refused"}
    undone = {"bottle brought back", "tasting taken back", "undone", "undone and brought back"}
    assert kinds | {"another wine", *undone} <= did.keys()
    assert {"event corrected", "tasting moved"} <= did.keys()
    assert {"ordered", "arrived", "cancelled", "step taken back"} <= did.keys()
    assert {"in_cellar", "opened", "consumed", "flawed_premox", "on_order", "cancelled"} <= {
        bottle["status"] for bottle in cellar.bottles(lake).values()
    }
    warehouse.build(lake)
    with warehouse.connect(lake) as con:

        def table(name, *columns):
            return con.sql(f"SELECT {', '.join(columns)} FROM {name}").fetchall()

        state = ("bottle_id", "wine_id", "status", "storage_unit", "rack_slot")
        in_sql = table("(FROM fct_cellar_inventory WHERE is_current)", *state)
        awaited = table("mart_on_order", "bottle_id")
        noted = table("fct_tasting_notes", "note_id", "wine_id")
        known = table("dim_wines", "wine_id", "producer", "cuvee", "vintage", "is_nv", "vintage_status")
    bottles, facts = cellar.bottles(lake), wines.on_record(lake)
    assert sorted(in_sql, key=str) == sorted(
        ((b, *map(s.get, state[1:])) for b, s in bottles.items()), key=str
    )
    assert {b for (b,) in awaited} == {b for b, s in bottles.items() if s["status"] == "on_order"}
    notes = [n for n in wines.latest(lake, "raw_tasting_notes").values() if not n["taken_back"]]
    of_wine = {
        n["note_id"]: bottles[n["bottle_id"]]["wine_id"] if n["bottle_id"] else n["wine_id"] for n in notes
    }
    assert dict(noted) == of_wine
    # Its history also names a wine that a bottle was thought to be.
    events = wines.latest(lake, "raw_bottle_events").values()
    thought = {e["wine_id"] for e in events if e["bottle_id"] in bottles} - {None}
    assert {row[0] for row in known} == thought | {*of_wine.values()}
    for wine, producer, cuvee, vintage, is_nv, status in known:
        said = facts.get(wine, {})
        year = "stated" if said.get("vintage") else "non_vintage" if said.get("is_nv") else None
        year = year or ("not_on_label" if said.get("no_year_on_label") else "unknown")
        assert (producer, cuvee, vintage) == (said.get("producer"), said.get("cuvee"), said.get("vintage"))
        assert (is_nv, status) == (bool(said.get("is_nv")), year)
