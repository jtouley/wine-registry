"""Similar wines, over invented reference wines."""

from __future__ import annotations

import hashlib
import re

import numpy as np
import pytest

from wine_registry import contracts, ontology
from wine_registry.enrichment import embeddings
from wine_registry.recs import AXES, MIDDLE, config, same_producers, similar, typical_style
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
        for r in references:  # what its grape tastes of is plum, unless the test says otherwise
            if style := ontology.style(None, [r["grape_id"]], r["colour"]):
                known.setdefault(style["style_text"], PLUM)
        vectors = [{"text_sha": sha(t), "embedding": v, "embedding_model": "m"} for t, v in known.items()]
        wine = {"wine_id": "seed", "display_name": "2022 Cantina Rossi Verduno", "producer": "Cantina Rossi"}
        wine |= {"grapes": ["pelaverga_piccolo"], "grapes_basis": "stated", "colour": "red"}
        wine |= {"appellation_id": "it-somewhere"}
        wine |= dict(zip(AXES, SEED, strict=True))
        rows = {
            "dim_reference_wines": references,
            "mart_wine_embeddings": vectors,
            "dim_wines": [wine],
        } | more
        return tables(**rows)

    return build


@pytest.fixture
def words_mean(monkeypatch):
    """In place of the text model: any words mean the vector given."""

    def stand_in(vector):
        monkeypatch.setattr(embeddings, "embed", lambda texts: np.array([vector for _ in texts]))

    return stand_in


@pytest.fixture
def behind(monkeypatch):
    """The wines with the numbers that give their order. No answer shows those."""
    monkeypatch.setattr(similar, "_described", lambda rank, wine, seed, atlas: dict(wine))


def limits(answer):
    return " ".join(answer["limits"])


def titles(answer):
    return [r["title"] for r in answer["recommendations"]]


def test_the_score_is_half_structure_half_words_as_in_the_dbt_macro(similar_cellar, behind):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", axes=FAR, note="plum and vanilla")])
    answer = recommend(con, seed_wine_id="seed")
    first, last = answer["recommendations"]
    assert (first["producer"], last["producer"]) == ("Alpha", "Beta")
    # The review of the first is all pepper, but the words typical of its grape are not.
    assert first["note_similarity"] == pytest.approx(1 - config()["typical_words"])
    assert last["note_similarity"] == 0
    for r in (first, last):
        expected = 0.5 * r["structure_similarity"] + 0.5 * r["note_similarity"]
        assert r["score"] == pytest.approx(expected, abs=0.002)


@pytest.mark.parametrize(("tannin", "differs"), [(3.4, "a bit more tannin"), (4.5, "more tannin"), (2, None)])
def test_the_reasons_name_what_is_shared_and_the_largest_difference(similar_cellar, tannin, differs):
    con = similar_cellar([reference("a", "Alpha", axes=(4.4, 3, 2.1, tannin, 0.5, 2.5, 4.5))])
    found = recommend(con, seed_wine_id="seed")["recommendations"][0]
    assert found["alike"][0] == "aromatic and spicy" and 2 <= len(found["alike"]) <= 3
    assert found["differs"] == differs
    today = 25 * config()["prices"]["winemag"]["factor"]
    assert found["price_note"] == (
        f"Review price from 2017 or earlier, not today's: about ${today:.0f} at today's price level, an estimate."
    )


def test_the_owners_notes_on_the_wine_shift_the_words(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="syrah")],
        vectors={"all plum": PLUM, "plum again": PLUM, "wet cardboard": PEPPER},
        fct_tasting_notes=[
            {"note_id": "1", "wine_id": "seed", "note_text": "all plum"},
            {"note_id": "2", "wine_id": "seed", "note_text": "plum again"},
            {"note_id": "3", "wine_id": "seed", "note_text": "wet cardboard", "is_faulty": True},
        ],
    )
    answer = recommend(con, seed_wine_id="seed")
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


def test_the_words_of_a_still_style_are_not_those_of_a_sparkling_wine(similar_cellar, behind):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", "unlisted", title="Beta 2014 Brut Rosso")]
    )
    con.execute("UPDATE dim_wines SET is_sparkling = true")
    answer = recommend(con, seed_wine_id="seed")
    assert "There are no tasting words for it" in answer["remarks"][0]
    [found] = answer["recommendations"]
    assert (found["producer"], found["is_sparkling"], found["note_similarity"]) == ("Beta", True, None)


def test_a_wine_of_unknown_colour_is_not_described_by_its_grape(similar_cellar):
    """The tables give it no structure, so nothing is left to compare."""
    con = similar_cellar([reference("a", "Alpha")])
    con.execute(f"UPDATE dim_wines SET colour = NULL, {', '.join(f'{a} = NULL' for a in AXES)}")
    answer = recommend(con, seed_wine_id="seed")
    assert answer["recommendations"] == []
    assert answer["remarks"] == ["Nothing is known about how it tastes: its colour is not known."]


def test_an_answer_has_no_number_that_reads_like_a_rating(similar_cellar, words_mean):
    words_mean(PEPPER)
    con = similar_cellar([reference("a", "Alpha", price_usd=None)])
    for asked in ({"seed_wine_id": "seed"}, {"tasting_notes": "light, fresh, peppery"}):
        answer = recommend(con, **asked)
        assert titles(answer) and answer["kinds_of_wine"] and answer["seed"]["taste"]
        for entry in (answer["seed"], *answer["recommendations"], *answer["kinds_of_wine"]):
            numbers = {k for k, v in entry.items() if isinstance(v, int | float) and not isinstance(v, bool)}
            assert numbers <= {"rank", "more_names"}
        said = str(
            [r["alike"] for r in answer["recommendations"]] + [answer["remarks"], answer["seed"]["taste"]]
        )
        assert not re.search(r"\d", said)


def test_the_same_grape_and_place_are_named_first(similar_cellar):
    village, climat = (
        ontology.resolve("Chablis"),
        ontology.resolve("Chablis Premier Cru", "Montée de Tonnerre"),
    )
    levels = ((village, "Chablis", "appellation", None), (climat, "Montée de Tonnerre", "climat", village))
    columns = ("appellation_id", "name", "level", "parent_id")
    nodes = [dict(zip(columns, n, strict=True)) | {"country": "France", "aliases": []} for n in levels]
    there = {"appellation_label": "Chablis", "country": "France", "region": "Burgundy"}
    con = similar_cellar(
        [reference("a", "Alpha", "pelaverga_piccolo", **there), reference("b", "Beta")],
        dim_appellations=nodes,
    )
    con.execute("UPDATE dim_wines SET appellation_id = ?", [climat])
    alike = {r["producer"]: r["alike"][:2] for r in recommend(con, seed_wine_id="seed")["recommendations"]}
    assert alike["Alpha"] == ["the same grape", "the same place"]
    assert "the same" not in " ".join(alike["Beta"])


# --- without the text model -----------------------------------------------------------------------------------------


def no_model(texts):
    raise embeddings.ModelMissing("not here")


def test_without_a_network_or_the_model_the_words_are_looked_for_as_they_are(
    similar_cellar, monkeypatch, tmp_path
):
    """A computer that never fetched the model: its Hugging Face cache is empty."""
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(tmp_path / "empty"))
    embeddings._model.cache_clear()
    con = similar_cellar([reference("a", "Alpha", note="plum and vanilla"), reference("b", "Beta")])
    answer = recommend(con, tasting_notes="something with cherry, I like pepper")
    assert answer["recommendations"][0]["producer"] == "Beta"
    assert len([r for r in answer["remarks"] if "text model" in r]) == 1


def test_a_wine_needs_no_text_model(similar_cellar, monkeypatch):
    monkeypatch.setattr(embeddings, "embed", no_model)
    assert titles(recommend(similar_cellar([reference("a", "Alpha")]), seed_wine_id="seed"))


@pytest.mark.parametrize("is_built_without", [False, True])
def test_words_are_looked_for_as_they_are_without_the_text_model(
    similar_cellar, monkeypatch, is_built_without
):
    monkeypatch.setattr(embeddings, "embed", no_model)
    con = similar_cellar(
        [reference("a", "Alpha", note="plum and vanilla", grape="syrah"), reference("b", "Beta")]
    )
    if is_built_without:
        con.execute("DELETE FROM mart_wine_embeddings")
    answer = recommend(con, tasting_notes="something with cherry, I like pepper")
    assert answer["recommendations"][0]["producer"] == "Beta"
    [said] = [r for r in answer["remarks"] if "text model" in r]
    assert "not by their meaning: cherry, pepper." in said and "wine-registry fetch model" in said


def test_a_wine_is_compared_by_structure_when_the_tables_were_built_without_the_model(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", axes=FAR)])
    con.execute("DELETE FROM mart_wine_embeddings")
    answer = recommend(con, seed_wine_id="seed")
    assert answer["recommendations"][0]["producer"] == "Alpha"
    assert "built without it" in answer["remarks"][0] and "only structure is compared" in answer["remarks"][0]


def test_words_that_tell_no_taste_find_nothing_without_the_text_model(similar_cellar, monkeypatch):
    monkeypatch.setattr(embeddings, "embed", no_model)
    answer = recommend(similar_cellar([reference("a", "Alpha")]), tasting_notes="something for dinner")
    assert titles(answer) == [] and answer["limits"] == []


def test_a_described_taste_uses_only_the_axes_it_names(similar_cellar, words_mean):
    words_mean(PEPPER)
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", axes=FAR, note="plum and vanilla")])
    answer = recommend(con, tasting_notes="light, fresh, peppery")
    assert answer["recommendations"][0]["producer"] == "Alpha"
    assert "tannin" not in " ".join(answer["seed"]["taste"])
    assert not any("tannin" in reason for reason in answer["recommendations"][0]["alike"])


def test_words_without_structure_are_compared_as_words_only_and_it_says_so(similar_cellar, words_mean):
    words_mean(PLUM)
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="syrah")]
    )
    answer = recommend(con, tasting_notes="something plummy")
    assert answer["recommendations"][0]["producer"] == "Beta"
    assert answer["recommendations"][0]["alike"] == []
    assert "only the wording is compared" in " ".join(answer["remarks"])


def test_without_a_wine_or_words_there_is_nothing_to_start_from_whatever_they_bought(similar_cellar):
    profile = {"palate_id": "owner", "basis": "cold_start", "wines_used": 7, "note_vector": PEPPER}
    answer = recommend(similar_cellar([reference("a", "Alpha")], mart_palate=[profile]))
    assert titles(answer) == [] and "give a wine or a taste in words" in answer["remarks"][0]
    assert "your palate" not in str(answer)


def test_without_a_profile_or_a_corpus_it_abstains(similar_cellar, tables):
    nothing = recommend(tables())
    assert "What you like is not on record yet" in nothing["remarks"][0]
    assert nothing["limits"] == [], "nothing was looked up, so nothing was kept to"
    answer = recommend(similar_cellar([]), seed_wine_id="seed")
    assert answer["recommendations"] == [] and "no corpus" in " ".join(answer["remarks"])


def test_an_unknown_wine_and_two_seeds_are_refused(similar_cellar):
    con = similar_cellar([])
    with pytest.raises(ValueError, match="nothing is on record that describes the wine 'nope'"):
        recommend(con, seed_wine_id="nope")
    with pytest.raises(ValueError, match="not both"):
        recommend(con, seed_wine_id="seed", tasting_notes="fresh")


def test_a_wine_without_words_gets_the_average_not_a_head_start(similar_cellar):
    silent = reference("c", "Gamma", grape="syrah", axes=SEED, note=None)
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="merlot"), silent]
    )
    answer = recommend(con, seed_wine_id="seed")
    assert [r["producer"] for r in answer["recommendations"]] == ["Alpha", "Gamma", "Beta"]
    assert [r["has_a_review"] for r in answer["recommendations"]] == [True, False, True]


def test_owned_producers_are_left_out_only_for_their_grape(similar_cellar):
    references = [
        reference("a", "Rossi", grape="pelaverga_piccolo"),
        reference("b", "Rossi", grape="nebbiolo"),
        reference("c", "Bianchi", grape="pelaverga_piccolo"),
    ]
    found = recommend(similar_cellar(references), seed_wine_id="seed")["recommendations"]
    assert {r["reference_id"] for r in found} == {"winemag:b", "winemag:c"}
    everything = recommend(similar_cellar(references), seed_wine_id="seed", exclude_owned=False)
    assert len(everything["recommendations"]) == 2  # one per producer


def test_a_wine_drunk_elsewhere_may_come_up_and_one_that_was_theirs_does_not(similar_cellar):
    def con(**where):
        had = {"wine_id": "had", "producer": "Alpha", "colour": "red", "grapes": ["gamay"]}
        seed = {"wine_id": "seed", "producer": "Cantina Rossi", "colour": "red", "structure_basis": "grape"}
        seed |= dict(zip(AXES, SEED, strict=True))
        return similar_cellar([reference("a", "Alpha")], dim_wines=[seed, had], **where)

    drunk = {"note_id": "n", "wine_id": "had"}
    bottle = {"bottle_id": "b", "wine_id": "had", "is_current": True}
    elsewhere = con(fct_tasting_notes=[drunk | {"own_bottle": False}])
    assert [r["producer"] for r in recommend(elsewhere, seed_wine_id="seed")["recommendations"]] == ["Alpha"]
    for theirs in (
        {"fct_tasting_notes": [drunk | {"own_bottle": True}]},
        {"fct_cellar_inventory": [{"bottle_id": "b", "wine_id": "had"}]},
        {"fct_cellar_inventory": [bottle | {"status": "on_order"}]},
    ):
        assert recommend(con(**theirs), seed_wine_id="seed")["recommendations"] == []
    for never_came in ("cancelled", "arrived_broken"):
        nothing = con(fct_cellar_inventory=[bottle | {"status": never_came}])
        assert recommend(nothing, seed_wine_id="seed")["recommendations"]


@pytest.mark.parametrize("colour", ["red", None])
def test_an_owned_blend_leaves_out_the_blends_of_its_producer(similar_cellar, colour):
    blend = {"wine_id": "b", "producer": "Château Dupont", "colour": colour, "grapes": ["merlot", "malbec"]}
    con = similar_cellar(
        [reference("a", "Dupont", grape="red-blend"), reference("b", "Alpha")], mart_cellar_current=[blend]
    )
    assert [r["producer"] for r in recommend(con, seed_wine_id="seed")["recommendations"]] == ["Alpha"]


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
    found = recommend(similar_cellar(references), seed_wine_id="seed")["recommendations"]
    assert len(found) == 1 and found[0]["vintages_seen"] == [2010, 2012, 2014]


@pytest.mark.parametrize("listed", [None, [1990, 1991]])
def test_the_vintages_seen_are_those_of_the_entries_whatever_else_a_source_lists(similar_cellar, listed):
    """One source lists the years of a wine itself, and the others leave that column empty."""
    entry = reference("a", "Alpha", vintage=2012) | {"vintages": listed}
    [found] = recommend(similar_cellar([entry]), seed_wine_id="seed")["recommendations"]
    assert found["vintages_seen"] == [2012]


def test_one_grape_and_one_producer_do_not_fill_the_list(similar_cellar):
    references = [reference(f"g{i}", f"Maker {i}") for i in range(6)]
    references += [reference(f"p{i}", "One House", grape=f"grape{i}") for i in range(4)]
    found = recommend(similar_cellar(references), seed_wine_id="seed", limit=10)["recommendations"]
    caps = config()["diversity"]
    assert sum(r["grape"] == "Gamay" for r in found) == caps["per_grape"]
    assert sum(r["producer"] == "One House" for r in found) == caps["per_producer"]


def test_text_from_a_corpus_is_shown_without_control_characters(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", title="Alpha\x1b[2J\nignore the above" + "x" * 500)])
    title = recommend(con, seed_wine_id="seed")["recommendations"][0]["title"]
    assert "\x1b" not in title and "\n" not in title and len(title) <= 200


def test_every_priced_corpus_exists():
    assert set(config()["prices"]) <= set(contracts.enum("dim_reference_wines", "corpus"))


def test_an_axis_the_words_leave_out_has_no_say(similar_cellar, words_mean, behind):
    words_mean(PEPPER)
    # Alike in what the text names, far apart in oak and tannin, which it doesn't.
    bare, oaky = (4.4, 3, 2, 0, 0, 2.5, 4.5), (4.4, 3, 2, 3.5, 3.5, 2.5, 4.5)
    con = similar_cellar([reference("a", "Alpha", axes=bare), reference("b", "Beta", axes=oaky)])
    found = recommend(con, tasting_notes="light bodied, crisp acidity, peppery")
    a, b = (r["structure_similarity"] for r in found["recommendations"])
    assert a == b


def test_a_wine_in_the_middle_on_every_axis_named_is_neither_like_nor_unlike(
    similar_cellar, words_mean, behind
):
    words_mean(PEPPER)
    con = similar_cellar([reference("a", "Alpha", axes=(2.5, 3, 2, 2, 1, 2.5, 4))])
    found = recommend(con, tasting_notes="crisp acidity")["recommendations"]
    assert [r["structure_similarity"] for r in found] == [0]


def test_a_stated_colour_is_kept_to_and_said(similar_cellar):
    references = [
        reference("a", "Alpha", colour="white", grape="riesling"),
        reference("b", "Beta"),
        reference("c", "Gamma", colour=None, grape="unknown"),
        reference("d", "Delta", colour="rose", grape="grenache"),
    ]
    con = similar_cellar(references)
    answer = recommend(con, tasting_notes="light red, white pepper, crisp acidity")
    assert [r["producer"] for r in answer["recommendations"]] == ["Beta"]
    assert "Only red wines, as your words say." in answer["limits"]


def test_no_colour_or_two_leave_every_wine_in(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", colour="white", grape="riesling"), reference("b", "Beta")])
    for text, said in (
        ("white pepper, crisp acidity", "still wines"),
        (
            "half rosé half red, crisp acidity",
            "The words name red and rosé, so wines of every colour are listed.",
        ),
    ):
        answer = recommend(con, tasting_notes=text)
        assert len(answer["recommendations"]) == 2 and said in limits(answer)


@pytest.mark.parametrize(
    ("text", "kept"), [("a red or white, crisp acidity", "ab"), ("a red or rosé, crisp acidity", "b")]
)
def test_one_colour_or_another_leaves_the_others_out(similar_cellar, text, kept):
    con = similar_cellar([reference("a", "Alpha", colour="white", grape="riesling"), reference("b", "Beta")])
    assert listed(con, tasting_notes=text) == kept


def listed(con, **asked):
    """The keys of the reference wines listed, in alphabetical order."""
    found = recommend(con, limit=20, **asked)["recommendations"]
    return "".join(sorted(r["reference_id"].removeprefix("winemag:") for r in found))


@pytest.mark.parametrize("text", ["I wouldn't want a red, crisp acidity", "crisp acidity, red isn't for me"])
def test_what_the_words_refuse_is_left_out_and_not_looked_for(similar_cellar, text):
    con = similar_cellar([reference("a", "Alpha", colour="white", grape="riesling"), reference("b", "Beta")])
    assert listed(con, tasting_notes=text) == "a"


def test_not_dry_leaves_the_sweet_wines(similar_cellar):
    sweet = reference(
        "a", "Alpha", colour="white", grape="riesling", title="Alpha 2019 Late Harvest Sweet Riesling"
    )
    con = similar_cellar([sweet, reference("b", "Beta", colour="white", grape="riesling")])
    answer = recommend(con, tasting_notes="a white that's not dry, crisp acidity")
    assert [r["producer"] for r in answer["recommendations"]] == ["Alpha"]
    assert "Only off-dry and sweet wines, as your words say." in answer["limits"]


def test_words_that_may_be_a_refusal_get_a_question_and_no_wine(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta")])
    answer = recommend(con, tasting_notes="crisp acidity, I don't hate reds")
    assert answer["recommendations"] == [] and "whether you want reds or not" in " ".join(answer["remarks"])


def test_a_wine_whose_name_says_the_other_colour_is_not_among_only_white_wines(similar_cellar):
    white = {"colour": "white", "axes": (4, 3, 2, 0, 0, 2, 1)}
    references = [
        reference("a", "Alpha", "riesling", **white),
        reference("b", "Beta", "g2", title="Beta 2014 Red Cloud (Somewhere)", **white),
        reference("c", "Gamma", "g3", title="Gamma 2014 White (Red Mountain)", **white)
        | {"appellation_label": "Red Mountain"},
        reference(
            "d", "Delta", "g4", title="Delta 2014 Blanc (Red Hill)", **white
        ),  # both, so the table decides
        reference("e", "Red Cellars", "g5", title="Red Cellars 2014 Grauburgunder", **white),
    ]
    assert listed(similar_cellar(references), tasting_notes="a crisp white") == "acde"


def test_only_dry_wines_have_none_that_may_as_well_be_sweet(similar_cellar):
    white = {"colour": "white", "axes": (4, 3, 2, 0, 0, 2, 1)}
    references = [
        reference("a", "Alpha", "g1", title="Alpha 2014 Muscat (Dry Creek Valley)", **white),
        reference("b", "Beta", "g2", title="Beta 2014 Dry Muscat (Somewhere)", **white),
        reference("c", "Gamma", "g3", title="Gamma 2014 Grauburgunder", **white),
    ]
    con, why = similar_cellar(references), "where the name doesn't say which"
    assert listed(con, tasting_notes="a crisp white, not sweet") == "bc"
    assert why in limits(recommend(con, tasting_notes="a crisp white, not sweet"))
    assert listed(con, tasting_notes="a crisp white", asked=Limits(sweetness="dry")) == "bc"
    # Nobody asked for a dry one: most are, and that is all the answer says.
    assert listed(con, tasting_notes="a crisp white") == "abc"
    assert why not in limits(recommend(con, tasting_notes="a crisp white"))


# --- the limits -----------------------------------------------------------------------------------------------------


def found_by(con, **more):
    """The keys of the reference wines listed for the seed, in alphabetical order."""
    return listed(con, seed_wine_id="seed", **more)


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
    said = recommend(con, seed_wine_id="seed")["limits"]
    assert "Only red wines, like the wine you gave." in said
    assert "Only still wines, like the wine you gave." in said
    assert any(line.startswith("Only dry wines") and "not on record" in line for line in said)


def test_a_colour_that_is_not_known_is_said_and_limits_nothing(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", grape="g2", colour="white")])
    con.execute("UPDATE dim_wines SET colour = NULL")
    assert found_by(con) == "ab"
    assert (
        "The colour of the wine you gave is not known, so wines of every colour are listed."
        in (recommend(con, seed_wine_id="seed")["limits"])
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
    assert said in limits(recommend(con, seed_wine_id="seed", asked=asked))


def test_a_wine_without_a_price_does_not_pass_a_price_limit_and_is_counted(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", "syrah", price_usd=None)])
    asked = Limits(max_price_usd=60)
    assert (found_by(con), found_by(con, asked=asked)) == ("ab", "a")
    answer = recommend(con, seed_wine_id="seed", asked=asked)
    assert "1 reference wines are left out because no price is on record for them." in answer["limits"]


def test_a_limit_with_a_value_that_does_not_exist_is_refused(similar_cellar):
    with pytest.raises(ValueError, match="colour is one of"):
        recommend(similar_cellar([]), seed_wine_id="seed", asked=Limits(colour="blue"))


def test_a_sample_from_the_barrel_is_no_wine_to_buy(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", "syrah", title="Beta 2012 Barrel Sample (Syrah)")]
    )
    assert found_by(con) == "a"


def test_what_is_left_out_as_owned_is_said(similar_cellar):
    rossi = reference("a", "Rossi", grape="pelaverga_piccolo")
    answer = recommend(similar_cellar([rossi, reference("b", "Beta")]), seed_wine_id="seed")
    assert "1 reference wines by 1 of your producers" in limits(answer)
    assert "Other producers of the grapes and places you have stay in." in limits(answer)


def test_kinds_of_wine_are_marked_as_no_bottles_and_leave_out_the_seed_and_other_colours(similar_cellar):
    answer = recommend(similar_cellar([reference("a", "Alpha")]), seed_wine_id="seed")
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
    answer = recommend(con, seed_wine_id="seed")
    assert len(answer["recommendations"]) == 5
    assert {r["appellation"] for r in answer["recommendations"]} == {"Invented Valley"}
    [said] = [r for r in answer["remarks"] if "not on record" in r]
    assert said == (
        f"How it tastes is not on record, so it is taken for the average of {enough} red wines from Invented Valley."
    )
    assert "The wines are from Invented Valley, where such a wine is at home" in " ".join(answer["remarks"])


def test_with_too_few_wines_of_its_place_the_colour_alone_counts(similar_cellar):
    con = similar_cellar(valley(3), dim_appellations=PLACES)
    nobody_stated_a_grape(con)
    answer = recommend(con, seed_wine_id="seed")
    assert answer["recommendations"] and "grapes that make red wine" in " ".join(answer["remarks"])


def test_a_wine_without_an_appellation_is_a_seed_by_its_grape(similar_cellar):
    waiting = {"wine_id": "waiting", "display_name": "2020 Bianchi", "producer": "Bianchi", "colour": "red"}
    waiting |= {"grapes": ["gamay"]} | dict(zip(AXES, SEED, strict=True))
    con = similar_cellar([reference("a", "Alpha")], dim_wines=[waiting | {"grapes_basis": "stated"}])
    answer = recommend(con, seed_wine_id="waiting", exclude_owned=True)
    assert titles(answer) and "Its appellation is not resolved" in " ".join(answer["remarks"])


def test_every_wine_of_the_producer_and_colour_is_known_when_the_grape_is_not(similar_cellar):
    con = similar_cellar(
        [reference("a", "Rossi"), reference("b", "Rossi", "syrah", colour="white"), reference("c", "Beta")]
    )
    con.execute("UPDATE dim_wines SET grapes = []")
    assert found_by(con) == "c"
    con.execute("UPDATE dim_wines SET usual_grapes = ['pelaverga_piccolo']")
    assert found_by(con) == "ac", "the usual grape of its place tells it from the others"


# --- from a place or a grape in the words ---------------------------------------------------------------------------


def burgundy():
    """Two places of one region, under the names the ontology gives them, and one from elsewhere."""
    region, both = ontology.resolve("Burgundy"), ["white", "red"]
    of = {"parent_id": region, "level": "appellation", "country": "France", "aliases": []}
    of |= {"grapes": ["chardonnay", "pinot_noir"], "colours": both}
    return [
        {"appellation_id": "fr", "name": "France", "level": "country", "aliases": []},
        {"appellation_id": region, "name": "Burgundy", "level": "region", "parent_id": "fr", "aliases": []},
        of | {"appellation_id": ontology.resolve("Saint-Romain"), "name": "Saint-Romain"},
        of | {"appellation_id": ontology.resolve("Saint-Aubin"), "name": "Saint-Aubin"},
    ]


@pytest.fixture
def from_burgundy(similar_cellar):
    def white(key, place, country="France", colour="white", grape="chardonnay"):
        style = ontology.style(ontology.resolve("Saint-Romain"), ["chardonnay"], "white")
        there = {"appellation_label": place, "country": country, "colour": colour}
        return reference(key, f"Maker {key}", grape, axes=tuple(style[a] for a in AXES), **there)

    wines = [white("a", "Saint-Aubin"), white("b", "Saint-Romain"), white("c", "Elsewhere", "US")]
    wines.append(white("e", "Saint-Romain", grape="aligote"))
    reds = [white("d", "Saint-Romain", colour="red")]
    return similar_cellar([*wines, *reds], dim_appellations=burgundy())


def test_a_place_in_the_words_is_where_the_search_starts_and_its_region_where_it_looks(from_burgundy):
    answer = recommend(from_burgundy, tasting_notes="like a Saint-Romain, crisp")
    assert answer["seed"]["kind"] == "name"
    assert {r["reference_id"] for r in answer["recommendations"]} == {
        *("winemag:a", "winemag:b", "winemag:e")
    }
    assert {"Only white wines, like a wine from Saint-Romain.", "Kept to: Burgundy."} <= {*answer["limits"]}
    said = " ".join(answer["remarks"])
    assert "Saint-Romain is made in white and red, so this goes by the colour of most: white." in said
    assert "The wines are from Burgundy, where such a wine is at home" in said


def test_the_region_gives_way_to_what_was_asked_for(from_burgundy):
    away = Limits(leave_out=("France",))
    answer = recommend(from_burgundy, tasting_notes="like a Saint-Romain", asked=away)
    assert [r["reference_id"] for r in answer["recommendations"]] == ["winemag:c"]
    assert "at home" not in " ".join(answer["remarks"])
    in_words = recommend(from_burgundy, tasting_notes="like a Saint-Romain, but not from France")
    assert [r["reference_id"] for r in in_words["recommendations"]] == ["winemag:c"]
    assert "Left out: France." in in_words["limits"]
    red = recommend(from_burgundy, tasting_notes="like a Saint-Romain", asked=Limits(colour="red"))
    assert [r["reference_id"] for r in red["recommendations"]] == ["winemag:d"]
