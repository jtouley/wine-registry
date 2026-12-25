"""Similar wines, over invented reference wines."""

from __future__ import annotations

import hashlib

import pytest

from wine_registry import contracts, ontology
from wine_registry.recs import AXES, MIDDLE, config, same_producers, typical_style
from wine_registry.recs.reference import Limits
from wine_registry.recs.similar import recommend

pytestmark = pytest.mark.usefixtures(
    "lake"
)  # an empty one: the settings are the repository's, not the owner's

SEED = (4.5, 3, 2, 2, 0.5, 2.5, 5)  # light, fresh, peppery red
CLOSE = (4.4, 3, 2.1, 2.2, 0.5, 2.5, 4.5)
FAR = (2, 1.5, 4.5, 4.5, 4, 4.5, 2)
PEPPER, PLUM = [1.0] + [0.0] * 255, [0.0, 1.0] + [0.0] * 254


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def seed_words():
    """What the ontology says a wine like the seed tastes of."""
    return ontology.style(None, ["pelaverga_piccolo"], "red")["style_text"]


def reference(key, producer, grape="gamay", axes=CLOSE, note="pepper and cherry", **more):
    vector = [v - MIDDLE for v in axes]
    return (
        {"reference_id": f"winemag:{key}", "corpus": "winemag", "producer": producer, "grape_id": grape}
        | {"title": f"{producer} 2014 Cuvée {key} ({grape})", "variety": grape.title(), "colour": "red"}
        | {"vintage": 2014, "price_usd": 25.0, "structure_basis": "grape", "structure_vector": vector}
        | {"note_text": note, "text_sha": note and sha(note)}
        | dict(zip(AXES, axes, strict=True))
        | more
    )


@pytest.fixture
def similar_cellar(tables):
    def build(references, vectors=None, **more):
        known = {"pepper and cherry": PEPPER, "plum and vanilla": PLUM, seed_words(): PEPPER} | (
            vectors or {}
        )
        embeddings = [{"text_sha": sha(t), "embedding": v, "embedding_model": "m"} for t, v in known.items()]
        wine = {"wine_id": "seed", "display_name": "2022 Cantina Rossi Verduno", "producer": "Cantina Rossi"}
        wine |= {"grapes": ["pelaverga_piccolo"], "grapes_basis": "stated", "colour": "red"}
        wine |= {"appellation_id": "it-somewhere"}
        wine |= dict(zip(AXES, SEED, strict=True))
        rows = {
            "dim_reference_wines": references,
            "mart_wine_embeddings": embeddings,
            "dim_wines": [wine],
        } | more
        return tables(**rows)

    return build


def words(text):
    """In place of the model: what the seed's grape tastes of is pepper, any other text is plum."""
    return PEPPER if text == seed_words() else PLUM


def limits(answer):
    return " ".join(answer["limits"])


def titles(answer):
    return [r["title"] for r in answer["recommendations"]]


def test_the_score_is_half_structure_half_words_as_in_the_dbt_macro(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", axes=FAR, note="plum and vanilla")])
    answer = recommend(con, seed_wine_id="seed", embed=words)
    first, last = answer["recommendations"]
    assert (first["producer"], last["producer"]) == ("Alpha", "Beta")
    # The review of the first is all pepper, but the words typical of its grape are not.
    assert first["note_similarity"] == pytest.approx(1 - config()["typical_words"])
    assert last["note_similarity"] == 0
    for r in (first, last):
        expected = 0.5 * r["structure_similarity"] + 0.5 * r["note_similarity"]
        assert r["score"] == pytest.approx(expected, abs=0.002)


def test_the_reasons_name_what_is_shared_and_the_largest_difference(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", axes=(4.4, 3, 2.1, 3.5, 0.5, 2.5, 4.5))])
    found = recommend(con, seed_wine_id="seed", embed=words)["recommendations"][0]
    assert found["alike"][0] == "aromatic and spicy (5.0 and 4.5)"
    assert 2 <= len(found["alike"]) <= 3
    assert found["differs"] == "more tannin (3.5 against 2.0)"
    today = 25 * config()["prices"]["winemag"]["factor"]
    assert found["price_note"] == (
        f"Review price from 2017 or earlier, not today's: about ${today:.0f} at today's price level, an estimate."
    )


def test_the_owners_notes_on_the_wine_shift_the_words(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="syrah")],
        vectors={"all plum": PLUM, "plum again": PLUM},
        fct_tasting_notes=[
            {"note_id": "1", "wine_id": "seed", "note_text": "all plum"},
            {"note_id": "2", "wine_id": "seed", "note_text": "plum again"},
        ],
    )
    answer = recommend(con, seed_wine_id="seed", embed=words)
    assert answer["recommendations"][0]["producer"] == "Beta"
    assert "2 of your own notes" in " ".join(answer["remarks"])


@pytest.mark.parametrize(
    ("place", "grapes", "sparkling", "found"),
    [
        ("Chablis", ["chardonnay"], None, "Chablis"),
        ("Chablis", ["chardonnay"], False, "Chablis"),
        ("Chablis", ["chardonnay"], True, None),
        ("Champagne", ["chardonnay"], True, "Champagne"),
        ("Champagne", ["chardonnay"], False, "chardonnay"),
        (None, ["chardonnay", "glera"], True, "glera"),
        (None, ["glera", "chardonnay"], False, "chardonnay"),
    ],
)
def test_a_style_is_only_that_of_the_same_kind_of_wine(place, grapes, sparkling, found):
    style = typical_style(ontology.resolve(place), grapes, "white", sparkling)
    assert (style and style["scope_id"]) == (ontology.resolve(found) or found)


def test_the_words_of_a_still_style_are_not_those_of_a_sparkling_wine(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", "unlisted", title="Beta 2014 Brut Rosso")]
    )
    con.execute("UPDATE dim_wines SET is_sparkling = true")
    answer = recommend(con, seed_wine_id="seed", embed=words)
    assert "There are no tasting words for it" in answer["remarks"][0]
    [found] = answer["recommendations"]
    assert (found["producer"], found["is_sparkling"], found["note_similarity"]) == ("Beta", True, None)


def test_a_wine_of_unknown_colour_is_not_described_by_its_grape(similar_cellar):
    """The tables give it no structure, so nothing is left to compare."""
    con = similar_cellar([reference("a", "Alpha")])
    con.execute(f"UPDATE dim_wines SET colour = NULL, {', '.join(f'{a} = NULL' for a in AXES)}")
    answer = recommend(con, seed_wine_id="seed", embed=words)
    assert answer["recommendations"] == []
    assert answer["remarks"] == ["Nothing is known about how it tastes: its colour is not known."]


def test_a_text_that_has_no_vector_yet_is_embedded(similar_cellar):
    seen = []
    con = similar_cellar([reference("a", "Alpha")])
    con.execute("DELETE FROM mart_wine_embeddings WHERE text_sha = ?", [sha(seed_words())])
    recommend(con, seed_wine_id="seed", embed=lambda text: seen.append(text) or PEPPER)
    assert seen[0] == seed_words()


def test_a_described_taste_uses_only_the_axes_it_names(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", axes=FAR, note="plum and vanilla")])
    answer = recommend(con, tasting_notes="light, fresh, peppery", embed=lambda _: PEPPER)
    assert answer["recommendations"][0]["producer"] == "Alpha"
    assert answer["seed"]["axes"]["tannin"] is None
    assert not any("tannin" in reason for reason in answer["recommendations"][0]["alike"])


def test_words_without_structure_are_compared_as_words_only_and_it_says_so(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="syrah")]
    )
    answer = recommend(con, tasting_notes="something plummy", embed=lambda _: PLUM)
    assert answer["recommendations"][0]["producer"] == "Beta"
    assert answer["recommendations"][0]["structure_similarity"] is None
    assert "only the wording is compared" in " ".join(answer["remarks"])


def test_what_the_owner_likes_is_the_seed_when_nothing_is_given_but_never_what_they_bought(similar_cellar):
    profile = {"palate_id": "owner", "basis": "scored_tastings", "wines_used": 7, "note_vector": PEPPER}
    profile |= {"structure_vector": [v - MIDDLE for v in SEED]} | dict(zip(AXES, SEED, strict=True))
    liked = recommend(similar_cellar([reference("a", "Alpha")], mart_palate=[profile]), embed=words)
    assert titles(liked) and liked["seed"]["name"] == "your palate"
    con = similar_cellar([reference("a", "Alpha")], mart_palate=[profile | {"basis": "cold_start"}])
    bought = recommend(con, embed=words)
    assert titles(bought) == [] and "your palate" not in str(bought)
    assert "What you like is not on record yet" in bought["remarks"][0]


def test_without_a_profile_or_a_corpus_it_abstains(similar_cellar, tables):
    nothing = recommend(tables(), embed=words)
    assert "What you like is not on record yet" in nothing["remarks"][0]
    assert nothing["limits"] == [], "nothing was looked up, so nothing was kept to"
    answer = recommend(similar_cellar([]), seed_wine_id="seed", embed=words)
    assert answer["recommendations"] == [] and "no corpus" in " ".join(answer["remarks"])


def test_an_unknown_wine_and_two_seeds_are_refused(similar_cellar):
    con = similar_cellar([])
    with pytest.raises(ValueError, match="take a wine_id from query_cellar"):
        recommend(con, seed_wine_id="nope")
    with pytest.raises(ValueError, match="not both"):
        recommend(con, seed_wine_id="seed", tasting_notes="fresh")


def test_a_wine_without_words_gets_the_average_not_a_head_start(similar_cellar):
    silent = reference("c", "Gamma", grape="syrah", axes=SEED, note=None)
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="merlot"), silent]
    )
    answer = recommend(con, seed_wine_id="seed", embed=words)
    assert [r["producer"] for r in answer["recommendations"]] == ["Alpha", "Gamma", "Beta"]
    assert [r["has_a_review"] for r in answer["recommendations"]] == [True, False, True]


def test_owned_producers_are_left_out_only_for_their_grape(similar_cellar):
    references = [
        reference("a", "Rossi", grape="pelaverga_piccolo"),
        reference("b", "Rossi", grape="nebbiolo"),
        reference("c", "Bianchi", grape="pelaverga_piccolo"),
    ]
    found = recommend(similar_cellar(references), seed_wine_id="seed", embed=words)["recommendations"]
    assert {r["reference_id"] for r in found} == {"winemag:b", "winemag:c"}
    everything = recommend(similar_cellar(references), seed_wine_id="seed", exclude_owned=False, embed=words)
    assert len(everything["recommendations"]) == 2  # one per producer


@pytest.mark.parametrize("colour", ["red", None])
def test_an_owned_blend_leaves_out_the_blends_of_its_producer(similar_cellar, colour):
    blend = {"wine_id": "b", "producer": "Château Dupont", "colour": colour, "grapes": ["merlot", "malbec"]}
    con = similar_cellar(
        [reference("a", "Dupont", grape="red-blend"), reference("b", "Alpha")], mart_cellar_current=[blend]
    )
    assert [r["producer"] for r in recommend(con, seed_wine_id="seed", embed=words)["recommendations"]] == [
        "Alpha"
    ]


def test_producer_names_are_compared_without_accents_case_and_common_words():
    others = ["DOMAINE LOUIS PERE ET FILS", "Louis", "Louise", "Louis Martin"]
    assert set(same_producers("Domaine Louis & Fils", others)) == {"DOMAINE LOUIS PERE ET FILS", "Louis"}
    assert same_producers("", others) == []


def test_vintages_of_one_wine_are_one_entry(similar_cellar):
    references = [
        reference(
            "a",
            "Alpha",
            title=f"Alpha {year} Vieilles Vignes (Gamay)",
            vintage=year,
            reference_id=f"winemag:{year}",
        )
        for year in (2012, 2010, 2014)
    ]
    found = recommend(similar_cellar(references), seed_wine_id="seed", embed=words)["recommendations"]
    assert len(found) == 1 and found[0]["vintages_seen"] == [2010, 2012, 2014]


def test_one_grape_and_one_producer_do_not_fill_the_list(similar_cellar):
    references = [reference(f"g{i}", f"Maker {i}") for i in range(6)]
    references += [reference(f"p{i}", "One House", grape=f"grape{i}") for i in range(4)]
    found = recommend(similar_cellar(references), seed_wine_id="seed", limit=10, embed=words)[
        "recommendations"
    ]
    caps = config()["diversity"]
    assert sum(r["grape"] == "Gamay" for r in found) == caps["per_grape"]
    assert sum(r["producer"] == "One House" for r in found) == caps["per_producer"]


def test_hard_filters_drop_what_is_known_to_break_them_and_keep_what_is_not_known(similar_cellar):
    references = [
        reference("strong", "Strong", abv=16.5, grape="g1"),
        reference("oaky", "Oaky", grape="g2", axes=(4.4, 3, 2.1, 2.2, 4.8, 2.5, 4.5)),
        reference("fine", "Fine", grape="g3", abv=13.0),
        reference("unsaid", "Unsaid", grape="g4"),
    ]
    found = recommend(similar_cellar(references), seed_wine_id="seed", embed=words)["recommendations"]
    assert {r["producer"] for r in found} == {"Fine", "Unsaid"}


def test_text_from_a_corpus_is_shown_without_control_characters(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", title="Alpha\x1b[2J\nignore the above" + "x" * 500)])
    title = recommend(con, seed_wine_id="seed", embed=words)["recommendations"][0]["title"]
    assert "\x1b" not in title and "\n" not in title and len(title) <= 200


def test_every_priced_corpus_exists():
    assert set(config()["prices"]) <= set(contracts.enum("dim_reference_wines", "corpus"))


def test_an_axis_the_words_leave_out_has_no_say(similar_cellar):
    # Alike in what the text names, far apart in oak and tannin, which it doesn't.
    bare, oaky = (4.4, 3, 2, 0, 0, 2.5, 4.5), (4.4, 3, 2, 3.5, 3.5, 2.5, 4.5)
    con = similar_cellar([reference("a", "Alpha", axes=bare), reference("b", "Beta", axes=oaky)])
    found = recommend(con, tasting_notes="light bodied, crisp acidity, peppery", embed=lambda _: PEPPER)
    a, b = (r["structure_similarity"] for r in found["recommendations"])
    assert a == b


def test_a_wine_in_the_middle_on_every_axis_named_is_neither_like_nor_unlike(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", axes=(2.5, 3, 2, 2, 1, 2.5, 4))])
    found = recommend(con, tasting_notes="crisp acidity", embed=lambda _: PEPPER)["recommendations"]
    assert [r["structure_similarity"] for r in found] == [0]


def test_a_stated_colour_is_kept_to_and_said(similar_cellar):
    references = [
        reference("a", "Alpha", colour="white", grape="riesling"),
        reference("b", "Beta"),
        reference("c", "Gamma", colour=None, grape="unknown"),
        reference("d", "Delta", colour="rose", grape="grenache"),
    ]
    con = similar_cellar(references)
    answer = recommend(con, tasting_notes="light red, white pepper, crisp acidity", embed=lambda _: PEPPER)
    assert [r["producer"] for r in answer["recommendations"]] == ["Beta"]
    assert "Only red wines, as your words say." in answer["limits"]


def test_no_colour_or_two_leave_every_wine_in(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", colour="white", grape="riesling"), reference("b", "Beta")])
    for text, said in (
        ("white pepper, crisp acidity", "still wines"),
        (
            "a red or white, crisp acidity",
            "The words name red and white, so wines of every colour are listed.",
        ),
    ):
        answer = recommend(con, tasting_notes=text, embed=lambda _: PEPPER)
        assert len(answer["recommendations"]) == 2 and said in limits(answer)


# --- the limits -----------------------------------------------------------------------------------------------------


def found_by(con, **more):
    """The keys of the reference wines listed for the seed, in alphabetical order."""
    answer = recommend(con, seed_wine_id="seed", limit=20, embed=words, **more)
    return "".join(sorted(r["reference_id"].removeprefix("winemag:") for r in answer["recommendations"]))


def test_by_default_the_colour_the_bubbles_and_the_sweetness_of_the_seed_are_kept(similar_cellar):
    references = [
        reference("a", "Alpha"),
        reference("b", "Beta", grape="g2", colour="white"),
        reference("c", "Gamma", grape="g3", title="Gamma 2014 Spumante Rosso"),
        reference("d", "Delta", grape="g4", title="Delta 2014 Passito Rosso"),
        reference("e", "Epsilon", grape="g5", colour=None),
    ]
    con = similar_cellar(references)
    assert found_by(con) == "a"
    said = recommend(con, seed_wine_id="seed", embed=words)["limits"]
    assert "Only red wines, like the wine you gave." in said
    assert "Only still wines, like the wine you gave." in said
    assert any(line.startswith("Only dry wines") and "not on record" in line for line in said)


def test_a_colour_that_is_not_known_is_said_and_limits_nothing(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", grape="g2", colour="white")])
    con.execute("UPDATE dim_wines SET colour = NULL")
    assert found_by(con) == "ab"
    assert (
        "The colour of the wine you gave is not known, so wines of every colour are listed."
        in (recommend(con, seed_wine_id="seed", embed=words)["limits"])
    )


@pytest.mark.parametrize(
    ("asked", "keys", "said"),
    [
        (Limits(only=("France",)), "ab", "Kept to: France."),
        (Limits(only=("Morgon",)), "a", "Kept to: Morgon."),
        (Limits(leave_out=("Morgon",)), "bc", "Left out: Morgon."),
        (Limits(leave_out=("syrah", "Spain")), "a", "Left out: syrah, Spain."),
        (Limits(colour="white"), "d", "Only white wines, as asked."),
        (Limits(max_price_usd=40), "ac", "At most $40, against the price in the review"),
        (Limits(only=("Atlantis",)), "", "Not known as a place or a grape"),
    ],
)
def test_a_limit_that_is_asked_for_is_kept_to_and_repeated(similar_cellar, asked, keys, said):
    references = [
        reference("a", "Alpha", appellation_label="Morgon", region="Beaujolais", country="France"),
        reference("b", "Beta", "syrah", appellation_label="Hermitage", country="France", price_usd=90.0),
        reference("c", "Gamma", "tempranillo", appellation_label="Rioja", country="Spain"),
        reference("d", "Delta", "riesling", colour="white", country="Germany"),
    ]
    con = similar_cellar(references)
    assert found_by(con, asked=asked) == keys
    assert said in limits(recommend(con, seed_wine_id="seed", asked=asked, embed=words))


def test_a_wine_without_a_price_does_not_pass_a_price_limit_and_is_counted(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", "syrah", price_usd=None)])
    asked = Limits(max_price_usd=60)
    assert (found_by(con), found_by(con, asked=asked)) == ("ab", "a")
    answer = recommend(con, seed_wine_id="seed", asked=asked, embed=words)
    assert "1 reference wines are left out because no price is on record for them." in answer["limits"]


def test_a_limit_with_a_value_that_does_not_exist_is_refused(similar_cellar):
    with pytest.raises(ValueError, match="colour is one of"):
        recommend(similar_cellar([]), seed_wine_id="seed", asked=Limits(colour="blue"), embed=words)


def test_a_sample_from_the_barrel_is_no_wine_to_buy(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", "syrah", title="Beta 2012 Barrel Sample (Syrah)")]
    )
    assert found_by(con) == "a"


def test_what_is_left_out_as_owned_is_said(similar_cellar):
    rossi = reference("a", "Rossi", grape="pelaverga_piccolo")
    answer = recommend(similar_cellar([rossi, reference("b", "Beta")]), seed_wine_id="seed", embed=words)
    assert "1 reference wines by 1 of your producers" in limits(answer)
    assert "Other producers of the grapes and places you have stay in." in limits(answer)


def test_kinds_of_wine_are_marked_as_no_bottles_and_leave_out_the_seed_and_other_colours(similar_cellar):
    answer = recommend(similar_cellar([reference("a", "Alpha")]), seed_wine_id="seed", embed=words)
    kinds = answer["kinds_of_wine"]
    assert kinds and {k["colour"] for k in kinds} == {"red"}
    assert "Pelaverga" not in " ".join(n for k in kinds for n in k["names"])
    assert "None is a bottle" in answer["kinds_note"]


# --- what is not known ----------------------------------------------------------------------------------------------


def nobody_stated_a_grape(con):
    con.execute(
        "UPDATE dim_wines SET grapes = [], grapes_basis = 'unknown', appellation_id = 'us-valley',"
        + ", ".join(f" {a} = NULL" for a in AXES)
    )


def valley(count):
    return [
        reference(f"v{i}", f"Maker {i}", f"g{i}", appellation_label="Invented Valley", country="US")
        for i in range(count)
    ]


PLACES = [
    {"appellation_id": "us-valley", "name": "Invented Valley", "parent_id": None, "aliases": []}
    | {"country": "US", "level": "appellation", "grapes": [], "colours": []}
]


def test_a_wine_whose_grape_nobody_stated_still_finds_wines_of_its_colour_and_place(similar_cellar):
    enough = config()["likely"]["min_wines"]
    elsewhere = reference("a", "Alpha", appellation_label="Elsewhere", country="France")
    con = similar_cellar([*valley(enough), elsewhere], dim_appellations=PLACES)
    nobody_stated_a_grape(con)
    answer = recommend(con, seed_wine_id="seed", embed=words)
    assert len(answer["recommendations"]) == 5
    assert {r["appellation"] for r in answer["recommendations"]} == {"Invented Valley"}
    [said] = [r for r in answer["remarks"] if "not on record" in r]
    assert said == (
        f"How it tastes is not on record, so it is taken for the average of {enough} red wines from Invented Valley and"
        " wines from Invented Valley are listed."
    )


def test_with_too_few_wines_of_its_place_the_colour_alone_counts(similar_cellar):
    con = similar_cellar(valley(3), dim_appellations=PLACES)
    nobody_stated_a_grape(con)
    answer = recommend(con, seed_wine_id="seed", embed=words)
    assert answer["recommendations"] and "grapes that make red wine" in " ".join(answer["remarks"])


def test_a_wine_without_an_appellation_is_a_seed_by_its_grape(similar_cellar):
    waiting = {"wine_id": "waiting", "display_name": "2020 Bianchi", "producer": "Bianchi", "colour": "red"}
    waiting |= {"grapes": ["gamay"]} | dict(zip(AXES, SEED, strict=True))
    con = similar_cellar([reference("a", "Alpha")], mart_cellar_current=[waiting])
    answer = recommend(con, seed_wine_id="waiting", embed=words)
    assert titles(answer) and "Its appellation is not resolved" in " ".join(answer["remarks"])


def test_every_wine_of_the_producer_and_colour_is_known_when_the_grape_is_not(similar_cellar):
    con = similar_cellar(
        [reference("a", "Rossi"), reference("b", "Rossi", "syrah", colour="white"), reference("c", "Beta")]
    )
    con.execute("UPDATE dim_wines SET grapes = []")
    assert found_by(con) == "c"
