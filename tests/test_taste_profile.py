"""What the person said, added up: one small cellar and what was said about it, built once."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import duckdb
import pytest

from wine_registry import ontology, queries, warehouse
from wine_registry.enrichment import embeddings
from wine_registry.ingest import cellar
from wine_registry.lake import Lake
from wine_registry.taste import origins, phrases, remarks
from wine_registry.taste.profile import Fit, Taste

pytestmark = pytest.mark.dbt
WINES: dict[str, dict[str, Any]] = {
    "old favourite": {"producer": "Mas Essai", "appellation_label": "Chablis", "vintage": 2021},
    "next year": {"producer": "Mas Essai", "appellation_label": "Chablis", "vintage": 2022},
    "favourite": {"producer": "Quillo", "appellation_label": "Meursault", "vintage": 2020, "colour": "white"},
    "red of the place": {
        "producer": "Quillo",
        "appellation_label": "Meursault",
        "vintage": 2020,
        "colour": "red",
    },
    "too drying": {"producer": "Marn", "appellation_label": "Barolo", "vintage": 2018},
    "sparkling": {"producer": "Dask", "appellation_label": "Champagne", "vintage": 2015, "colour": "white"},
    "sent": {"producer": "Brumble", "appellation_label": "Rioja", "vintage": 2019, "colour": "red"},
    "chosen": {"producer": "Tarvic", "appellation_label": "Petit Chablis", "vintage": 2023},
    "taken back": {"producer": "Oskin", "appellation_label": "Sancerre", "vintage": 2022, "colour": "white"},
    "for a guest": {"producer": "Vessin", "appellation_label": "Vouvray", "vintage": 2022},
}


@dataclass
class Said:
    con: duckdb.DuckDBPyConnection
    taste: Taste
    wine_ids: dict[str, str] = field(default_factory=dict)

    def leaning(self, about: str, term: str, kind: str | None) -> dict[str, Any] | None:
        sql = "FROM mart_taste_leanings WHERE about = ? AND term = ? AND wine_kind IS NOT DISTINCT FROM ?"
        return next(iter(queries.rows(self.con, sql, [about, term, kind])), None)

    def wine(self, name: str) -> dict[str, Any]:
        sql = "SELECT *, CASE WHEN len(grapes) = 1 THEN grapes[1] END AS grape_id FROM dim_wines WHERE wine_id = ?"
        return queries.rows(self.con, sql, [self.wine_ids[name]])[0]

    def fit(self, name: str) -> Fit | None:
        return self.taste.fit(self.wine(name))


def aspect(kind: str, quote: str, term: str | None = None, **stated: Any) -> dict[str, Any]:
    usual = {"feeling": "liked", "strength": "plain", "sureness": "clear"}
    return {"aspect_kind": kind, "term": term, "quote": quote} | usual | stated


@pytest.fixture(scope="module")
def said(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Said]:
    lake = Lake(tmp_path_factory.mktemp("said"))
    bottles = {name: cellar.add_bottle(lake, **wine)["bottle_id"] for name, wine in WINES.items()}
    wine_ids = {
        name: next(e["wine_id"] for e in lake.rows("raw_bottle_events") if e["bottle_id"] == bottle)
        for name, bottle in bottles.items()
    }

    def say(words: str, *aspects: dict[str, Any], about: str | None = None, **told: Any) -> str:
        kept = remarks.remember(lake, words, aspects, bottle_ids=[bottles[about]] if about else [], **told)
        assert kept["remark_id"], kept
        return str(kept["remark_id"])

    best = {"strength": "favourite"}
    say(
        "This beats everything, so flinty",
        aspect("whole", "This beats everything", **best),
        aspect("word", "so flinty", "flinty"),
        about="old favourite",
        said_on=date(2026, 1, 2),
    )
    say(
        "My new favourite",
        aspect("whole", "My new favourite", **best),
        about="favourite",
        said_on=date(2026, 2, 2),
    )
    much = {"amount": "a_lot", "feeling": "disliked"}
    say(
        "Way too drying, no more Barolo",
        aspect("axis", "Way too drying", "tannin", strength="strong", **much),
        aspect("place", "no more Barolo", "Barolo", feeling="disliked"),
        about="too drying",
    )
    say("I like Merlot, I think", aspect("grape", "I like Merlot", "Merlot", sureness="likely"))
    less = {"amount": "a_little", "than": wine_ids["old favourite"], "feeling": "disliked"}
    say(
        "A bit less flinty than the Essai", aspect("word", "less flinty", "flinty", **less), about="sparkling"
    )
    remarks.take_back(lake, say("Awful", aspect("whole", "Awful", feeling="disliked"), about="taken back"))
    guest = {"meant_for": "someone_else", "kind": "request"}
    say("She loves it", aspect("whole", "She loves it", strength="strong"), about="for a guest", **guest)
    origins.say(lake, "subscription", "from the club", winery="Brumble")
    origins.say(lake, "chosen", "picked it myself", wine_ids=[wine_ids["chosen"]])

    def no_model(*_: Any, **__: Any) -> None:
        raise embeddings.ModelMissing("not needed here")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(embeddings, "_model", no_model)
        warehouse.build(lake, date(2026, 6, 1))
    with warehouse.connect(lake) as con:
        taste = Taste.load(con)
        assert taste
        yield Said(con, taste, wine_ids)


def test_a_leaning_is_the_weighted_mean_of_what_was_said_held_back_by_doubt(said: Said):
    # Said twice, both plain: (1 + 1) / (1 + 1 + 1). "Not flinty enough" speaks for flint.
    flinty = said.leaning("word", "flinty", None)
    assert flinty and (flinty["lean"], flinty["said_for"], len(flinty["speaks_for"])) == (0.667, 2.0, 2)
    # A strong word (1.5) about the red in front of them, and the typical Barolo with half the weight of a plain one.
    sql = "SELECT average_vector[4] AS average, spread_vector[4] AS spread FROM mart_palate WHERE wine_kind = 'red'"
    [typical] = queries.rows(said.con, sql)
    barolo = ontology.style("it-piedmont-langhe-barolo", [], "red")
    merlot = ontology.style(None, ["merlot"], "red")
    assert barolo and merlot
    apart = [(s["tannin"] - typical["average"]) / typical["spread"] for s in (barolo, merlot)]
    tannin = said.leaning("axis", "tannin", "red")
    wanted = (-1.5 - 0.5 * apart[0] + 0.3 * apart[1]) / (1.5 + 0.5 + 0.3 + 3)
    assert tannin and tannin["lean"] == pytest.approx(wanted, abs=0.001)
    assert (tannin["said_against"], tannin["said_for"]) == (1.5, 0.0)


def test_red_white_and_the_rest_are_apart(said: Said):
    assert said.leaning("axis", "tannin", "red") and said.leaning("place", "it-piedmont-langhe-barolo", "red")
    assert said.leaning("place", "it-piedmont-langhe-barolo", "white") is None
    # They love a white of the place. Its red gets nothing from that.
    red = said.fit("red of the place")
    white = said.fit("favourite")
    assert red and white and abs(red.score) < 0.5 < white.score
    assert not any("Meursault" in w for w in red.why)


def test_a_place_shares_with_its_neighbours_and_a_country_does_not(said: Said):
    leans = [
        said.leaning("place", p, "white")
        for p in ("fr-burgundy-chablis", "fr-burgundy-petit-chablis", "fr-loire")
    ]
    assert leans[0] and leans[1] and leans[0]["lean"] > leans[1]["lean"] > 0 and leans[2] is None


@pytest.mark.parametrize("name", ["sent", "taken back", "for a guest", "next year"])
def test_what_was_sent_taken_back_or_meant_for_others_is_no_opinion(said: Said, name: str):
    """Nor is a wine they said nothing about."""
    assert said.leaning("wine", said.wine_ids[name], "red" if name == "sent" else "white") is None


def test_a_wine_chosen_on_purpose_counts_a_little_and_is_never_said_to_be_liked(said: Said):
    chosen = said.leaning("wine", said.wine_ids["chosen"], "white")
    assert chosen and (chosen["said_for"], chosen["inferred_for"]) == (0.0, 0.3)
    came = queries.rows(said.con, "SELECT came_by, said_of FROM fct_bottle_origins ORDER BY came_by")
    assert came == [
        {"came_by": "chosen", "said_of": "wine"},
        {"came_by": "subscription", "said_of": "winery"},
    ]
    fit = said.fit("chosen")
    assert fit and fit.why[0] == "You chose it yourself: “picked it myself”."


def test_a_later_favourite_takes_the_place_of_the_first_which_stays_loved(said: Said):
    now, before = said.fit("favourite"), said.fit("old favourite")
    assert now and before
    assert now.why[0] == "It is your favourite so far: “My new favourite”."
    assert before.why[0] == "You loved it: “This beats everything”."


def test_every_reason_rests_on_their_own_words(said: Said):
    fits = {name: said.fit(name) for name in ("too drying", "next year", "sparkling")}
    drying, other_year, sparkling = (fit.why if fit else () for fit in fits.values())
    assert set(drying[:2]) == {
        "Barolo is not for you: “no more Barolo”.",
        "For a red it is probably firm, with a drying grip. Far too much drying grip for you: “Way too drying”.",
    }
    assert other_year[0] == (
        "It is by the winery of 2021 Mas Essai Chablis. You loved that one: “This beats everything”."
    )
    assert (
        "It is less “flinty” than 2021 Mas Essai Chablis, and you'd want more: “less flinty”." in sparkling[0]
    )


NOW: dict[str, Any] = {"is_earlier_favourite": False, "than": None, "amount": None}
MERLOT = aspect("grape", "I like Merlot", "merlot", direction=1, subject=None, wine_ids=[], **NOW)
OLD: dict[str, Any] = NOW | {
    "direction": -1,
    "subject": "2001 Quillo",
    "wine_ids": ["old"],
    "about_kind": "wine",
}
LOATHED = aspect("whole", "Horrible stuff", feeling="disliked", **OLD)
OF_WINERY = LOATHED | {"subject": "Quillo", "about_kind": "winery"}


@pytest.mark.parametrize(
    ("about", "side", "speaks_for", "said_so", "reason"),
    [
        (
            "body",
            1,
            True,
            MERLOT,
            "For a red it is probably full and weighty, like Merlot. You like Merlot: “I like Merlot”.",
        ),
        (
            "body",
            -1,
            False,
            MERLOT,
            "For a red it is probably light, unlike Merlot. You like Merlot: “I like Merlot”.",
        ),
        (
            "oak_level",
            1,
            False,
            LOATHED,
            "For a red it is probably oaky, like 2001 Quillo. You didn't like that one: “Horrible stuff”.",
        ),
        (
            "oak_level",
            -1,
            True,
            LOATHED,
            "For a red it is probably nearly free of oak, unlike 2001 Quillo. You didn't like that one: “Horrible stuff”.",
        ),
        (
            "winery",
            1,
            False,
            LOATHED,
            "It is by the winery of 2001 Quillo. You didn't like that one: “Horrible stuff”.",
        ),
        ("winery", 1, False, OF_WINERY, "You didn't like Quillo: “Horrible stuff”."),
    ],
)
def test_a_reason_says_what_two_wines_have_in_common(
    about: str, side: int, speaks_for: bool, said_so: Any, reason: str
):
    assert phrases.reason(about, side, speaks_for, said_so, {"colour": "red", "wine_id": "new"}) == reason


def test_nothing_is_made_up_where_nothing_bears_on_a_wine(said: Said):
    assert said.taste.fit({"colour": None, "producer": "Quillo"}) is None
    assert said.taste.fit({"colour": "rose", "producer": "Nobody they know"}) is None
    axes = dict.fromkeys(ontology.axes(), 3.0)
    known, likely = (
        said.taste.fit({"colour": "white", **axes, "is_likely": is_likely}) for is_likely in (False, True)
    )
    assert known and likely and known.score == likely.score and known.known > likely.known


def test_the_sql_ranks_as_the_python_does(said: Said):
    columns = {c: c for c in ("wine_id", "colour", "is_sparkling", "appellation_id", *ontology.axes())}
    columns |= {"producer": "lower(producer)", "grape_id": "CASE WHEN len(grapes) = 1 THEN grapes[1] END"}
    scores = dict(said.con.sql(f"SELECT wine_id, {said.taste.fit_sql(columns)} FROM dim_wines").fetchall())
    assert len(scores) == len(WINES)
    for name, wine_id in said.wine_ids.items():
        fit = said.fit(name)
        assert scores[wine_id] == (pytest.approx(fit.score, abs=1e-3) if fit else None), name
    unknown = said.taste.fit_sql({"colour": "NULL::VARCHAR", "producer": "'quillo'"})
    assert said.con.execute(f"SELECT {unknown}").fetchone() == (None,)


def test_what_was_said_of_a_winery_and_its_wines_is_found_by_its_name(said: Said):
    assert {a["quote"] for a in said.taste.said_about("MAS ESSAI")} == {"This beats everything", "so flinty"}
    assert said.taste.said_about("Brumble") == []


def test_without_a_word_there_is_no_profile(tables: Any):
    assert Taste.load(tables()) is None
