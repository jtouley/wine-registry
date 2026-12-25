"""A cellar file: checked as a whole, loaded once, and completed after a run that was cut off."""

import json
import os
import subprocess
import sys
import threading
import time

import pytest

from wine_registry import contracts, settings
from wine_registry.ingest import cellar, seeds, wines
from wine_registry.lake import Lake

EXAMPLE = settings.ROOT / "seeds" / "example.yaml"


def written(lake):
    """Every file with lines: whatever is written adds one."""
    return [path for table in contracts.names("raw") for path in lake.files(table)]


def facts(lake, bottle_id):
    return wines.on_record(lake)[cellar.bottle_state(lake, bottle_id)["wine_id"]]


@pytest.fixture
def cellar_file(tmp_path):
    """Write a cellar file; an indented text becomes its content as it is."""
    numbers = iter(range(1000))

    def write(text):
        path = tmp_path / f"mine{next(numbers)}.yaml"
        path.write_text(text, encoding="utf-8")
        return path

    return write


def test_the_example_is_loaded_once_and_the_answer_says_what_happened(lake):
    first = cellar.seed(lake, EXAMPLE)
    assert (first["entries"], first["added"], first["already_there"]) == (3, 3, 0)
    assert len(set(first["bottle_ids"])) == 3 and first["messages"] == first["changed"] == []
    cellar.update_bottle(lake, first["bottle_ids"][0], storage_unit="basement_fridge_1")
    before = written(lake)
    again = cellar.seed(lake, EXAMPLE)
    assert (again["entries"], again["added"], again["already_there"]) == (3, 0, 3)
    assert again["bottle_ids"] == first["bottle_ids"] and again["changed"] == []
    assert again["messages"] == [
        "Here already, so not added again: example-weingut-erfunden-2019, example-bodega-inventada-2016,"
        " example-casa-fittizia."
    ]
    assert written(lake) == before
    assert cellar.bottle_state(lake, first["bottle_ids"][0])["storage_unit"] == "basement_fridge_1"


def test_a_file_can_be_looked_at_before_it_is_loaded(lake, cellar_file):
    path = cellar_file(
        "bottles:\n"
        "  - {key: one, wine: {producer: Maison Inventée, vintage: 2020, appellation_label: Chabliss, grapes: [Oops]},"
        " bottle: {storage_unit: walk_in_cellar, note: by the door}}\n"
        "  - {key: two, wine: {producer: Casa Fittizia, appellation_label: Barolo, grapes: [Nebbiolo]}}\n"
    )
    seen = cellar.seed(lake, path, check=True)
    assert not written(lake) and [b["key"] for b in seen["bottles"]] == ["one", "two"]
    one, two = seen["bottles"]
    assert one["name"] == "2020 Maison Inventée Chabliss Oops" and one["wine"]["vintage"] == 2020
    assert one["bottle"] == {"storage_unit": "walk_in_cellar", "note": "by the door"}, "only what was stated"
    assert one["look_at"] == ["Chabliss is no place on record", "Oops is no grape on record"]
    assert (
        two["look_at"] == ["no vintage, and not said to have none (is_nv, or no_year_on_label)"]
        and two["bottle"] == {}
    )
    assert cellar.seed(lake, path)["bottles"] == seen["bottles"]


def test_the_seed_states_what_the_file_does_and_nothing_else(lake):
    ids = cellar.seed(lake, EXAMPLE)["bottle_ids"]
    riesling, rioja, prosecco = (facts(lake, i) for i in ids)
    assert (riesling["acidity"], riesling["body"], riesling["peak_end"], riesling["soil"]) == (
        4,
        1.5,
        2034,
        "slate",
    )
    assert (rioja["importer"], rioja["vintage"], rioja["classification"]) == (
        "Example Imports",
        2016,
        "Reserva",
    )
    assert "vintage" not in prosecco and "is_nv" not in prosecco and "peak_end" not in rioja
    first, second, _ = (cellar.bottle_state(lake, i) for i in ids)
    assert (first["purchase_price_usd"], first["merchant"]) == (30, "The Example Shop")
    assert first["acquired_at"].startswith("2026-01-15")
    assert second["storage_unit"] is None and second["purchase_price_usd"] is None


# --- mistakes in the file -------------------------------------------------------------------------------------------

GOOD = "  - {key: one, wine: {producer: A}}\n"


@pytest.mark.parametrize(
    ("entry", "said"),
    [
        ("- {key: two, wine: {producer: B}, botle: {purchase_price_usd: 4}}", "botle is not known here"),
        ("- {key: two, wine: {producer: B}, quantity: 6}", "quantity .*stands for one bottle"),
        ("- {key: two, wine: {producer: B}, purchase_price_usd: 4}", "usd belongs under bottle"),
        ("- {key: two, wine: {producer: B, price: 3}}", "wine: price belongs under bottle"),
        ("- {key: two, wine: {producer: B}, bottle: {vintage: 2020}}", "bottle: vintage belongs under wine"),
        ("- {key: two, wine: {producer: B, shelf: top}}", "wine: shelf is not known"),
        ("- {key: two, wine: {producer: B, producer: C}}", r"producer is given twice, in lines 3 and 3"),
        ("- {key: two, wine: {vintage: 2020}}", "at least a producer"),
        ("- {key: two}", "at least a producer"),
        ("- {key: two, wine: B}", "wine must hold fields"),
        ("- {key: two, wine: {producer: B}, bottle: [cold]}", "bottle must hold fields"),
        ("- {key: two, wine: {producer: 1789}}", "producer must be a string"),
        ("- {key: two, wine: {producer: B, vintage: '2020'}}", "vintage must be a integer"),
        ("- {key: two, wine: {producer: B, vintage: 1.5}}", "vintage must be a integer"),
        ("- {key: two, wine: {producer: B, colour: blue}}", "colour must be one of"),
        ("- {key: two, wine: {producer: B, soil: slaet}}", "soil must be one of"),
        ("- {key: two, wine: {producer: B, serve_temp_max_c: 1200 °C}}", "at most 30"),
        ("- {key: two, wine: {producer: B, serve_temp_min_c: 14, serve_temp_max_c: 12}}", "no less than 14"),
        ("- {key: two, wine: {producer: B, peak_start: 2031, peak_end: 2030}}", "cannot start in 2031"),
        ("- {key: two, wine: {producer: B, vintage: 2020, peak_start: 2019}}", "before the vintage 2020"),
        ("- {key: two, wine: {producer: B, vintage: 2020, peak_end: 2019}}", "before the vintage 2020"),
        (
            "- {key: two, wine: {producer: B, vintage: 2020}, bottle: {purchase_date: 2019-05-01}}",
            "purchase_date is 2019-05-01, before the vintage",
        ),
        ("- {key: two, wine: {producer: B}, bottle: {storage_temp_c: 90}}", "90 °C or 90 °F"),
        (
            "- {key: two, wine: {producer: B}, bottle: {purchase_date: 2026-01-01 10:00:00}}",
            "purchase_date must be a date written YYYY-MM-DD, not datetime",
        ),
        ("- {key: two, wine: {producer: B}, bottle: {price: 1, purchase_price_usd: 1}}", "are the same"),
    ],
)
def test_a_mistake_is_named_with_its_entry_and_nothing_is_added(lake, cellar_file, entry, said):
    with pytest.raises(ValueError, match=rf"(?s)nothing was added.*line 3, entry 2 \(two\): .*{said}"):
        cellar.seed(lake, cellar_file(f"bottles:\n{GOOD}  {entry}\n"))
    assert not written(lake)


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("", "a list called bottles"),
        ("bottles:\n", "must be a list"),
        ("- {key: one}\n", "a list called bottles"),
        ("bottles:\n    key: one\n    wine: {producer: A}\n", "begins with a dash"),
        (f"bottles:\n{GOOD}bottles:\n  - {{key: two, wine: {{producer: B}}}}\n", "twice, in lines 1 and 3"),
        (f"botles: []\nbottles:\n{GOOD}", "botles: beside bottles"),
        (f"bottles:\n{GOOD}  - {{wine: {{producer: B}}}}\n", "line 3, entry 2: key must be a text"),
        (f"bottles:\n{GOOD}  - {{key: 7, wine: {{producer: B}}}}\n", r"entry 2 \(7\): key must be a text"),
        (f"bottles:\n{GOOD}  - two\n", "entry 2: it holds key and wine"),
        (f"bottles:\n{GOOD}{GOOD}", r"line 3, entry 2 \(one\): line 2, entry 1 has this key too"),
        ("bottles: [\n", "cannot be read as YAML"),
        (
            "bottles:\n  - key: one\n    wine: {producer: A}\n    key: two\n    wine: {producer: B}\n",
            "key is given twice, in lines 2 and 4; wine is given twice.*Does a dash lack",
        ),
    ],
)
def test_a_file_that_is_not_in_its_form_is_refused_whole(lake, cellar_file, text, said):
    with pytest.raises(ValueError, match=rf"(?s){said}"):
        cellar.seed(lake, cellar_file(text))
    assert not written(lake)


def test_every_mistake_is_named_at_once(cellar_file):
    text = "bottles:\n  - {key: one, wine: {vintage: 2020}}\n  - {key: two, wine: {producer: B}, x: 1}\n"
    with pytest.raises(ValueError) as refused:
        seeds.read(cellar_file(text))
    assert "entry 1 (one)" in str(refused.value) and "entry 2 (two)" in str(refused.value)


def test_what_several_entries_share_can_be_written_once(lake, cellar_file):
    text = (
        "bottles:\n"
        "  - {key: one, wine: &wine {producer: A, vintage: 2020}}\n"
        "  - {key: two, wine: *wine}\n"
        "  - {key: three, wine: {<<: *wine, vintage: 2021}}\n"
    )
    ids = cellar.seed(lake, cellar_file(text))["bottle_ids"]
    assert [facts(lake, i)["vintage"] for i in ids] == [2020, 2020, 2021]


def test_an_entry_that_contradicts_the_record_is_named_and_nothing_is_added(lake, cellar_file):
    cellar.add_bottle(lake, producer="A", vintage=2020, peak_end=2025)
    before = written(lake)
    text = f"bottles:\n{GOOD}  - {{key: two, wine: {{producer: A, vintage: 2020, peak_start: 2026}}}}\n"
    with pytest.raises(ValueError, match="two: The peak cannot start in 2026 and end in 2025"):
        cellar.seed(lake, cellar_file(text))
    assert written(lake) == before


# --- an entry that is here ------------------------------------------------------------------------------------------


def test_an_entry_changed_after_it_was_loaded_is_reported_and_changes_nothing(lake, cellar_file):
    text = (
        "bottles:\n  - {key: one, wine: {producer: A, peak_end: 2030}, bottle: {purchase_date: 2026-01-15}}\n"
    )
    cellar.seed(lake, cellar_file(text))
    before = written(lake)
    changed = text.replace("2030", "2031, oak_level: 0").replace("2026-01-15", "2026-01-16")
    again = cellar.seed(lake, cellar_file(changed))
    [said, _] = again["messages"]
    assert again["changed"] == ["one"] and again["already_there"] == 1 and written(lake) == before
    assert said.startswith("one: ") and "peak_end is 2031 in the file and 2030 on record" in said
    assert "oak_level is 0 in the file and None on record" in said and "2026-01-16" in said
    assert f"wine-registry correct {again['bottle_ids'][0]} " in said


def test_a_correction_made_in_the_cellar_is_no_change_of_the_file(lake, cellar_file):
    path = cellar_file("bottles:\n  - {key: one, wine: {producer: A, grapes: [Merlot]}}\n")
    [bottle_id] = cellar.seed(lake, path)["bottle_ids"]
    cellar.update_bottle(lake, bottle_id, producer="Domaine Aa", price=3)
    assert cellar.seed(lake, path)["changed"] == []


def test_an_entry_that_changes_a_wine_on_record_or_may_be_here_already_says_so(lake, cellar_file):
    here = cellar.add_bottle(lake, producer="A", vintage=2020)["bottle_id"]
    text = (
        "bottles:\n"
        "  - {key: one, wine: {producer: A, vintage: 2020, peak_start: 2024, peak_end: 2030}}\n"
        "  - {key: two, wine: {producer: A, vintage: 2020, peak_end: 2035}}\n"
    )
    said = cellar.seed(lake, cellar_file(text))["messages"]
    assert [m for m in said if m.startswith("one: ") and here in m]
    assert [m for m in said if m.startswith("two: ") and "peak_end was 2030 and is now 2035" in m]


# --- cut off, and two at once ---------------------------------------------------------------------------------------

STOP_AT_EVERY_WRITE = """
import json, os, sys
from pathlib import Path
from wine_registry.ingest import cellar, wines
from wine_registry.lake import Lake

root, file = Path(sys.argv[1]), Path(sys.argv[2])
WRITES = {"os.rename", "os.remove", "os.mkdir"}

def child(work):
    pid = os.fork()
    if pid == 0:
        work()
        os._exit(0)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])

def cut_off_at(n, lake):
    count = 0
    def watch(event, args):
        nonlocal count
        writes = event in WRITES or (event == "open" and isinstance(args[2], int) and args[2] & 3)
        if writes and str(root) in str(args[0]):
            count += 1
            if count == n:
                os._exit(9)  # as when the power goes: nothing is tidied up
    sys.addaudithook(watch)
    cellar.seed(lake, file)

def look(lake, out):
    answer = cellar.seed(lake, file) if out.name != "whole" else {}
    tables = {t: wines.latest(lake, t) for t in ("raw_wine_records", "raw_bottle_events")}
    for rows in tables.values():
        for row in rows.values():
            del row["recorded_at"], row["occurred_at" if "occurred_at" in row else "source"]
    count = len(list(lake.rows("raw_wine_records")))
    out.write_text(json.dumps({"tables": tables, "lines": count, "answer": answer}))

def run(n):
    lake, out = Lake(root / str(n)), root / (f"{n}.json" if n else "whole")
    ended = child(lambda: cut_off_at(n, lake))
    assert child(lambda: look(lake, out)) == 0
    return ended, json.loads(out.read_text())

_, whole = run(0)
stops, n = [], 1
while True:
    ended, then = run(n)
    if ended == 0:
        break
    assert ended == 9
    stops.append([then["tables"] == whole["tables"], then["lines"], then["answer"]["added"]])
    n += 1
print(json.dumps(stops))
"""


def test_a_run_stopped_at_any_write_is_completed_by_the_next(tmp_path):
    """The names of the wines are the ones a second run used to blank."""
    done = subprocess.run(  # noqa: S603 - this Python, invented input
        [sys.executable, "-c", STOP_AT_EVERY_WRITE, str(tmp_path), str(EXAMPLE)],
        capture_output=True,
        text=True,
        timeout=180,
        env=os.environ | {"OPENBLAS_NUM_THREADS": "1"},  # few threads in a process that is forked
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    stops = json.loads(done.stdout)
    assert len(stops) >= 6  # at least: aside, under its name and tidied up, for the wines and for the bottles
    assert all(same_tables and wine_lines == 3 for same_tables, wine_lines, _ in stops)
    assert {added for _, _, added in stops} == {0, 3}, "stopped before the bottles were written, and after"


def test_two_runs_at_once_add_the_bottles_once(lake, monkeypatch):
    append = Lake.append

    def slowly(self, table, rows):
        if table == "raw_bottle_events":
            time.sleep(0.2)  # the other run is now in the middle of its own
        return append(self, table, rows)

    monkeypatch.setattr(Lake, "append", slowly)
    answers = []
    runs = [threading.Thread(target=lambda: answers.append(cellar.seed(lake, EXAMPLE))) for _ in range(2)]
    for run in runs:
        run.start()
    for run in runs:
        run.join()
    assert sorted(a["added"] for a in answers) == [0, 3]
    assert [len(list(lake.rows(t))) for t in ("raw_wine_records", "raw_bottle_events")] == [3, 3]
    assert all(facts(lake, b)["producer"] for b in answers[0]["bottle_ids"])
