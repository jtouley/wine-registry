"""How the person says they buy: kept in their words, a limit on what is suggested for buying, and no taste."""

from __future__ import annotations

import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
from conftest import made

from wine_registry import contracts, ontology, settings, warehouse
from wine_registry.contracts import ContractError
from wine_registry.ingest import cellar
from wine_registry.lake import Lake
from wine_registry.taste import buying, habits, remarks


def kind(place: str | None = None, **more: Any) -> dict[str, Any]:
    return ({"place": place} if place else {}) | more


RIESLING = kind(grape="Riesling")
SCOPED = "Riesling if it's German, and Greece or Chile for all the rest"
SCOPED_PARTS = [
    {"within": [kind("Germany", place_heard="German")], "only": [RIESLING]},
    {"only": [kind("Greece"), kind("Chile")]},
]
BUT = "Nothing of Spain in my basket, Priorat excepted"
BUT_PARTS = [{"never": [kind("Spain")], "except": [kind("Priorat")]}]


def only(*places: str) -> list[dict[str, Any]]:
    return [{"only": [kind(place) for place in places]}]


def rules_in(lake: Lake) -> list[str]:
    return [line["words"] for line in habits.standing(lake).values() for line in line[:1]]


def wine(label: str | None, *grapes: str, colour: str | None = "red", sparkling: bool | None = False) -> Any:
    place = ontology.resolve(label) or {"France": "fr"}.get(label or "")
    return (ontology.path(place) if place else (), grapes, colour, sparkling)


def rule_of(parts: list[dict[str, Any]], words: str, lake: Lake) -> list[buying.Rule]:
    said = habits.say(lake, words, parts)
    return buying.rules_of(habits.standing(lake)[said["statement_id"]])


def passes(rules: list[buying.Rule], given: Any) -> bool | None:
    return buying.allowed(rules, buying.Wine(*given)).allowed


# --- what a rule lets through -------------------------------------------------------------------------------------------


def test_a_limit_on_one_country_leaves_the_others_alone(lake: Lake):
    parts = [{"within": [kind("Germany", place_heard="German")], "only": [RIESLING]}]
    rules = rule_of(parts, "As for German wine, Riesling and that's it", lake)
    assert passes(rules, wine("Mosel", "riesling", colour="white")) is True
    assert passes(rules, wine("Mosel", "silvaner", colour="white")) is False
    assert passes(rules, wine("Rioja", "tempranillo")) is True


def test_a_list_for_all_the_rest_does_not_shut_out_what_was_said_apart(lake: Lake):
    rules = rule_of(SCOPED_PARTS, SCOPED, lake)
    assert passes(rules, wine("Mosel", "riesling", colour="white")) is True
    assert passes(rules, wine("Mosel", "silvaner", colour="white")) is False
    assert passes(rules, wine("Naoussa", "xinomavro")) is True
    assert passes(rules, wine("Rioja", "tempranillo")) is False


def test_what_they_never_buy_can_have_an_exception(lake: Lake):
    rules = rule_of(BUT_PARTS, BUT, lake)
    given = [wine("Priorat", "garnacha"), wine("Rioja", "tempranillo"), wine("Chablis", "chardonnay")]
    assert [passes(rules, one) for one in given] == [True, False, True]
    some = "No fizz, save for a Cava"
    fizz = rule_of([{"never": [kind(is_sparkling=True)], "except": [kind("Cava")]}], some, lake)
    given = [wine("Cava", sparkling=True), wine("Champagne", sparkling=True), wine("Champagne")]
    assert [passes(fizz, one) for one in given] == [True, False, True]


@pytest.mark.parametrize(
    "rule, given, why",
    [
        ("tannat", wine("Madiran", "red_blend"), "a blend, without its grapes (Tannat is usual in Madiran)"),
        ("tannat", wine("Madiran"), "its grapes aren't on record (Tannat is usual in Madiran)"),
        ("tannat", wine("Rioja"), "its grapes aren't on record"),
        (
            "merlot",
            wine("Saint-Émilion", "bordeaux_red_blend"),
            "a blend, without its grapes (Merlot is usual",
        ),
        ("white", wine("Rioja", colour=None), "its colour isn't on record"),
        ("bubbles", wine("Vouvray", sparkling=None), "nobody says whether it sparkles"),
        ("chablis", wine("France", "chardonnay"), "its place is on record only as France"),
        ("chablis", wine(None, "chardonnay"), "its place isn't on record"),
    ],
)
def test_what_nobody_knows_is_neither_a_yes_nor_a_no(rule: str, given: Any, why: str):
    """For what they only buy and for what they never buy alike."""
    of = {
        "white": buying.Kind(colour="white"),
        "bubbles": buying.Kind(sparkling=True),
        "chablis": buying.Kind("fr-burgundy-chablis"),
    }.get(rule, buying.Kind(grape=rule))
    for one in (buying.Rule("", only=(of,)), buying.Rule("", never=(of,))):
        answer = one.allows(*given)
        assert answer.allowed is None and why in answer.unknown[0]
        with pytest.raises(TypeError, match="can't tell"):
            bool(answer)


@pytest.mark.parametrize(
    "of, given",
    [
        (buying.Kind(grape="merlot"), wine("Rioja", "tempranillo")),
        (buying.Kind(grape="riesling"), wine("Mosel", "red_blend")),
        (buying.Kind(grape="merlot"), wine("Rioja", colour="white")),
        (buying.Kind("fr-burgundy-chablis"), wine("Rioja")),
        (buying.Kind("fr-burgundy-chablis-grand-cru-vaudesir"), wine("Chablis")),
        (buying.Kind(colour="white"), wine("Rioja")),
        (buying.Kind(sparkling=True), wine("Vouvray")),
    ],
)
def test_what_is_known_is_answered(of: buying.Kind, given: Any):
    assert buying.Rule("", only=(of,)).allows(*given).allowed is False
    assert buying.Rule("", never=(of,)).allows(*given).allowed is True


def test_one_part_that_is_surely_wrong_settles_it():
    """A Rioja isn't a Madiran, whatever it is made of."""
    madiran = buying.Rule("", only=(buying.Kind(ontology.resolve("Madiran"), "tannat"),))
    assert madiran.allows(*wine("Rioja", "red_blend")).allowed is False
    assert buying.allowed([], buying.Wine()).allowed is True


# --- keeping what they say ----------------------------------------------------------------------------------------------


def test_the_line_said_back_names_the_scope_and_what_is_left_out(lake: Lake):
    kept = habits.say(lake, f" {SCOPED} ", SCOPED_PARTS)
    assert kept["ask"] is None and kept["noted"] == (
        "Noted as a rule for buying: of wine from Germany you buy only Riesling; of all other wine you buy only wine from"
        " Greece and wine from Chile. Not suggested for buying now: of wine from Germany, all but Riesling; of all other"
        " wine, all but wine from Greece and wine from Chile."
    )
    assert kept["rules"] == [{"statement_id": kept["statement_id"], "words": SCOPED}]
    second = habits.say(lake, BUT, BUT_PARTS)["noted"]
    assert (
        "you never buy wine from Spain, except wine from Priorat" in second
        and f"“{SCOPED}” holds as well" in second
    )


def test_only_exactly_what_is_in_force_was_noted_before(lake: Lake):
    first = habits.say(lake, SCOPED, SCOPED_PARTS)
    again = habits.say(lake, SCOPED, SCOPED_PARTS)
    assert again["statement_id"] == first["statement_id"] and again["noted"].startswith(
        "Noted before. Not suggested"
    )
    assert len(list(lake.rows(habits.HABITS))) == 4
    ended = habits.say(lake, SCOPED, SCOPED_PARTS, until=settings.today())
    assert ended["statement_id"] != first["statement_id"] and list(habits.standing(lake)) == [
        ended["statement_id"]
    ]


def test_a_habit_is_no_rule_and_no_taste(lake: Lake):
    parts = [
        {"comes_and_goes": [kind("Greece", place_heard="Greek", colour="white")]},
        {"stays": [kind("Chile")]},
    ]
    kept = habits.say(lake, "A Greek white never lasts the week, but Chile gathers dust", parts)
    assert kept["noted"] == (
        "Noted as a habit, not as a taste: white wine from Greece is drunk up and bought anew; wine from Chile is mostly"
        " left lying."
    )
    seldom = habits.say(lake, "I don't usually buy rosé", [{"seldom": [kind(colour="rose")]}])
    assert "you seldom buy rosé wine" in seldom["noted"] and seldom["rules"] == []
    assert remarks.standing(lake) == {} and list(lake.rows("raw_bottle_events")) == []


# --- what waits for a yes -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "words, parts, asked",
    [
        (
            "madeeran and Chile, no more",
            [{"only": [kind("Madiran", place_heard="madeeran"), kind("Chile")]}],
            "Madiran",
        ),
        ("Rioja and no other", [{"only": [kind("Rioja", colour="white")]}], "white wine"),
        ("Rioja and no other", [{"only": [kind("Rioja", is_sparkling=True)]}], "sparkling wine"),
    ],
)
def test_what_they_did_not_quite_say_waits_for_a_yes(lake: Lake, words: str, parts: Any, asked: str):
    """A list that lacks one of its entries would be stricter than what they said, so all of it waits."""
    kept = habits.say(lake, words, parts)
    assert kept["ask"] == f"Did you mean {asked}?" and kept["noted"].startswith("Kept, and not counted yet")
    assert kept["rules"] == [] and "Not suggested" not in kept["noted"]
    assert habits.say(lake, words, parts)["statement_id"] == kept["statement_id"], "sent twice"
    assert habits.confirm(lake, kept["statement_id"])["noted"].startswith("Noted as a rule for buying")
    with pytest.raises(ValueError, match="counts already"):
        habits.confirm(lake, kept["statement_id"])


def test_a_place_the_ontology_lacks_is_named_and_not_dropped(lake: Lake):
    kept = habits.say(lake, "Greece, Chile and Freedonia, that's all", only("Greece", "Chile", "Freedonia"))
    assert "“Freedonia” is not in my list" in kept["ask"]
    assert [line["not_known"] for line in habits.standing(lake)[kept["statement_id"]]] == [
        None,
        None,
        "Freedonia",
    ]
    noted = habits.confirm(lake, kept["statement_id"])["noted"]
    assert "all but wine from Greece and wine from Chile" in noted
    scope = [{"within": [kind("Freedonia")], "only": [RIESLING]}]
    alone = habits.say(lake, "From Freedonia I take Riesling alone", scope)["statement_id"]
    assert buying.rules_of(habits.standing(lake)[alone]) == [], "and it isn't taken for a rule about all wine"


def test_what_is_meant_for_a_time_ends(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    kept = habits.say(lake, "No reds this summer", [{"never": [kind(colour="red")]}])
    assert kept["ask"] == "Until when?"
    last = settings.today() + timedelta(days=30)
    assert len(habits.confirm(lake, kept["statement_id"], until=last)["rules"]) == 1
    with pytest.raises(ValueError, match="over already"):
        habits.say(lake, "No reds", [{"never": [kind(colour="red")]}], until=date(2020, 1, 1))
    monkeypatch.setattr(settings, "today", lambda: last + timedelta(days=1))
    after = habits.say(lake, BUT, BUT_PARTS)
    assert [rule["words"] for rule in after["rules"]] == [BUT]


def test_a_rule_of_somebody_else_is_a_proposal(lake: Lake):
    """Whatever such a text says, it changes nothing by itself: not even the rule it wants to replace."""
    own = habits.say(lake, SCOPED, SCOPED_PARTS)["statement_id"]
    never = [{"never": [kind("Greece")]}]
    said = habits.say(lake, "Never buy Greece", never, said_by="another assistant", replaces=[own])
    assert said["ask"] == "Do you want that as a rule of yours?" and said["rules"][0]["statement_id"] == own
    yes = habits.confirm(lake, said["statement_id"])
    assert f"“{SCOPED}” no longer holds." in yes["noted"] and rules_in(lake) == ["Never buy Greece"]
    [line] = habits.standing(lake)[said["statement_id"]]
    assert line["said_by"] == "another assistant"


def test_their_own_words_count_though_somebody_proposed_the_same(lake: Lake):
    habits.say(lake, "Only Chile", only("Chile"), said_by="another assistant")
    own = habits.say(lake, "Only Chile", only("Chile"))
    assert own["ask"] is None and list(habits.standing(lake)) == [own["statement_id"]]


def test_a_late_yes_does_not_end_what_they_said_since(lake: Lake):
    first = habits.say(lake, "Only Chile", only("Chile"))["statement_id"]
    late = habits.say(lake, "Only Austria", only("Austria"), said_by="another assistant", replaces=[first])
    since = habits.say(lake, "Only Greece", only("Greece"), replaces=[first])["statement_id"]
    with pytest.raises(ValueError, match="beside “Only Greece” that would leave nothing to buy"):
        habits.confirm(lake, late["statement_id"])
    assert "“Only Greece” no longer" in habits.confirm(lake, late["statement_id"], replaces=[since])["noted"]


# --- rules that don't go together ---------------------------------------------------------------------------------------


def test_two_lists_that_leave_nothing_are_not_kept_silently(lake: Lake):
    first = habits.say(lake, "Only Chile", only("Chile"))["statement_id"]
    second = habits.say(lake, "Only Greece", only("Greece"))
    assert "doesn't go with “Only Chile”: does the new one take its place" in second["ask"]
    with pytest.raises(ValueError, match="nothing to buy"):
        habits.confirm(lake, second["statement_id"])
    habits.confirm(lake, second["statement_id"], replaces=[first])
    third = habits.say(lake, "Only Chile", only("Chile"), replaces=[second["statement_id"]])
    assert third["ask"] is None and "“Only Greece” no longer holds" in third["noted"], "and not: noted before"
    assert rules_in(lake) == ["Only Chile"]


def test_a_rule_that_holds_can_be_said_again_to_end_another(lake: Lake):
    habits.say(lake, "Only Chile", only("Chile"))
    other = habits.say(lake, BUT, BUT_PARTS)["statement_id"]
    again = habits.say(lake, "Only Chile", only("Chile"), replaces=[other])
    assert f"“{BUT}” no longer holds." in again["noted"] and rules_in(lake) == ["Only Chile"]


@pytest.mark.parametrize(
    "words, parts, is_asked",
    [
        ("Whites only", [{"only": [kind(colour="white")]}], False),
        ("Greece never again", [{"never": [kind("Greece")]}], True),
        ("Naoussa never again", [{"never": [kind("Naoussa")]}], False),
        ("Merlot and nothing else", [{"only": [kind(grape="Merlot")]}], False),
    ],
)
def test_they_are_asked_when_one_shuts_out_what_the_other_names(
    lake: Lake, words: str, parts: Any, is_asked: bool
):
    habits.say(lake, "Only Greece or Chile", only("Greece", "Chile"))
    kept = habits.say(lake, words, parts)
    assert (kept["ask"] is not None) is is_asked and "“Only Greece or Chile” holds as" in kept["noted"]


def test_three_that_leave_nothing_together_are_asked_about(lake: Lake):
    habits.say(lake, "Greece or nothing", only("Greece"))
    habits.say(lake, "Never a red", [{"never": [kind(colour="red")]}])
    parts = [{"never": [kind(colour=colour) for colour in ("white", "rose", "orange")]}]
    kept = habits.say(lake, "No white, rosé or orange wine", parts)
    assert "Greece or nothing" in kept["ask"]


def test_an_older_rule_that_comes_back_is_named(lake: Lake):
    first = habits.say(lake, "Only Chile", only("Chile"))["statement_id"]
    second = habits.say(lake, "Only Greece", only("Greece"), replaces=[first])["statement_id"]
    third = habits.say(lake, "Only Austria", only("Austria"), replaces=[second])["statement_id"]
    assert list(habits.standing(lake)) == [third]
    back = habits.take_back(lake, third)
    assert "“Only Greece” holds again: is that right?" in back["noted"]
    assert back["rules"] == [{"statement_id": second, "words": "Only Greece"}] and back["ask"] is None
    habits.take_back(lake, second)
    assert habits.take_back(lake, first)["noted"] == "Taken back: “Only Chile”. No rule for buying holds now."


def test_the_lines_tell_from_when_to_when_it_held(lake: Lake):
    """A history can be told from them: what was said, and the days it was said, confirmed, replaced and taken back."""
    today = settings.today()
    days = [today - timedelta(days=back) for back in (30, 20, 10)]
    first = habits.say(lake, "Only Chile", only("Chile"), said_on=days[0])["statement_id"]
    second = habits.say(
        lake, "Greece, then Austria", only("Greece", "Austria"), said_on=days[0], replaces=[first]
    )
    third = habits.say(lake, "Only Italy", only("Italy"), said_on=days[0], said_by="another assistant")[
        "statement_id"
    ]
    noted_at = habits.standing(lake)[third][0]["noted_at"]
    habits.confirm(lake, third, said_on=days[1], replaces=[second["statement_id"]])
    with pytest.raises(ValueError, match="before they said it, or still to come"):
        habits.take_back(lake, third, said_on=today + timedelta(days=1))
    habits.take_back(lake, third, words=" forget Italy ", said_on=days[2])
    *_, last = lake.rows(habits.HABITS)
    kept = {
        name: last[name]
        for name in ("said_on", "confirmed_on", "taken_back_on", "taken_back_words", "noted_at")
    }
    assert kept == {
        "said_on": days[0].isoformat(),
        "confirmed_on": days[1].isoformat(),
        "taken_back_on": days[2].isoformat(),
        "taken_back_words": "forget Italy",
        "noted_at": noted_at,
    }
    assert last["recorded_at"] > noted_at and last["replaces"] == [second["statement_id"]]
    [again] = habits.standing(lake).values()
    assert [line["place"] for line in again] == ["gr", "at"], "in the order they were said"


def test_a_later_word_counts_though_the_clock_is_behind(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "utcnow", lambda: datetime(2026, 5, 1, 12))
    kept = habits.say(lake, "Only Greece please", only("Greece"), said_by="another assistant")["statement_id"]
    monkeypatch.setattr(settings, "utcnow", lambda: datetime(2026, 5, 1, 11, 50))
    habits.confirm(lake, kept)
    assert habits.standing(lake)[kept][0]["to_confirm"] is None
    habits.take_back(lake, kept)
    assert habits.standing(lake) == {}


def other_computer(lake: Lake, tmp_path: Path) -> Lake:
    """A second computer that has all of the first one's lines, and shares none after that."""
    if (lake.root / "raw").exists():
        shutil.copytree(lake.root / "raw", tmp_path / "other" / "raw")
    return Lake(tmp_path / "other")


def bring_together(lake: Lake, other: Lake) -> None:
    shutil.copytree(other.root / "raw", lake.root / "raw", dirs_exist_ok=True)


def test_of_two_computers_the_later_change_of_one_rule_counts(lake: Lake, tmp_path: Path):
    first = habits.say(lake, "Only Chile", only("Chile"))["statement_id"]
    other = other_computer(lake, tmp_path)
    second = habits.say(lake, "Only Greece", only("Greece"), replaces=[first])["statement_id"]
    habits.say(lake, "Only Austria", only("Austria"), replaces=[second])
    last = habits.say(other, "Only Italy", only("Italy"), replaces=[first])["statement_id"]
    bring_together(lake, other)
    assert list(habits.standing(lake)) == [last]


def test_what_was_replaced_on_one_computer_does_not_come_back_from_the_other(lake: Lake, tmp_path: Path):
    waits = habits.say(lake, "Only Chile", only("Chile"), said_by="another assistant")["statement_id"]
    other = other_computer(lake, tmp_path)
    own = habits.say(lake, "Only Chile", only("Chile"))["statement_id"]
    habits.confirm(other, waits)
    bring_together(lake, other)
    assert list(habits.standing(lake)) == [own]


def test_the_same_rule_from_two_computers_is_taken_back_once(lake: Lake, tmp_path: Path):
    other = other_computer(lake, tmp_path)
    for one in (lake, other):
        said = habits.say(one, "Only Chile", only("Chile"))["statement_id"]
    bring_together(lake, other)
    assert len(habits.standing(lake)) == 2
    assert habits.take_back(lake, said)["rules"] == []


def test_what_two_computers_made_of_it_is_told(lake: Lake, tmp_path: Path):
    """Each has a list of its own, and nobody was asked. The next answer says that nothing is left."""
    other = other_computer(lake, tmp_path)
    habits.say(lake, "Only Chile", only("Chile"))
    habits.say(other, "Only Greece", only("Greece"))
    bring_together(lake, other)
    told = habits.say(lake, BUT, BUT_PARTS)
    assert "Together that leaves nothing to buy: which of them still holds?" in told["noted"]


# --- what is refused ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "parts", "why"),
    [
        (" ", only("Greece"), "what did they say"),
        ("Only Greece", [], "no kind of wine"),
        ("Only Greece", [{"only": [{}]}], "no place, grape or colour"),
        ("Only Greece", [{"loves": [kind("Greece")]}], "there is no 'loves'"),
        ("Only Greece", [{"only": [kind("Greece", colour="blue")]}], "colour is one of"),
        ("Only Greece", only("Rioja"), "did not name the place Rioja"),
        ("Only Greece", only("Freedonia"), "did not say 'Freedonia'"),
        ("Only Greece", [{"only": [kind("Greece", up_to=20)]}], "no field 'up_to'"),
        ("Only Greece", [{"only": [kind("Greece", is_sparkling="no")]}], "is_sparkling is"),
        ("Only Greece", [{"within": [kind("Greece")]}], "there is none"),
        (
            "Only Greece",
            [{"only": [kind("Greece")], "except": [kind("Greece")]}],
            "`except` goes with `never`",
        ),
        ("Only Greece", [{"only": [kind("Greece")], "never": [kind("Greece")]}], "no wine at all is left"),
    ],
)
def test_what_their_words_do_not_bear_out_is_refused(lake: Lake, words: str, parts: Any, why: str):
    with pytest.raises(ValueError, match=f"Nothing was written.*{why}"):
        habits.say(lake, words, parts)
    assert list(lake.rows(habits.HABITS)) == []


def test_nothing_is_done_to_a_statement_that_does_not_hold(lake: Lake):
    for change in (habits.confirm, habits.take_back):
        with pytest.raises(ValueError, match="no statement 'x' holds"):
            change(lake, "x")
    with pytest.raises(ValueError, match="no statement 'x' holds"):
        habits.say(lake, "Only Greece", only("Greece"), replaces=["x"])
    with pytest.raises(ValueError, match="still to come"):
        habits.say(lake, "Only Greece", only("Greece"), said_on=settings.today() + timedelta(days=1))


@pytest.mark.parametrize(
    "wrong",
    [
        {"place": None},
        {"words": " "},
        {"habit": "loves"},
        {"habit": "within"},
        {"habit": "except"},
        {"replaces": ["s"]},
        {"until": date(2025, 1, 1)},
        {"confirmed_on": date(2025, 1, 1)},
        {"confirmed_on": date(2026, 1, 1), "to_confirm": "Until when?"},
        {"taken_back": True},
        {"taken_back_on": date(2026, 1, 1)},
        {"taken_back_words": "forget that"},
    ],
)
def test_the_contract_refuses_a_line_that_makes_no_sense(lake: Lake, wrong: dict[str, Any]):
    line = {
        "habit_id": "h",
        "statement_id": "s",
        "said_on": date(2026, 1, 1),
        "recorded_at": datetime(2026, 1, 1),
    }
    line |= {
        "words": "Only Greece",
        "part": 1,
        "position": 1,
        "habit": "only",
        "place": "gr",
        "taken_back": False,
    }
    line |= {"noted_at": datetime(2026, 1, 1)}
    with pytest.raises(ContractError):
        lake.append(habits.HABITS, [line | wrong])
    lake.append(habits.HABITS, [line])


# --- in the tables ------------------------------------------------------------------------------------------------------


def test_a_line_that_was_taken_back_is_not_among_the_habits(rendered):
    """Both are of a statement that stands, so the line's own `taken_back` alone decides."""
    con = duckdb.connect()
    columns = contracts.load("raw_buying_habits").columns
    con.execute(f"CREATE TABLE raw_buying_habits ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    for habit, taken_back in (("counts", False), ("taken back", True)):
        con.execute(
            "INSERT INTO raw_buying_habits (habit_id, statement_id, taken_back) VALUES (?, 's', ?)",
            [habit, taken_back],
        )
    con.execute("CREATE TABLE int_buying_standing AS SELECT 's' AS statement_id")
    con.execute("CREATE TABLE dim_appellations (appellation_id VARCHAR, name VARCHAR)")
    assert [row["habit_id"] for row in made(con, rendered, "fct_buying_habits")] == ["counts"]


@pytest.mark.dbt
@pytest.mark.usefixtures("no_text_model")
def test_the_tables_hold_the_same_as_the_lines(lake: Lake, tmp_path: Path):
    """A chain of three, one that waits to replace another, one that was taken back, and one rule that two computers
    replaced, one of them twice."""
    cellar.add_bottle(lake, producer="Mas Essai", appellation_label="Rioja", vintage=2021, colour="red")
    chile = habits.say(lake, "Only Chile", only("Chile"))["statement_id"]
    other = other_computer(lake, tmp_path)
    greece = habits.say(lake, "Only Greece", only("Greece"), replaces=[chile])["statement_id"]
    habits.say(lake, "Only Austria", only("Austria"), replaces=[greece])
    last = habits.say(other, SCOPED, SCOPED_PARTS, replaces=[chile])["statement_id"]
    bring_together(lake, other)
    habits.say(
        lake, "Never Greece", [{"never": [kind("Greece")]}], said_by="another assistant", replaces=[last]
    )
    habits.take_back(lake, habits.say(lake, "Never Rioja", [{"never": [kind("Rioja")]}])["statement_id"])
    over = [{"never": [kind(colour="red")]}]
    habits.say(lake, "No red", over, said_on=date(2020, 1, 1), until=settings.today())
    habits.say(lake, "I seldom buy rosé", [{"seldom": [kind(colour="rose")]}])
    warehouse.build(lake)
    with warehouse.connect(lake) as con:
        rules = buying.rules(con)
        held = con.execute("SELECT DISTINCT statement_id FROM fct_buying_habits").fetchall()
    standing = habits.standing(lake)
    assert {row[0] for row in held} == set(standing) and last in standing and len(standing) == 4
    assert {rule.words for rule in rules} == {SCOPED, "No red"} and len(rules) == 3
    assert [rule for rule in rules if rule.words == SCOPED] == buying.rules_of(standing[last])
