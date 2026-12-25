"""A photo that comes again changes nothing by itself: what follows is what is on record for a label, and what the person
says of it now."""

import json
import shutil

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.ingest import cellar, mistakes, wines
from wine_registry.ingest.labels import ANOTHER, INSTEAD
from wine_registry.lake import Lake

OTHER = {"producer": "Quinta Fictícia", "vintage": 2021}
RIDGE = {"producer": "Azienda Finta", "cuvee": "Il Crinale", "vintage": 2019}
NEWS = ("cellar", "drinking", "past", "elsewhere", "looking")

# On record for the second label of a photo, and what each word on it leads to now. With a "+" something is recorded.
TABLE = """
on record        | nothing       | cellar       | drinking      | past          | elsewhere     | looking
bottle here      | bottle_here   | bottle_here  | question      | question      | question      | bottle_here
bottle opened    | bottle_here   | bottle_here  | bottle_here   | question      | question      | bottle_here
bottle gone      | already_gone  | already_gone | question      | already_gone  | question      | already_gone
had once         | already_drunk | question     | question      | already_drunk | question      | already_drunk
drunk elsewhere  | already_drunk | question     | question      | question      | already_drunk | already_drunk
drunk at home    | already_drunk | question     | already_drunk | already_drunk | question      | already_drunk
looked at        | looked_at     | +new_bottle  | +drunk        | +drunk        | +drunk        | looked_at
bottle undone    | taken_back    | question     | +drunk        | +drunk        | +drunk        | looked_at
elsewhere undone | taken_back    | +new_bottle  | +drunk        | +drunk        | question      | looked_at
past undone      | taken_back    | +new_bottle  | +drunk        | question      | +drunk        | looked_at
"""
ROWS = {cells[0]: cells[1:] for cells in ([c.strip() for c in r.split("|")] for r in TABLE.split("\n")[2:-1])}
SAID = {
    "had once": "past",
    "drunk elsewhere": "elsewhere",
    "drunk at home": "drinking",
    "looked at": "looking",
}


def send(lake, photo, *labels, role="haul_group", purpose=None, second=None, **said):
    reading = {"labels": [{"legibility": "clear"} | label for label in labels], "unread_bottles": 0}
    said |= {"purpose_by_label": {2: second}} if second else {}
    return cellar.ingest_photo(lake, photo, role, purpose=purpose, reading=reading, **said)


def of(answer, number=2):
    return next(label for label in answer["labels"] if label["label"] == number)


def kept(lake):
    """What counts, without what was said of a label: the bottles by their status, and the notes."""
    notes = [n for n in wines.latest(lake, "raw_tasting_notes").values() if not n["taken_back"]]
    return {b: s["status"] for b, s in cellar.bottles(lake).items()}, len(notes)


def lines(lake):
    return [len(list(lake.rows(table))) for table in contracts.names("raw")]


def set_up(lake, photo, row):
    """Two labels: the first is a bottle to keep, the second is what the row says."""
    undone = {"elsewhere undone": "elsewhere", "past undone": "past"}
    entry = of(send(lake, photo, OTHER, RIDGE, purpose="cellar", second=(SAID | undone).get(row)))
    if row in ("bottle opened", "bottle gone"):
        cellar.log_tasting(lake, entry["bottle_id"], "opened" if row == "bottle opened" else "consumed")
    if row == "bottle undone":
        mistakes.take_back_bottle(lake, entry["bottle_id"], confirmed=True)
    if row in undone:
        [note] = lake.rows("raw_tasting_notes")
        mistakes.take_back_tasting(lake, note["note_id"], confirmed=True)


@pytest.mark.parametrize("row", ROWS)
def test_what_a_photo_leads_to_when_it_comes_again(lake, photo, tmp_path, row):
    set_up(lake, photo, row)
    before, written = kept(lake), lines(lake)
    expected = dict(zip(("nothing", *NEWS), ROWS[row], strict=True))
    for said in ({}, {"purpose": "cellar"}, {"purpose": "past"}):
        answer = send(lake, photo, OTHER, RIDGE, **said)
        assert of(answer)["result"] == expected["nothing"] and of(answer, 1)["result"] == "bottle_here"
        assert lines(lake) == written, "nothing new was said of a label"
    for word in NEWS:
        copy = Lake(shutil.copytree(lake.root, tmp_path / word))
        answer = send(copy, photo, OTHER, RIDGE, purpose="cellar", second=word)
        assert of(answer)["result"] == expected[word].lstrip("+"), word
        assert (kept(copy) != before) == expected[word].startswith("+"), word
        json.dumps(answer, default=str)
        if expected[word] == "question":
            [entry] = answer["open_labels"]
            assert entry["label"] == 2 and (entry["on_record"] or "undone" in row)
            assert "Ask w" in " ".join(answer["messages"]) and lines(copy) == written
        elif expected[word].startswith("+"):
            after = kept(copy)
            again = send(copy, photo, OTHER, RIDGE, purpose="cellar", second=word)
            assert kept(copy) == after and not again["recorded"], "said twice, recorded once"


@pytest.mark.parametrize(
    ("row", "word", "answer", "left"),
    [
        # What is on record for the label afterwards: its bottle, and the number of tastings.
        ("bottle here", "drinking", "it", ("opened", 0)),
        ("bottle here", "past", "it", ("consumed", 0)),
        ("bottle here", "elsewhere", ANOTHER, ("in_cellar", 1)),
        ("bottle here", "elsewhere", INSTEAD, (None, 1)),
        ("bottle opened", "past", INSTEAD, (None, 1)),
        ("bottle gone", "elsewhere", ANOTHER, ("consumed", 1)),
        ("had once", "cellar", ANOTHER, ("in_cellar", 1)),
        ("had once", "cellar", INSTEAD, ("in_cellar", 0)),
        ("drunk elsewhere", "past", INSTEAD, (None, 1)),
        ("drunk elsewhere", "past", ANOTHER, (None, 2)),
        ("bottle undone", "cellar", ANOTHER, ("in_cellar", 0)),
        ("elsewhere undone", "elsewhere", ANOTHER, (None, 1)),
    ],
)
def test_the_answer_to_what_is_asked_then(lake, photo, row, word, answer, left):
    set_up(lake, photo, row)
    first = of(send(lake, photo, OTHER, RIDGE), 1)["bottle_id"]
    asked = send(lake, photo, OTHER, RIDGE, purpose="cellar", second=word)
    [entry] = asked["open_labels"]
    said = {"answers": {2: entry["on_record"][0]["bottle_id"] if answer == "it" else answer}, "second": word}
    before = lines(lake)
    done = send(lake, photo, OTHER, RIDGE, purpose="cellar", **said)
    assert done["recorded"] and all(new >= old for new, old in zip(lines(lake), before, strict=True))
    bottles, notes = kept(lake)
    assert (next((status for b, status in bottles.items() if b != first), None), notes) == left
    after = lines(lake)
    try:
        send(lake, photo, OTHER, RIDGE, purpose="cellar", **said)
    except ValueError as e:
        assert "on record already" in str(e)
    assert lines(lake) == after, "the same answer once more"


def test_of_a_photo_of_one_bottle_what_is_said_is_said_of_that_bottle(lake, photo):
    def sent(purpose, **said):
        return send(lake, photo, RIDGE, role="front_label", purpose=purpose, **said)

    sent("past", tasting={"notes": "Salty."})
    assert of(sent(None), 1)["result"] == "already_drunk" and cellar.bottles(lake) == {}
    asked = sent("cellar", storage_unit="walk_in_cellar")
    assert "is on record as drunk (note" in " ".join(asked["messages"]) and cellar.bottles(lake) == {}
    [bottle_id] = sent("cellar", answers={1: ANOTHER}, storage_unit="walk_in_cellar")["bottle_ids"]
    assert cellar.bottle_state(lake, bottle_id)["storage_unit"] == "walk_in_cellar" and kept(lake)[1] == 1
    with pytest.raises(ValueError, match="on record already, as bottle"):
        sent("cellar", answers={1: ANOTHER})
    with pytest.raises(ValueError, match="was drunk elsewhere"):
        sent("elsewhere", answers={1: bottle_id})


def test_a_back_label_of_a_past_wine_stays_with_it(lake, photo, tmp_path):
    """It is not of the bottle that comes later, and does not finish that one when it is sent again."""
    back = {"source": photo, "role": "back_label"}
    send(lake, back["source"], RIDGE, role=back["role"], purpose="past")
    Image.new("RGB", (30, 40), "white").save(tmp_path / "front.png")
    [new] = send(lake, tmp_path / "front.png", RIDGE, role="front_label", purpose="cellar")["bottle_ids"]
    again = send(lake, back["source"], RIDGE, role=back["role"], purpose="past")
    assert of(again, 1)["result"] == "already_drunk" and kept(lake) == ({new: "in_cellar"}, 1)
    named = send(lake, back["source"], RIDGE, role=back["role"], bottle_id=new)
    assert "on record as drunk (note" in " ".join(named["messages"]), (
        "it is linked, and what else it led to is said"
    )
    assert named["bottle_ids"] == [new] and kept(lake) == ({new: "in_cellar"}, 1)


def test_two_labels_of_one_wine_are_two(lake, photo):
    """One is being drunk, the other is to keep."""
    first = send(lake, photo, RIDGE, RIDGE, purpose="cellar", purpose_by_label={1: "elsewhere"})
    assert [label["result"] for label in first["labels"]] == ["drunk", "new_bottle"]
    assert not send(lake, photo, RIDGE, RIDGE)["recorded"] and kept(lake)[1] == 1


def test_a_bottle_that_was_here_before_its_photo_only_loses_the_photo(lake, photo):
    bottle_id = cellar.add_bottle(lake, **RIDGE, price=30)["bottle_id"]
    asked = send(lake, photo, RIDGE, role="front_label", purpose="cellar")
    assert [c["bottle_id"] for c in asked["open_labels"][0]["candidates"]] == [bottle_id], "is it this one?"
    send(lake, photo, RIDGE, role="front_label", purpose="cellar", answers={1: bottle_id})
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] and len(cellar.bottles(lake)) == 1
    done = send(lake, photo, RIDGE, role="front_label", purpose="elsewhere", answers={1: INSTEAD})
    assert "no longer linked" in " ".join(done["messages"]) and done["bottle_ids"] == []
    state = cellar.bottle_state(lake, bottle_id)
    assert (state["photo_sha256"], state["purchase_price_usd"]) == (None, 30) and kept(lake)[1] == 1


@pytest.mark.parametrize("nothing", [None, "", False, 0, []])
def test_what_nobody_said_is_no_purpose_and_nothing_is_stored(lake, photo, nothing):
    answer = send(lake, photo, RIDGE, role="front_label", purpose=nothing)
    assert answer["question"]["text"] and lines(lake) == [0] * len(lines(lake))
    assert cellar.ingest_photos(lake, [{"source": photo, "role": "front_label"}] * 3, purpose=nothing)[
        "question"
    ]
    assert lines(lake) == [0] * len(lines(lake)) and not (lake.root / "blobs").exists()


def test_what_is_said_of_one_label_is_kept_and_the_other_is_asked_about(lake, photo):
    answer = send(lake, photo, OTHER, RIDGE, second="past")
    assert [label["result"] for label in answer["labels"]] == ["not_said", "drunk"]
    assert [label["label"] for label in answer["question"]["labels"]] == [1]
    assert "purpose_by_label" in answer["messages"][0]
    done = send(lake, photo, OTHER, RIDGE, purpose="cellar")
    assert [label["result"] for label in done["labels"]] == ["new_bottle", "already_drunk"]


def test_an_open_label_keeps_what_was_said_of_it(lake, photo):
    """The answer comes without what was said before, as the message asks for it."""
    first, second = (cellar.add_bottle(lake, **RIDGE)["bottle_id"] for _ in range(2))
    asked = send(lake, photo, OTHER, RIDGE, purpose="cellar", second="drinking")
    assert [entry["label"] for entry in asked["open_labels"]] == [2]
    send(lake, photo, OTHER, RIDGE, purpose="cellar", answers={2: second})
    assert (kept(lake)[0][first], kept(lake)[0][second]) == ("in_cellar", "opened")


@pytest.mark.parametrize("role", ["order", "bill", "mail"])
def test_a_picture_that_can_show_an_address_is_not_taken(lake, photo, role):
    for purpose in (None, "cellar"):
        with pytest.raises(ValueError, match="nothing was stored"):
            send(lake, photo, RIDGE, role=role, purpose=purpose)
    with pytest.raises(ValueError, match="nothing was stored"):
        cellar.store_photo(lake, photo, role)
    assert lines(lake) == [0] * len(lines(lake)) and not (lake.root / "blobs").exists()


def test_a_photo_that_is_read_again_does_not_lead_to_its_tasting_twice(lake, photo):
    wrong = RIDGE | {"producer": "Cantina Sbagliata"}
    send(lake, photo, OTHER, wrong, purpose="cellar", second="past")
    [note] = lake.rows("raw_tasting_notes")

    def again(*labels, **said):
        return send(lake, photo, *labels, purpose="cellar", replace_reading=True, **said)

    first = kept(lake)[0]
    [here] = first
    asked = again(RIDGE, OTHER, purpose_by_label={1: "past"}, answers={2: here})
    [entry] = asked["open_labels"]
    assert (entry["label"], entry["on_record"][0]["note_id"]) == (1, note["note_id"])
    done = again(RIDGE, OTHER, purpose_by_label={1: "past"}, answers={1: INSTEAD})
    assert of(done, 1)["result"] == "drunk" and kept(lake) == (first, 1)
    assert of(again(OTHER, RIDGE), 2)["result"] == "already_drunk", "a label that names the wine is of it"


def test_two_labels_of_a_photo_that_is_read_again_cannot_both_be_its_tasting(lake, photo):
    send(lake, photo, OTHER, RIDGE | {"producer": "Cantina Sbagliata"}, purpose="cellar", second="past")
    [here] = cellar.bottles(lake)
    mistakes.take_back_bottle(lake, here, confirmed=True)
    written = lines(lake)
    both = {"purpose": "past", "answers": {1: INSTEAD, 2: INSTEAD}, "replace_reading": True}
    with pytest.raises(ValueError, match="Two labels cannot both be of the wine of note"):
        send(lake, photo, RIDGE, RIDGE | {"vintage": 2020}, **both)
    assert lines(lake) == written


def test_a_label_that_was_asked_about_is_not_settled_because_what_was_in_doubt_is_gone(lake, photo):
    here = cellar.add_bottle(lake, **RIDGE)["bottle_id"]
    assert of(send(lake, photo, OTHER, RIDGE, purpose="cellar"))["result"] == "question"
    mistakes.take_back_bottle(lake, here, confirmed=True)
    written = lines(lake)
    again = send(lake, photo, OTHER, RIDGE)
    assert of(again)["result"] == "not_said" and "purpose_by_label" in " ".join(again["messages"])
    assert lines(lake) == written
    assert of(send(lake, photo, OTHER, RIDGE, purpose="cellar"))["result"] == "new_bottle"


def test_the_choices_are_those_the_lake_can_keep():
    choices = settings.config("extraction")["purpose"]["choices"]
    assert contracts.enum("raw_label_purposes", "purpose") == tuple(choices)
