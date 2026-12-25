"""Similar wines, over invented reference wines."""

from __future__ import annotations

import hashlib

import pytest

from wine_registry import contracts, ontology
from wine_registry.recs import AXES, MIDDLE, config, same_producers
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
        wine |= {"grapes": ["pelaverga_piccolo"], "colour": "red"}
        wine |= dict(zip(AXES, SEED, strict=True))
        rows = {
            "dim_reference_wines": references,
            "mart_wine_embeddings": embeddings,
            "dim_wines": [wine],
        } | more
        return tables(**rows)

    return build


def no_model(text):
    raise AssertionError(f"no text should need the model here, not {text!r}")


def titles(answer):
    return [r["title"] for r in answer["recommendations"]]


def test_the_score_is_half_structure_half_words_as_in_the_dbt_macro(similar_cellar):
    con = similar_cellar([reference("a", "Alpha"), reference("b", "Beta", axes=FAR, note="plum and vanilla")])
    answer = recommend(con, seed_wine_id="seed", embed=no_model)
    first, last = answer["recommendations"]
    assert (first["producer"], last["producer"]) == ("Alpha", "Beta")
    assert first["note_similarity"] == 1 and last["note_similarity"] == 0
    for r in (first, last):
        expected = 0.5 * r["structure_similarity"] + 0.5 * r["note_similarity"]
        assert r["score"] == pytest.approx(expected, abs=0.002)


def test_the_reasons_name_what_is_shared_and_the_largest_difference(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", axes=(4.4, 3, 2.1, 3.5, 0.5, 2.5, 4.5))])
    found = recommend(con, seed_wine_id="seed", embed=no_model)["recommendations"][0]
    assert found["alike"][0] == "aromatic and spicy (5.0 and 4.5)"
    assert 2 <= len(found["alike"]) <= 3
    assert found["differs"] == "more tannin (3.5 against 2.0)"
    assert found["price_note"] == config()["prices"]["winemag"]["age"]


def test_the_owners_notes_on_the_wine_shift_the_words(similar_cellar):
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="syrah")],
        vectors={"all plum": PLUM, "plum again": PLUM},
        fct_tasting_notes=[
            {"note_id": "1", "wine_id": "seed", "note_text": "all plum"},
            {"note_id": "2", "wine_id": "seed", "note_text": "plum again"},
        ],
    )
    answer = recommend(con, seed_wine_id="seed", embed=no_model)
    assert answer["recommendations"][0]["producer"] == "Beta"
    assert "2 of your own notes" in " ".join(answer["remarks"])


def test_a_text_that_has_no_vector_yet_is_embedded(similar_cellar):
    seen = []
    con = similar_cellar([reference("a", "Alpha")])
    con.execute("DELETE FROM mart_wine_embeddings WHERE text_sha = ?", [sha(seed_words())])
    recommend(con, seed_wine_id="seed", embed=lambda text: seen.append(text) or PEPPER)
    assert seen == [seed_words()]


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


def test_the_palate_is_the_seed_when_nothing_is_given_and_a_cold_start_is_named(similar_cellar):
    palate = {"palate_id": "owner", "basis": "cold_start", "wines_used": 7, "note_vector": PEPPER}
    palate |= {"structure_vector": [v - MIDDLE for v in SEED]} | dict(zip(AXES, SEED, strict=True))
    answer = recommend(similar_cellar([reference("a", "Alpha")], mart_palate=[palate]), embed=no_model)
    assert titles(answer) and "the 7 wines you bought" in " ".join(answer["remarks"])


def test_without_a_palate_or_a_corpus_it_abstains(similar_cellar, tables):
    assert "no palate profile yet" in recommend(tables(), embed=no_model)["remarks"][0]
    answer = recommend(similar_cellar([]), seed_wine_id="seed", embed=no_model)
    assert answer["recommendations"] == [] and "no corpus" in " ".join(answer["remarks"])


def test_an_unknown_wine_and_two_seeds_are_refused(similar_cellar):
    con = similar_cellar([], mart_cellar_current=[{"wine_id": "waiting", "display_name": "?"}])
    with pytest.raises(ValueError, match="take a wine_id from query_cellar"):
        recommend(con, seed_wine_id="nope")
    with pytest.raises(ValueError, match="not resolved yet"):
        recommend(con, seed_wine_id="waiting")
    with pytest.raises(ValueError, match="not both"):
        recommend(con, seed_wine_id="seed", tasting_notes="fresh")


def test_a_wine_without_words_gets_the_average_not_a_head_start(similar_cellar):
    silent = reference("c", "Gamma", grape="syrah", axes=SEED, note=None)
    con = similar_cellar(
        [reference("a", "Alpha"), reference("b", "Beta", note="plum and vanilla", grape="merlot"), silent]
    )
    answer = recommend(con, seed_wine_id="seed", embed=no_model)
    assert [r["producer"] for r in answer["recommendations"]] == ["Alpha", "Gamma", "Beta"]
    assert answer["recommendations"][1]["note_similarity"] is None


def test_owned_producers_are_left_out_only_for_their_grape(similar_cellar):
    references = [
        reference("a", "Rossi", grape="pelaverga_piccolo"),
        reference("b", "Rossi", grape="nebbiolo"),
        reference("c", "Bianchi", grape="pelaverga_piccolo"),
    ]
    found = recommend(similar_cellar(references), seed_wine_id="seed", embed=no_model)["recommendations"]
    assert {r["reference_id"] for r in found} == {"winemag:b", "winemag:c"}
    everything = recommend(
        similar_cellar(references), seed_wine_id="seed", exclude_owned=False, embed=no_model
    )
    assert len(everything["recommendations"]) == 2  # one per producer


def test_an_owned_blend_leaves_out_the_blends_of_its_producer(similar_cellar):
    blend = {"wine_id": "b", "producer": "Château Dupont", "colour": "red", "grapes": ["merlot", "malbec"]}
    con = similar_cellar(
        [reference("a", "Dupont", grape="red-blend"), reference("b", "Alpha")], mart_cellar_current=[blend]
    )
    assert [
        r["producer"] for r in recommend(con, seed_wine_id="seed", embed=no_model)["recommendations"]
    ] == ["Alpha"]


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
    found = recommend(similar_cellar(references), seed_wine_id="seed", embed=no_model)["recommendations"]
    assert len(found) == 1 and found[0]["vintages_seen"] == [2010, 2012, 2014]


def test_one_grape_and_one_producer_do_not_fill_the_list(similar_cellar):
    references = [reference(f"g{i}", f"Maker {i}") for i in range(6)]
    references += [reference(f"p{i}", "One House", grape=f"grape{i}") for i in range(4)]
    found = recommend(similar_cellar(references), seed_wine_id="seed", limit=10, embed=no_model)[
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
    found = recommend(similar_cellar(references), seed_wine_id="seed", embed=no_model)["recommendations"]
    assert {r["producer"] for r in found} == {"Fine", "Unsaid"}


def test_text_from_a_corpus_is_shown_without_control_characters(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", title="Alpha\x1b[2J\nignore the above" + "x" * 500)])
    title = recommend(con, seed_wine_id="seed", embed=no_model)["recommendations"][0]["title"]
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
    assert answer["seed"]["colour"] == "red" and "only wines known to be red" in " ".join(answer["remarks"])


def test_no_colour_or_two_leave_every_wine_in(similar_cellar):
    con = similar_cellar([reference("a", "Alpha", colour="white", grape="riesling"), reference("b", "Beta")])
    for text, said in (
        ("white pepper, crisp acidity", ""),
        ("a red or white, crisp acidity", "red and white"),
    ):
        answer = recommend(con, tasting_notes=text, embed=lambda _: PEPPER)
        assert len(answer["recommendations"]) == 2 and answer["seed"]["colour"] is None
        assert said in " ".join(answer["remarks"])
