"""A wish taken for its opposite is the worst answer there is, so what is tested is the kind of fault and not a sentence: every
way of refusing with every kind of wish, alone and with another wish before or behind it."""

import pytest

from wine_registry import ontology, settings
from wine_registry.recs import dish
from wine_registry.recs.wishes import Limits, read, to_ask_first, words_of

REFUSALS = """no {x} | not {x} | I wouldn't want {x} | never {x} | anything but {x} | everything except {x} | I'm off {x} | less {x}
without anything {x} | I'm tired of {x} | can't stand {x} | instead of {x} | rather than {x} | avoid {x} | I'm not keen on {x}
as long as it isn't {x} | please don't give me {x} | nobody here drinks {x} | I gave up on {x} | it can't be {x} | don't need {x}
we stopped buying {x} | other than {x} | I ought not to have {x} | {x} is out | {x} wouldn't be right | {x} isn't for me
{x}, no thanks | {x} won't do | {x} I can't stand | neither {x} nor Riesling | neither Riesling nor {x}
{x}, never again please | {x}? Never | {x} we have plenty of | {x}, I had enough of that
the last {x} were dreadful, no more of that"""
LEFT_OPEN = """I don't mind {x} | it doesn't have to be {x} | not only {x} | I wouldn't mind {x} | nothing beats {x}
why don't we have {x} | I can't resist {x} | {x} isn't a must | can't go wrong with {x}
{x}, no more than six | {x} is not bad"""
KINDS = ("reds", "sweet", "oaky", "Chardonnay", "sparkling")


def forms(text):
    return [f.strip() for line in text.splitlines() for f in line.split("|")]


def wishes_of(text):
    return read(words_of(text), is_about_wine=True, is_a_wine=lambda n: bool(ontology.grape_id(n)))


def stands(said, kind):
    """True when it is wanted, False when it is refused, None for neither."""
    limits, oak = said.limits, [t.end == "high" for t in said.tastes if t.axis == "oak_level"]
    by_kind = {
        "reds": False if "red" in limits.not_colours else limits.colour and limits.colour == "red",
        "sweet": limits.sweetness and limits.sweetness == "sweet",
        "oaky": oak[0] if oak else None,
        "Chardonnay": False if "chardonnay" in said.refused_wines else "chardonnay" in said.wines or None,
        "sparkling": limits.sparkling,
    }
    return by_kind[kind]


def is_crisp(said):
    return [t.end for t in said.tastes if t.axis == "acidity"] == ["high"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("form", forms(REFUSALS))
def test_a_refusal_is_none_wherever_it_stands_and_whatever_stands_beside_it(form, kind):
    one = form.format(x=kind)
    assert stands(wishes_of(one), kind) is False
    for both in (f"{one}, crisp", f"crisp, {one}", f"crisp, but {one}", f"{one} but crisp"):
        said = wishes_of(both)
        assert stands(said, kind) is False and is_crisp(said), both


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("form", forms(LEFT_OPEN))
def test_not_every_not_is_a_refusal(form, kind):
    said = wishes_of(form.format(x=kind))
    assert stands(said, kind) is not False and not said.unclear


@pytest.mark.parametrize(
    ("text", "limits"),
    [
        ("a white that's not dry", Limits(colour="white", not_sweetness=("dry",))),
        ("I wouldn't want a sweet one, a white", Limits(colour="white", sweetness="dry")),
        ("neither red nor white", Limits(not_colours=("red", "white"))),
        ("neither sweet nor sparkling", Limits(sweetness="dry", sparkling=False)),
        ("I'd rather have white than red", Limits(colour="white", not_colours=("red",))),
        ("not too sweet, but not too dry either", Limits(sweetness="off_dry")),
        ("a non-sparkling white", Limits(colour="white", sparkling=False)),
        ("oak-free white", Limits(colour="white")),
        ("red isn't my thing, white is", Limits(colour="white", not_colours=("red",))),
        ("off-dry or sweet", Limits(not_sweetness=("dry",))),
        ("dry or off-dry", Limits(not_sweetness=("sweet",))),
        ("dry or sweet", Limits()),
    ],
)
def test_two_wishes_in_one_sentence(text, limits):
    said = wishes_of(text)
    assert said.limits == limits and not said.unclear


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        (
            "no reds except Pinot Noir",
            "is it pinot noir that you want, or any wine but the ones you refused?",
        ),
        ("no Italian reds", "whether you want reds or not"),
        ("I don't hate reds", "whether you want reds or not"),
        ("reds make me happy", "whether you want reds or not"),
        ("not zlorping any reds", "whether you want reds or not"),
        ("a red or something sparkling", "which shall it be, red or sparkling?"),
    ],
)
def test_what_can_not_be_told_is_asked_and_never_guessed(text, asks):
    said = wishes_of(text)
    assert any(asks in q for q in to_ask_first(said.unclear, Limits()))
    assert said.limits.colour is None and said.limits.sparkling is None


def test_what_was_given_as_an_option_need_not_be_asked():
    unclear = wishes_of("I don't hate reds").unclear
    assert to_ask_first(unclear, Limits()) and not to_ask_first(unclear, Limits(colour="red"))


@pytest.mark.parametrize(
    ("text", "left_out", "ends"),
    [
        ("a red, not like Barolo", ["barolo"], []),
        ("no red like Barolo, crisp", ["barolo"], ["high"]),
        ("not as heavy as a Barolo", [], []),
    ],
)
def test_a_wine_that_is_only_compared_with_is_not_asked_for(text, left_out, ends):
    said = read(words_of(text), is_about_wine=True, is_a_wine=lambda n: n == "barolo")
    assert not said.wines and [*said.refused_wines] == left_out
    assert [t.end for t in said.tastes if t.axis == "acidity"] == ends


def test_in_a_complaint_too_much_of_something_is_what_was_wrong():
    [taste] = read(words_of("too oaky"), is_about_wine=True, is_complaint=True).tastes
    assert (taste.axis, taste.end) == ("oak_level", "high")
    [taste] = read(words_of("it wasn't crisp"), is_about_wine=True, is_complaint=True).tastes
    assert (taste.axis, taste.end) == ("acidity", "low")


@pytest.mark.parametrize(
    ("text", "limits"),
    [
        ("I wouldn't want a red with pork", Limits(not_colours=("red",))),
        ("neither red nor white with steak", Limits(not_colours=("red", "white"))),
        ("neither sweet nor sparkling with steak", Limits(sweetness="dry", sparkling=False)),
        ("a white that's not dry with salmon", Limits(colour="white", not_sweetness=("dry",))),
        ("nothing dry with pork", Limits(not_sweetness=("dry",))),
        ("red wouldn't be right with the salmon", Limits(not_colours=("red",))),
        ("steak, but no white, no garlic", Limits(not_colours=("white",))),
    ],
)
def test_the_same_beside_a_dish(text, limits):
    said = dish.read(text)
    assert said.wishes.limits == limits and said.dishes and not said.wishes.unclear


def test_every_word_that_is_listed_is_text():
    """YAML takes a bare no, off or on for a truth value."""

    def leaves(node):
        inner = node.values() if isinstance(node, dict) else node if isinstance(node, list) else None
        return [node] if inner is None else [x for one in inner for x in leaves(one)]

    for name in ("wine_wishes", "food_pairing_rules"):
        file = settings.ontology(name)
        assert not [
            x
            for x in leaves([file["negations" if "negations" in file else "refusals"]])
            if x in (True, False)
        ]
        assert not [
            x
            for key in ("followed_by", "ignored", "passed_over")
            for x in file.get(key, [])
            if x in (True, False)
        ]
