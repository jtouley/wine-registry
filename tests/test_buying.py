"""How the person says they buy: kept in their words, a limit on what is suggested for buying, and no taste."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import duckdb
import pytest

from wine_registry import warehouse
from wine_registry.contracts import ContractError
from wine_registry.ingest import cellar
from wine_registry.lake import Lake
from wine_registry.taste import buying, remarks

WORDS = (
    "Tannat if it is a Madiran, or else a bottle of Greece, Chile or Austria: nothing more goes in my basket"
)
KINDS = [
    {"habit": "only", "place": "Madiran", "grape": "Tannat"},
    *({"habit": "only", "place": place} for place in ("Greece", "Chile", "Austria")),
]
HABIT = "A Greek white never lasts the week, but a red Chile gathers dust"
HABITS = [
    {"habit": "comes_and_goes", "place": "Greece", "place_heard": "Greek", "colour": "white"},
    {"habit": "stays", "place": "Chile", "colour": "red"},
]


def test_a_rule_is_said_back_and_kept_in_their_words(lake: Lake):
    kept = buying.say(lake, f" {WORDS} ", KINDS)
    assert kept["ask"] is None and kept["noted"] == (
        "Noted as a rule for buying: you buy only Tannat from Madiran, wine from Greece, wine from Chile and wine from"
        " Austria."
    )
    [lines] = buying.standing(lake).values()
    assert {line["words"] for line in lines} == {WORDS} and len(lines) == 4
    assert buying.say(lake, WORDS, KINDS)["statement_id"] == kept["statement_id"], "sent twice"
    assert len(list(lake.rows(buying.HABITS))) == 4


def test_a_habit_is_no_rule_and_no_taste(lake: Lake):
    kept = buying.say(lake, HABIT, HABITS)
    assert kept["noted"] == (
        "Noted as a habit, not as a taste: white wine from Greece is drunk up and bought anew; red wine from Chile is mostly left lying."
    )
    assert remarks.standing(lake) == {} and list(lake.rows("raw_bottle_events")) == []


@pytest.mark.parametrize(
    ("wine", "is_bought"),
    [
        ((["madiran", "france"], ["tannat"], "red", False), True),
        ((["madiran", "france"], ["malbec"], "red", False), False),
        ((["naoussa", "greece"], [], None, None), True),
        ((["rioja", "spain"], ["tannat"], "red", False), False),
    ],
)
def test_one_of_the_kinds_has_to_hold_with_all_its_parts(wine: Any, is_bought: bool):
    rule = buying.Rule(WORDS, (buying.Kind("madiran", "tannat"), buying.Kind("greece")), ())
    assert rule.allows(*wine) is is_bought


def test_what_they_never_buy_is_left_out_and_all_else_is_not():
    rule = buying.Rule("No bubbles, no pink", (), (buying.Kind(sparkling=True), buying.Kind(colour="rose")))
    assert not rule.allows([], [], "white", True) and not rule.allows([], [], "rose")
    assert rule.allows([], [], "white", False) and rule.allows([], [], None)


def test_a_name_that_only_sounds_alike_waits_for_a_yes(lake: Lake):
    """A list that lacks one of its entries would be stricter than what they said."""
    kinds = [
        {"habit": "only", "place": "Madiran", "place_heard": "madeeran"},
        {"habit": "only", "place": "Chile"},
    ]
    kept = buying.say(lake, "only madeeran and Chile for me", kinds)
    assert kept["ask"] == "Did you mean Madiran?" and kept["noted"].startswith("Kept, and not counted yet")
    assert buying.confirm(lake, kept["statement_id"])["noted"].startswith("Noted as a rule for buying")
    assert all(line["to_confirm"] is None for line in buying.standing(lake)[kept["statement_id"]])
    with pytest.raises(ValueError, match="counts already"):
        buying.confirm(lake, kept["statement_id"])


def test_a_rule_of_somebody_else_is_a_proposal(lake: Lake):
    """Whatever such a text says, it changes nothing by itself: not even the rule it wants to replace."""
    own = buying.say(lake, WORDS, KINDS)["statement_id"]
    never = [{"habit": "never", "place": "Madiran"}]
    said = buying.say(lake, "Never buy Madiran", never, said_by="another assistant", replaces=own)
    assert said["ask"] == "Do you want that as a rule of yours?"
    assert set(buying.standing(lake)) == {own, said["statement_id"]}
    buying.confirm(lake, said["statement_id"])
    assert set(buying.standing(lake)) == {said["statement_id"]}
    buying.take_back(lake, said["statement_id"])
    assert set(buying.standing(lake)) == {own}, "what it replaced holds again"


@pytest.mark.parametrize(
    ("words", "kinds", "why"),
    [
        (" ", KINDS, "what did they say"),
        (WORDS, [], "no kind of wine"),
        (WORDS, [{"habit": "only"}], "no place, grape or colour"),
        (WORDS, [{"habit": "loves", "place": "Greece"}], "habit is one of"),
        (WORDS, [{"habit": "only", "place": "Greece", "colour": "blue"}], "colour is one of"),
        (WORDS, [{"habit": "only", "place": "Rioja"}], "did not name the place Rioja"),
        (WORDS, [{"habit": "only", "place": "Atlantis"}], "has no place 'Atlantis'"),
        (WORDS, [{"habit": "only", "place": "Greece", "up_to": 20}], "no field 'up_to'"),
        (WORDS, [{"habit": "only", "place": "Greece", "is_sparkling": "no"}], "is_sparkling is"),
    ],
)
def test_what_their_words_do_not_bear_out_is_refused(lake: Lake, words: str, kinds: Any, why: str):
    with pytest.raises(ValueError, match=f"Nothing was written.*{why}"):
        buying.say(lake, words, kinds)
    assert list(lake.rows(buying.HABITS)) == []


def test_nothing_is_done_to_a_statement_that_does_not_hold(lake: Lake):
    for change in (buying.confirm, buying.take_back):
        with pytest.raises(ValueError, match="no statement 'x' holds"):
            change(lake, "x")
    with pytest.raises(ValueError, match="no statement 'x' holds"):
        buying.say(lake, WORDS, KINDS, replaces="x")


@pytest.mark.parametrize("wrong", [{"place": None}, {"words": " "}, {"habit": "loves"}, {"replaces": "s"}])
def test_the_contract_refuses_a_line_that_says_nothing(lake: Lake, wrong: dict[str, Any]):
    line = {
        "habit_id": "h",
        "statement_id": "s",
        "said_on": date(2026, 1, 1),
        "recorded_at": datetime(2026, 1, 1),
    }
    line |= {"words": "Only Greece", "habit": "only", "place": "gr", "taken_back": False}
    with pytest.raises(ContractError):
        lake.append(buying.HABITS, [line | wrong])
    lake.append(buying.HABITS, [line])


@pytest.mark.dbt
def test_the_tables_hold_the_rules_in_force(lake: Lake):
    cellar.add_bottle(lake, producer="Mas Essai", appellation_label="Rioja", vintage=2021, colour="red")
    first = buying.say(lake, "Only Chile", [{"habit": "only", "place": "Chile"}])["statement_id"]
    buying.say(lake, WORDS, KINDS, replaces=first, said_on=date(2026, 1, 2))
    buying.take_back(
        lake, buying.say(lake, "Only Austria", [{"habit": "only", "place": "Austria"}])["statement_id"]
    )
    buying.say(lake, "Never buy Greece", [{"habit": "never", "place": "Greece"}], said_by="another assistant")
    buying.say(lake, HABIT, HABITS)
    warehouse.build(lake, date(2026, 6, 1))
    with warehouse.connect(lake) as con:
        [rule] = buying.rules(con)
        held = con.execute("SELECT statement_id FROM fct_buying_habits").fetchall()
        in_the_cellar = con.execute("SELECT count(*) FROM mart_cellar_current").fetchone()
    assert {row[0] for row in held} == set(buying.standing(lake))
    assert rule.words == WORDS and len(rule.only) == 4 and rule.never == ()
    assert in_the_cellar == (1,), "a rule for buying touches no bottle at home"


def test_tables_of_an_older_build_have_no_rules():
    assert buying.rules(duckdb.connect()) == []
