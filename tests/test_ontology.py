"""The ontology files, and the names, styles and words read from them. The register rows and broken files are invented."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from wine_registry import contracts, ontology, settings
from wine_registry.enrichment import SnapshotWarning, outside
from wine_registry.lake import Lake

PELAVERGA = "it-piedmont-langhe-verduno-pelaverga"
CHABLIS = "fr-burgundy-chablis"
AUBIN = "fr-burgundy-cote-de-beaune-saint-aubin"
Edit = Callable[[dict[str, Any]], object]


@pytest.fixture(autouse=True)
def without_register(lake: Lake) -> None:
    """Answers come from the files alone, whatever lake this computer has."""


def test_the_files_have_no_problems():
    assert ontology.problems() == []


# --- names ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "written",
    [
        "Chablis Premier Cru",
        "CHABLIS 1ER CRU",
        "Appellation Chablis Premier Cru Contrôlée",
        "Chablis Premier Cru A.O.C.",
        "Chablis-1er-Cru (AOP)",
    ],
)
def test_one_name_in_many_spellings(written: str):
    assert ontology.normalise(written) == "chablis 1er cru"


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("L’Étoile", "l'etoile"),
        ("Saint-Aubin", "St. Aubin"),
        ("Sainte-Croix-du-Mont", "Ste Croix du Mont"),
        ("Barolo D.O.C.G.", "Barolo Denominazione di Origine Controllata e Garantita"),
        ("Saint-Émilion Grand Cru Classé", "St-Emilion Grand Cru"),
        ("Pauillac Grand Cru Classé en 1855", "Pauillac"),
        ("Côte de Nuits Grands Crus", "cote de nuits grand cru"),
        ("Vinsanto del Chianti", "Vin Santo del Chianti"),
    ],
)
def test_names_that_are_the_same(one: str, other: str):
    assert ontology.normalise(one) == ontology.normalise(other)


def test_words_that_only_look_like_the_law_stay():
    assert ontology.normalise("Vin de Pays d'Oc") == "vin de pays d oc"
    assert ontology.normalise("Docas") == "docas"


def test_a_long_run_of_the_same_word_is_no_trouble():
    start = time.perf_counter()
    ontology.normalise("1er " * 25_000)
    assert time.perf_counter() - start < 2  # with a pattern that starts over at every word: ten times that


@pytest.mark.parametrize(
    ("appellation", "cuvee", "node"),
    [
        ("Chablis Premier Cru", "Fourchaume", f"{CHABLIS}-1er-cru-fourchaume"),
        ("Chablis 1er Cru Montée de Tonnerre", None, f"{CHABLIS}-1er-cru-montee-de-tonnerre"),
        ("Verduno Pelaverga DOC", "An invented name", PELAVERGA),
        ("Saint-Aubin 1er Cru", "En Remilly", f"{AUBIN}-1er-cru-en-remilly"),
        ("Saint-Aubin", None, AUBIN),
        ("Appellation Pessac-Léognan Contrôlée", None, "fr-bordeaux-graves-pessac-leognan"),
        ("Bordeaux Blanc", None, "fr-bordeaux-bordeaux-blanc"),
        ("Barsac", None, "fr-bordeaux-barsac"),
        ("Graves Blanc", None, "fr-bordeaux-graves"),
        ("Beaujolais", "Blanc", "fr-beaujolais-beaujolais-blanc"),
        ("Sancerre Rouge", None, "fr-loire-centre-loire-sancerre"),
        ("Bourgogne", None, "fr-burgundy-bourgogne"),
        # A climat not known here still says which tier it is of.
        ("Chablis", "Les Inconnus Premier Cru", f"{CHABLIS}-1er-cru"),
        ("Chablis", "1er Cru Les Inconnus", f"{CHABLIS}-1er-cru"),
        ("Chablis Premier Cru", "1er Cru Les Inconnus", f"{CHABLIS}-1er-cru"),
        ("Saint-Aubin", "Premier Cru En Remilly Blanc", f"{AUBIN}-1er-cru-en-remilly"),
        ("Alsace", "Inconnu Grand Cru", "fr-alsace-grand-cru"),
        ("Alsace", "Sommerberg Grand Cru", "fr-alsace-grand-cru-sommerberg"),
        ("Beaujolais", "Les Inconnus Premier Cru", "fr-beaujolais"),
        # Words on ageing and sweetness are no part of a place's name.
        ("Rioja Gran Reserva", None, "es-rioja"),
        ("Brunello di Montalcino Riserva", None, "it-tuscany-brunello-di-montalcino"),
        ("Champagne Extra Brut", None, "fr-champagne"),
        ("Champagne Grand Cru", None, "fr-champagne"),
        ("Barolo", "Cannubi Riserva", "it-piedmont-langhe-barolo-cannubi"),
        # A subzone is not the whole appellation, with that in front of its name or without.
        ("Irpinia Campi Taurasini DOC", None, "it-campania-irpinia-campi-taurasini"),
        ("Campi Taurasini", None, "it-campania-irpinia-campi-taurasini"),
        ("Leelanau Peninsula", None, "us-michigan-leelanau-peninsula"),
    ],
)
def test_labels_resolve_to_the_deepest_place_they_name(appellation: str, cuvee: str | None, node: str):
    assert ontology.resolve(appellation, cuvee) == node


def test_a_climat_several_villages_have_needs_its_village():
    assert ontology.resolve("Les Charmes") is None
    assert ontology.resolve("Meursault 1er Cru", "Les Charmes") == (
        "fr-burgundy-cote-de-beaune-meursault-1er-cru-les-charmes"
    )


@pytest.mark.parametrize("label", [None, "", "France", "Nowhere in Particular", "Vouvray Rouge", "Brut"])
def test_no_place_is_guessed(label: str | None):
    assert ontology.resolve(label) is None


@pytest.mark.parametrize(
    ("written", "grape"),
    [
        ("Shiraz", "syrah"),
        ("Syrah/Shiraz", "syrah"),
        ("Garnacha", "grenache"),
        ("Spätburgunder", "pinot_noir"),
        ("Pinot Nero", "pinot_noir"),
        ("Gewurztraminer", "gewurztraminer"),
        ("Ploussard", "poulsard"),
        ("Pelaverga Piccolo", "pelaverga_piccolo"),
        ("Pelaverga", "pelaverga_piccolo"),
        ("Bordeaux Red Blend", "bordeaux_red_blend"),
        ("Corvina, Rondinella, Molinara", "corvina_blend"),
        ("Valpolicella Red Blend", "corvina_blend"),
        ("Provence Rosé Blend", "rose"),
        ("Silvaner/Sylvaner", "sylvaner"),
        ("Carignan/Cariñena", "carignan"),
        ("Saperavi", "saperavi"),
        ("Vitouska", "vitovska"),
        ("Corvinone", "corvinone"),
        ("Terrano", "terrano"),
        ("Muskat Ottonel", "muscat_ottonel"),
        ("Moscato Giallo", "moscato_giallo"),
        ("Orange Muscat", "orange_muscat"),
        ("Meritage", "meritage"),
        ("White Meritage", "bordeaux_white_blend"),
        ("Meritage Red Blend", "bordeaux_red_blend"),
        ("Muscat d'Alexandrie", "muscat_of_alexandria"),
        ("Morrastel", "graciano"),
        ("Red Meritage", "bordeaux_red_blend"),
        ("Muscadel", "muscat"),
        ("Albarín", "albarin_blanco"),
        ("Not a grape", None),
        ("", None),
        (None, None),
    ],
)
def test_grapes_by_any_of_their_names(written: str | None, grape: str | None):
    assert ontology.grape_id(written) == grape


@pytest.mark.parametrize(
    ("left", "grape"),
    [
        ("Sauvignon Bl", "sauvignon_blanc"),  # though a blend's name begins so too
        ("Sauvignon Bl…", "sauvignon_blanc"),
        ("CHARDONN", "chardonnay"),
        ("Tempr", "tempranillo"),
        ("Merl", None),  # too short
        ("Caber", None),  # Sauvignon or Franc
        ("Garnacha Tint", None),  # Tinta or Tintorera
        ("Sauvignon Blanc-Sem", None),  # a blend
        ("Albillo", None),  # a whole word: another grape than Albillo Mayor
        ("Nerello", None),
        ("Franc", None),  # Cabernet Franc, not Blaufränkisch's other name Franconia
        ("Weiss", None),
    ],
)
def test_a_name_the_photo_cut_is_a_grape_when_it_can_be_only_one(
    lake: Lake, tmp_path: Path, left: str, grape: str | None
):
    assert ontology.grape_id(left) == grape
    cut = {r["name_norm"]: r["grape_id"] for r in staged(lake, tmp_path)("ontology_cut_grape_names")}
    assert cut.get(ontology.normalise(left)) == grape
    assert not cut.keys() & {r["name_norm"] for r in staged(lake, tmp_path)("ontology_grape_names")}


def test_a_single_grape_is_only_named_for_a_place_of_one_kind_of_wine(lake: Lake, tmp_path: Path):
    """Its single grape is taken for that of a wine whose label names none."""
    nodes = staged(lake, tmp_path)("ontology_appellations")
    assert [
        n["appellation_id"] for n in nodes if {"white", "red"} <= set(n["colours"]) and len(n["grapes"]) == 1
    ] == []


# --- styles ---------------------------------------------------------------------------------------------------------


def curve(style: dict[str, Any] | None) -> list[int]:
    assert style is not None
    return [style[f"{end}_years"] for end in ("drink_from", "peak_start", "peak_end", "drink_by")]


def test_a_place_has_a_curve_and_a_structure_of_its_own():
    style = ontology.style(PELAVERGA, ["pelaverga_piccolo"], "red")
    assert style is not None
    assert [2015 + years for years in curve(style)[1:3]] == [2017, 2022]
    assert (style["serve_temp_min_c"], style["serve_temp_max_c"]) == (13, 14)
    assert [style[a] for a in ("acidity", "tannin", "body", "aromatic_spice")] == [4.5, 2, 2, 5]


@pytest.mark.parametrize(
    ("node", "years"),
    [
        (f"{CHABLIS}-1er-cru", [4, 20]),
        (f"{CHABLIS}-1er-cru-montee-de-tonnerre", [4, 20]),
        ("fr-beaujolais-beaujolais-blanc", [1, 4]),
        ("fr-bordeaux-graves", [1, 8]),
    ],
)
def test_peaks_of_white_places(node: str, years: list[int]):
    assert curve(ontology.style(node, [], "white"))[1:3] == years


@pytest.mark.parametrize(
    ("label", "grape", "colour"),
    [
        ("Vin Santo del Chianti Classico", "trebbiano", "white"),
        ("Rivesaltes", "grenache_blanc", "white"),
        ("Banyuls Grand Cru", "grenache", "red"),
        ("Rasteau", "grenache_blanc", "white"),
        ("Marsala", "nero_d_avola", "red"),
        ("Recioto di Gambellara", "garganega", "white"),
        ("Cinque Terre Sciacchetrà", "vermentino", "white"),
        ("Saussignac", "semillon", "white"),
        ("Coteaux de l'Aubance", "chenin_blanc", "white"),
    ],
)
def test_a_sweet_wine_keeps_longer_than_a_dry_one_of_its_grape(label: str, grape: str, colour: str):
    place = ontology.resolve(label)
    assert curve(ontology.style(place, [grape], colour))[3] > curve(ontology.style(None, [grape], colour))[3]


def test_what_the_place_does_not_say_comes_from_the_grape():
    place = ontology.style("fr-alsace-grand-cru", [], "white")
    grape = ontology.style(None, ["riesling"], "white")
    both = ontology.style("fr-alsace-grand-cru", ["no such grape", "riesling"], "white")
    assert place and grape and both
    assert (place["acidity"], place["glass"]) == (None, None)
    assert both["minerality"] == place["minerality"] != grape["minerality"]
    assert curve(both) == curve(place) != curve(grape)
    assert (both["acidity"], both["glass"], both["text_sha"]) == tuple(
        grape[f] for f in ("acidity", "glass", "text_sha")
    )


def test_a_missing_colour_is_taken_from_the_place_or_the_grape():
    assert (ontology.style(CHABLIS, [], None) or {})["colour"] == "white"
    assert (ontology.style("fr-bordeaux", ["merlot"], None) or {})["colour"] == "red"
    assert ontology.style("fr-bordeaux", [], None) is None
    assert ontology.style("fr-champagne", ["pinot_noir"], None) is None  # white or rosé, and no red
    assert ontology.style(CHABLIS, ["pinot_noir"], None) is None  # one of the two is not right
    assert ontology.style("fr-provence-bandol", ["mourvedre"], None) is None  # red or rosé
    assert ontology.style("es-rioja", ["macabeo", "tempranillo"], None) is None
    assert ontology.style(None, [], "red") is None


def test_meritage_has_the_style_of_the_colour_of_the_wine(lake: Lake, tmp_path: Path):
    for colour, blend in (("red", "bordeaux_red_blend"), ("white", "bordeaux_white_blend"), ("rose", "rose")):
        style, other = (ontology.style(None, [grape], colour) for grape in ("meritage", blend))
        assert style is not None and other is not None
        assert style | {"scope_id": blend} == other
    assert ontology.style(None, ["meritage"], None) is None
    assert (ontology.style(None, ["meritage", "merlot"], None) or {})["colour"] == "red"
    rows = [
        g for g in staged(lake, tmp_path)("ontology_grapes") if g["colour"] is None or g["colour_in_reviews"]
    ]
    assert [(g["grape_id"], g["colour"], g["colour_in_reviews"]) for g in rows] == [("meritage", None, "red")]


def test_a_caller_cannot_change_the_ontology():
    first = ontology.style(PELAVERGA, [], "red")
    assert first is not None
    first["acidity"] = 0
    assert (ontology.style(PELAVERGA, [], "red") or {})["acidity"] == 4.5


# --- tasting words --------------------------------------------------------------------------------------------------


def effect(term: str) -> float:
    terms = settings.ontology("tasting_taxonomy")["terms"]
    return next(of_axis[term] for of_axis in terms.values() if term in of_axis)


def test_words_move_their_axis_from_the_middle():
    found = ontology.text_axes("Crisp, with silky tannins.")
    assert found == {"acidity": 2.5 + effect("crisp"), "tannin": 2.5 + effect("silky tannins")}


def test_a_pair_uses_up_its_words():
    assert effect("oak") > 0 > effect("no oak")
    assert ontology.text_axes("There is no oak.")["oak_level"] == max(0, 2.5 + effect("no oak"))
    assert ontology.text_axes("Subtle oak, then oak")["oak_level"] == 2.5 + effect("subtle oak") + effect(
        "oak"
    )


def test_a_word_counts_once_and_accents_do_not_matter():
    assert ontology.text_axes("flinty, flinty and Flintý") == {"minerality": 2.5 + effect("flinty")}


def test_tannin_means_the_same_in_the_singular():
    terms = settings.ontology("tasting_taxonomy")["terms"]["tannin"]
    singular = {term + "s": moved for term, moved in terms.items() if term.endswith("tannin")}
    plural = {term: moved for term, moved in terms.items() if term.endswith("tannins")}
    assert plural and plural.items() <= singular.items()


@pytest.mark.parametrize(
    ("less", "more"),
    [
        ("low tannin", "high tannin"),
        ("little tannin", "firm tannin"),
        ("not tannic", "tannic"),
        ("less oak", "oak"),
        ("little oak", "heavy oak"),
        ("not oaky", "oaky"),
        ("low acid", "high acid"),
        ("less acidic", "acidic"),
        ("light body", "full body"),
        ("not heavy", "heavy"),
        ("not jammy", "jammy"),
    ],
)
def test_asking_for_less_is_the_opposite_of_asking_for_more(less: str, more: str):
    (axis, low), (same, high) = (*ontology.text_axes(less).items(), *ontology.text_axes(more).items())
    assert axis == same
    assert low < 2.5 < high


@pytest.mark.parametrize(
    "text",
    [
        "Far from crisp",
        "too soft to be crisp",
        "more round than crisp",
        "The acidity is rather low",
        "acidity on the soft side is what it has: the acidity is soft",
        "Its acidity isn't high",
        "acidity fades quickly",
        "lacks any real freshness",
        "a lack of acidity",
        "lacks desirable freshness",
        "missing the fruit and acidity of the coast",
        "short on acidity",
        "hardly any acidity",
        "no longer fresh",
        "It has lost its freshness",
        "misses the acidity of the coast",
        "It could do with a bit more freshness",
    ],
)
def test_little_freshness_is_told_in_many_ways(text: str):
    assert ontology.text_axes(text)["acidity"] < 2.5


@pytest.mark.parametrize(
    "text",
    [
        "The acidity is bright and crisp",
        "short, crisp finish",
        "light on the palate, and crisp",
        "low in alcohol, crisp",
        "lacks fruit but acidity is high",
        "little more than crisp lemon",
        "The tannins are soft and the acidity high",
    ],
)
def test_a_word_of_denial_near_by_does_not_take_freshness_away(text: str):
    assert ontology.text_axes(text)["acidity"] > 2.5


@pytest.mark.parametrize(
    "text", ["with acidity", "Acidity: 2 out of 10", "a wine of freshness, waited for in vain"]
)
def test_on_a_page_naming_the_acidity_does_not_say_how_much_there_is(text: str):
    assert ontology.text_axes(text)["acidity"] > 2.5
    assert ontology.text_axes(text, mentions=False) == {}


@pytest.mark.parametrize(
    "text", ["crisp", "bright acidity", "low acidity", "without freshness", "flabby", "firm tannins"]
)
def test_on_a_page_every_word_of_degree_counts_as_ever(text: str):
    assert ontology.text_axes(text, mentions=False) == ontology.text_axes(text) != {}


def moved(text: str, axis: str) -> float:
    return round(ontology.text_axes(text)[axis] - 2.5, 3)


def test_no_word_means_the_same_when_it_is_denied():
    file = settings.ontology("tasting_taxonomy")
    for axis, terms in file["terms"].items():
        for term, change in terms.items():
            if term.split()[0] not in file["negation"]["negating"]:
                assert moved(f"not {term}", axis) * change <= 0, term


@pytest.mark.parametrize(
    ("text", "plainly"),
    [
        ("not too heavy", "not heavy"),
        ("not a very tannic wine", "not tannic"),
        ("low in acidity", "low acidity"),
        ("made without any oak", "without oak"),
        ("it isn't at all crisp", "not crisp"),
        ("lacks the minerality", "no minerality"),
        ("a little too ripe", "ripe"),
        ("not only ripe", "ripe"),
        ("not sweet, spicy", "spicy"),
    ],
)
def test_a_denied_word_is_found_behind_words_that_say_little(text: str, plainly: str):
    assert ontology.text_axes(text) == ontology.text_axes(plainly) != {}


def test_a_denied_word_counts_half_the_other_way():
    assert moved("not crisp", "acidity") == effect("crisp") / -2
    assert moved("without firm tannins", "tannin") == effect("firm tannins") / -2
    # A listed negation has its own effect, and can itself be denied.
    assert moved("not tannic", "tannin") == effect("not tannic") != effect("tannic") / -2
    assert moved("not without oak", "oak_level") == effect("without oak") / -2


def test_a_word_counts_once_plain_and_once_denied():
    text = "Crisp and crisp at first, later not crisp, never crisp"
    assert moved(text, "acidity") == effect("crisp") / 2


def test_axes_stay_between_0_and_5():
    praise = "racy tart zesty zippy crisp acidic high acidity, unoaked in stainless steel"
    assert ontology.text_axes(praise) == {"acidity": 5.0, "oak_level": 0.0}


def test_a_text_without_known_words_names_no_axis():
    assert ontology.text_axes("A bottle we shared on a Tuesday") == {}
    assert ontology.text_axes("") == {}


# --- the files dbt reads --------------------------------------------------------------------------------------------


def staged(lake: Lake, folder: Path) -> Callable[[str], list[dict[str, Any]]]:
    ontology.stage(lake, folder)

    def rows(table: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = pq.read_table(folder / f"{table}.parquet").to_pylist()
        return found

    return rows


def test_every_file_is_staged_whole(lake: Lake, tmp_path: Path):
    rows = staged(lake, tmp_path)
    nodes = rows("ontology_appellations")
    for node in nodes:
        assert contracts.complete_row("dim_appellations", node) == node
    ids, names = {n["appellation_id"] for n in nodes}, rows("ontology_names")
    assert {n["appellation_id"] for n in names} <= ids
    assert len({n["name_norm"] for n in names}) == len(names)
    keys = [(s["scope"], s["scope_id"], s["colour"]) for s in rows("ontology_styles")]
    assert len(set(keys)) == len(keys)
    grapes = {g["grape_id"] for g in rows("ontology_grapes")}
    assert {g["grape_id"] for g in rows("ontology_grape_names")} == grapes
    assert ("silky tannins", "tannin", effect("silky tannins")) in [
        tuple(t.values()) for t in rows("taxonomy_terms")
    ]
    negation = {t["word"]: t["factor"] for t in rows("taxonomy_negation")}
    assert (negation["not"], negation["no"], negation["very"]) == (-0.5, -0.5, None)
    words = {(w["word"], w["role"]): w["colour"] for w in rows("ontology_label_words")}
    assert {("1er cru", "tier"), ("grand cru", "tier"), ("riserva", "added"), ("brut", "sparkling")} <= set(
        words
    )
    assert {(word, "grape_filler") for word in ("blanc", "noir", "gris", "petit", "st")} <= set(words)
    colours = {word: colour for (word, role), colour in words.items() if role == "colour"}
    assert [colours[w] for w in ("rouge", "bianco", "blanco", "rosado")] == ["red", "white", "white", "rose"]
    sparkling = {s["scope_id"] for s in rows("ontology_styles") if s["is_sparkling"]}
    assert {"fr-champagne", "it-piedmont-monferrato-moscato-d-asti", "lambrusco"} <= sparkling
    assert not {CHABLIS, "chardonnay", "pinot_noir"} & sparkling


def test_the_contract_and_the_file_have_the_same_regions(lake: Lake, tmp_path: Path):
    nodes = staged(lake, tmp_path)("ontology_appellations")
    assert {n["region"] for n in nodes if n["region"]} == set(contracts.enum("dim_appellations", "region"))
    # Only a wine made in several regions has none.
    without = {n["name"] for n in nodes if n["region"] is None and n["level"] != "country"}
    assert without == {"Vin de France", "Cava"}


def test_staged_columns_have_the_types_dbt_expects(lake: Lake, tmp_path: Path):
    staged(lake, tmp_path)
    found = duckdb.sql(f"DESCRIBE SELECT * FROM '{tmp_path}/ontology_styles.parquet'").fetchall()
    types = {column: kind for column, kind, *_ in found}
    assert (types["peak_start_years"], types["acidity"], types["text_sha"]) == (
        "INTEGER",
        "DOUBLE",
        "VARCHAR",
    )
    found = duckdb.sql(f"DESCRIBE SELECT * FROM '{tmp_path}/ontology_appellations.parquet'").fetchall()
    assert {column: kind for column, kind, *_ in found} == contracts.load("dim_appellations").columns


def test_a_vintage_moves_every_place_of_its_region(lake: Lake, tmp_path: Path):
    shifts = staged(lake, tmp_path)("vintage_shifts")
    at = {(s["appellation_id"], s["colour"], s["vintage"]): s["shift_years"] for s in shifts}
    assert at[f"{CHABLIS}-1er-cru-montee-de-tonnerre", "white", 2018] == -2
    assert at["fr-burgundy-cote-de-nuits", "red", 2020] == 2
    assert ("fr-burgundy-cote-de-nuits", "red", 2018) not in at
    assert (CHABLIS, "red", 2020) not in at  # Chablis makes only white wine
    assert {node.split("-")[1] for (node, _, _), years in at.items() if years} == {"burgundy"}


def test_a_vintage_can_have_a_note_that_moves_nothing(lake: Lake, tmp_path: Path):
    said = {
        (s["appellation_id"], s["colour"]): (s["shift_years"], s["note"])
        for s in staged(lake, tmp_path)("vintage_shifts")
        if s["vintage"] == 2020
    }
    red, white = (said["us-california-napa-valley-rutherford", colour] for colour in ("red", "white"))
    assert red[0] == white[0] == 0
    assert "red harvest" in red[1]
    assert "red harvest" not in white[1]


# --- the EU register ------------------------------------------------------------------------------------------------


def register(lake: Lake, *wines: tuple[str, ...]) -> None:
    """A snapshot with these rows of (PDOid, PDOnam, WineNam, Color, Main_var, Second_var), every column text. The last
    may be left out."""
    path = outside.snapshot_path(lake, "eambrosia_pdo")
    assert path
    path.parent.mkdir(parents=True)
    columns = ("PDOid", "PDOnam", "WineNam", "Color", "Main_var", "Second_var")
    rows = [dict(zip(columns, (*w, "na"), strict=False)) | {"Country": w[0][4:6]} for w in wines]
    pq.write_table(pa.Table.from_pylist(rows), path)


def test_the_register_adds_to_the_places_it_shares(lake: Lake, tmp_path: Path):
    pdo_id = "PDO-FR-A0736"  # the file of Chablis and its Premier Cru
    register(
        lake,
        (pdo_id, "Chablis", "Chablis", "White", "Chardonnay B"),
        (pdo_id, "Chablis", "Chablis Premier Cru", "Rosé", "Pinot Noir N; Unheard Of N"),
        (pdo_id, "Chablis", "Chablis Invented", "White", "na"),
    )
    nodes = {n["appellation_id"]: n for n in staged(lake, tmp_path)("ontology_appellations")}
    assert nodes[CHABLIS]["colours"] == ["white"]
    assert nodes[f"{CHABLIS}-1er-cru"]["colours"] == ["white", "rose"]
    assert nodes[f"{CHABLIS}-1er-cru"]["grapes"] == ["chardonnay", "pinot_noir"]
    assert nodes[CHABLIS]["source"] == "ontology"
    assert ontology.resolve("Chablis Invented") == CHABLIS


def test_only_the_register_prescribes_grapes(lake: Lake, tmp_path: Path):
    register(
        lake,
        ("PDO-FR-A0736", "Chablis", "Chablis", "White", "Chardonnay B", "Aligoté B; Cépage Fictif B"),
        ("PDO-FR-A0736", "Chablis", "Chablis Premier Cru", "White", "Chardonnay B----Pinot Blanc  B"),
    )
    nodes = {n["appellation_id"]: n for n in staged(lake, tmp_path)("ontology_appellations")}
    # The main and secondary varieties of all wines of the file, for all its places; what is usual there stays apart.
    for place in (CHABLIS, f"{CHABLIS}-1er-cru", f"{CHABLIS}-1er-cru-montee-de-tonnerre"):
        assert nodes[place]["prescribed_grapes"] == ["aligote", "cepage_fictif", "chardonnay", "pinot_blanc"]
        assert nodes[place]["prescribed_is_complete"] and nodes[place]["prescribed_unknown"] == []
    assert nodes[CHABLIS]["grapes"] == ["chardonnay"]
    # No rule is known where the register names no grape, above an appellation, or outside its two countries.
    for label in ("Barolo", "Côte de Nuits", "Napa Valley", "Barossa Valley", "Rioja"):
        node = nodes[ontology.resolve(label)]
        assert (node["prescribed_grapes"], node["prescribed_is_complete"]) == ([], False)
    assert "cabernet_sauvignon" in nodes[ontology.resolve("Napa Valley")]["grapes"]


@pytest.mark.parametrize(
    ("file", "varieties", "grapes", "unknown", "complete"),
    [
        # In France the rules name every grape. The register has more names than grapes.yaml: no gap comes from that.
        (("PDO-FR-A9999", "Coteau Inventé"), "Counoise N; Syrah N", ["counoise", "syrah"], [], True),
        # Two names whose grape isn't certain: ours are Argentina's Bonarda and a white Malvasia.
        (("PDO-FR-A9999", "Coteau Inventé"), "Bonarda N; Syrah N", ["syrah"], ["Bonarda N"], False),
        (("PDO-FR-A9999", "Coteau Inventé"), "Malvasia N; Syrah N", ["syrah"], ["Malvasia N"], False),
        # Most Italian rules allow others beside those they name; Barolo's name Nebbiolo alone.
        (("PDO-IT-A1348", "Bolgheri"), "Merlot N", ["merlot"], [], False),
        (("PDO-IT-A1389", "Barolo"), "Nebbiolo N", ["nebbiolo"], [], True),
    ],
)
def test_a_list_says_whether_it_is_every_grape_allowed(
    lake: Lake,
    tmp_path: Path,
    file: tuple[str, str],
    varieties: str,
    grapes: list[str],
    unknown: list[str],
    complete: bool,
):
    register(lake, (*file, file[1], "Red", varieties))
    nodes = {n["appellation_id"]: n for n in staged(lake, tmp_path)("ontology_appellations")}
    node = nodes[ontology.resolve(file[1])]
    assert (node["prescribed_grapes"], node["prescribed_unknown"]) == (grapes, unknown)
    assert node["prescribed_is_complete"] is complete


def test_a_variety_of_the_register_is_a_grape_known_by_name(lake: Lake, tmp_path: Path):
    new = ("PDO-IT-A9999", "Collina Inventata", "Collina Inventata", "Red")
    register(lake, (*new, "Vitigno Fictif N; Uva Fictif G; Francavidda B; Croatina N"))
    assert ontology.grape_id("Vitigno Fictif") == "vitigno_fictif"
    rows = {g["grape_id"]: g for g in staged(lake, tmp_path)("ontology_grapes")}
    assert (rows["vitigno_fictif"]["name"], rows["vitigno_fictif"]["colour"]) == ("Vitigno Fictif", "red")
    assert rows["uva_fictif"]["colour"] is None  # a grey berry: the register doesn't say what wine it gives
    assert ontology.style(None, ["vitigno_fictif"], "red") is None
    assert ontology.grape_id("Croatin") == "croatina"
    assert ontology.grape_id("Blaufrank") == "blaufrankisch"
    assert ontology.grape_id("Vitign") == "vitigno_fictif"


@pytest.mark.parametrize(
    ("grape", "may_mean", "never"),
    [
        ("muscat", "moscato_giallo", "chardonnay"),  # a label often says no more than Moscato
        ("bonarda", "croatina", "barbera"),  # "Bonarda dell'Oltrepò Pavese"
        ("cabernet_sauvignon", "cabernet_franc", "merlot"),  # "Cabernet"
        ("lambrusco", "lambrusco_inventato", "croatina"),
    ],
)
def test_a_label_may_give_a_grape_a_shorter_name(
    lake: Lake, tmp_path: Path, grape: str, may_mean: str, never: str
):
    new = ("PDO-IT-A9999", "Collina Inventata", "Collina Inventata", "Red")
    register(lake, (*new, "Lambrusco Inventato N"))
    meant = {(r["grape_id"], r["may_mean"]) for r in staged(lake, tmp_path)("ontology_short_names")}
    assert (grape, may_mean) in meant and (grape, never) not in meant and (may_mean, grape) not in meant


@pytest.mark.parametrize(
    ("label", "colour", "grape", "whole"),
    [
        # Every grape the rules allow is known.
        ("Colline Inventée", "red", "montepulciano", True),
        ("Côte Inventée", "red", None, True),  # but Cabernet Sauvignon and Gamay don't age alike
        # The rules leave room for others, and the usual ones age alike.
        ("Rosso Piceno", "red", "montepulciano", False),
        ("Offida", "red", "montepulciano", False),  # its first grapes are white
        ("Bolgheri", "white", "vermentino", False),  # which only the register names
        ("Bolgheri", "red", None, False),  # Cabernet Sauvignon and Merlot don't
        # No rule names their grapes, though Barolo is planted with one alone.
        ("Napa Valley", "red", None, False),
        ("Barolo", "red", None, False),
        ("Bolgheri", "rose", None, False),  # there the colour tells it, not the place
    ],
)
def test_a_place_tells_how_a_wine_ages_only_where_its_grapes_age_alike(
    lake: Lake, tmp_path: Path, label: str, colour: str, grape: str | None, whole: bool
):
    register(
        lake,
        ("PDO-FR-A9998", "Colline Inventée", "Colline Inventée", "Red", "Montepulciano N; Sangiovese N"),
        ("PDO-FR-A9997", "Côte Inventée", "Côte Inventée", "Red", "Cabernet-Sauvignon N; Gamay N"),
        ("PDO-IT-A0427", "Rosso Piceno", "Rosso Piceno", "Red", "Montepulciano N", "Sangiovese N"),
        ("PDO-IT-A0477", "Offida", "Offida", "Red", "Montepulciano N", "Pecorino B"),
        ("PDO-IT-A1348", "Bolgheri", "Bolgheri", "Red", "Cabernet Sauvignon N; Vermentino B"),
    )
    tables, place = staged(lake, tmp_path), ontology.resolve(label)
    node = next(n for n in tables("ontology_appellations") if n["appellation_id"] == place)
    assert node["prescribed_is_complete"] is whole
    rows = [
        r for r in tables("ontology_implied_grapes") if (r["appellation_id"], r["colour"]) == (place, colour)
    ]
    assert [r["grape_id"] for r in rows] == ([grape] if grape else [])


def test_the_register_adds_places_of_its_own(lake: Lake, tmp_path: Path):
    new = ("PDO-IT-A9999", "Collina Inventata/Inventata")
    register(
        lake,
        (*new, "Collina Inventata", "Red", "Nebbiolo N; Pelaverga N"),
        (*new, "Collina Inventata Riserva/Vecchia", "Red", "Barbera N"),
    )
    node = next(
        n for n in staged(lake, tmp_path)("ontology_appellations") if n["appellation_id"] == "pdo-it-a9999"
    )
    assert (node["name"], node["aliases"], node["level"]) == (
        "Collina Inventata",
        ["Inventata"],
        "appellation",
    )
    assert (node["country"], node["parent_id"], node["region"]) == ("Italy", "it", None)
    assert (node["colours"], node["source"]) == (["red"], "pdo_register")
    assert node["grapes"] == ["nebbiolo", "barbera"]  # the register's Pelaverga is another grape
    for label in (
        "Inventata",
        "Collina Inventata Riserva DOC",
        "Collina Inventata Vecchia",
        "Inventata Rosso",
    ):
        assert ontology.resolve(label) == "pdo-it-a9999"
    assert ontology.resolve("Vecchia") is None


def test_a_register_name_that_does_not_name_its_place_is_left_out(lake: Lake):
    new = ("PDO-IT-A9999", "Collina Inventata")
    names = [
        "Collina Inventata Chardonnay",
        "Riserva Inventata della Collina",
        "Chardonnay",
        "Vino Bianco Secco",
        "Vin Santo",
        "Merlot Riserva",
        "Inventata",  # a place may be named by a part of its name only when the file says so
    ]
    register(lake, *((*new, name, "White", "Chardonnay B") for name in names))
    assert [ontology.resolve(name) for name in names] == [*["pdo-it-a9999"] * 2, *[None] * 5]
    assert ontology.resolve("Collina Inventata") == "pdo-it-a9999"


def test_no_grape_colour_or_style_is_a_place(lake: Lake):
    words = settings.ontology("name_normalisation")
    colours = {w for by_colour in words["colour_words"].values() for w in sum(by_colour.values(), [])}
    grapes = {n for g in settings.ontology("grapes")["grapes"] for n in (g["name"], *g.get("aliases", []))}
    alone = sorted(grapes | colours | {*words["added_words"], *words["cru_words"], "Superiore", "Spumante"})
    register(lake, *(("PDO-IT-A9999", "Collina Inventata", word, "Red", "na") for word in alone))
    found = {word: place for word in alone if (place := ontology.resolve(word))}
    assert "pdo-it-a9999" not in found.values()
    # Of single words, only wines called by the one place that makes them.
    assert " ".join(word for word in found if " " not in word) == (
        "Alicante Brunello Cariñena Champagne Gavi Muscadet Port Porto Prosecco Ruchè Ruché Sherry"
    )


def test_nothing_is_taken_from_the_grape_where_the_wine_is_of_another_kind(lake: Lake, tmp_path: Path):
    register(
        lake,
        ("PDO-FR-A0192", "Macvin du Jura", "Macvin du Jura", "White", "Chardonnay B"),
        ("PDO-IT-A9999", "Collina Inventata", "Collina Inventata", "White", "Chardonnay B"),
    )
    chardonnay = ontology.style(None, ["chardonnay"], "white")
    assert ontology.style("pdo-it-a9999", ["chardonnay"], "white") == chardonnay
    assert ontology.style("pdo-fr-a0192", ["chardonnay"], "white") is None
    styles = staged(lake, tmp_path)("ontology_styles")
    assert [(s["scope_id"], s["colour"]) for s in styles if s["unlike_grape"]] == [("pdo-fr-a0192", "white")]


def test_a_name_of_ours_beats_the_same_name_in_the_register(lake: Lake):
    register(lake, ("PDO-IT-A9999", "Barolo", "Barolo", "White", "na"))
    assert ontology.resolve("Barolo") == "it-piedmont-langhe-barolo"


def test_another_version_of_the_register_is_left_out_with_a_warning(lake: Lake, tmp_path: Path):
    register(lake, ("PDO-IT-A9999", "Collina Inventata", "Collina Inventata", "Red", "na"))
    stored = outside.snapshot_path(lake, "eambrosia_pdo")
    assert stored
    stored.rename(stored.with_name("eambrosia_pdo-0123456789ab.parquet"))
    with pytest.warns(SnapshotWarning, match="wine-registry refresh"):
        nodes = staged(lake, tmp_path)("ontology_appellations")
    assert {n["source"] for n in nodes} == {"ontology"}


# --- broken files ---------------------------------------------------------------------------------------------------


@pytest.fixture
def broken(tmp_path: Path) -> Callable[[str, Edit], list[str]]:
    """The problems of a small sound ontology after one change to one of its files."""
    folder = tmp_path / "ontology"
    folder.mkdir()
    places, names = (settings.ontology(f) for f in ("soils_and_climate", "name_normalisation"))
    chart = {
        "node": "tl-burgundy",
        "colours": ["red"],
        "vintages": [2001],
        "shift_years": 1,
        "note": "Invented.",
    }
    style = {"structure": {"acidity": 3}, "window": [0, 1, 2, 3], "serve_c": [10, 12], "glass": "universal"}
    files: dict[str, dict[str, Any]] = {
        "regions_hierarchy": {
            "nodes": [
                {"id": "tl", "name": "Testland", "level": "country"},
                {
                    "id": "tl-burgundy",
                    "name": "Burgundy",
                    "level": "region",
                    "parent": "tl",
                    "colours": ["red"],
                },
                {"id": "tl-burgundy-hill", "name": "Hill", "level": "appellation", "parent": "tl-burgundy"}
                | {"colours": ["red"], "grapes": ["testone"]},
            ],
            "styles": [{"nodes": ["tl-burgundy"], "colour": "red"} | style],
            "unlike_their_grape": {},
            "rose_of_black_grapes": [],
            "rules_name_every_grape": {},
        },
        "soils_and_climate": {
            "soils": places["soils"],
            "climates": places["climates"],
            "node_soils": {"tl-burgundy-hill": ["chalk"]},
            "node_climates": {"tl-burgundy": "continental"},
        },
        "grapes": {
            "made_as": {},
            "cut_name_letters": 5,
            "implied_within_years": 2,
            "serve_c_by_colour": dict.fromkeys(contracts.enum("dim_wines", "colour"), [10, 12]),
            "not_in_register": [],
            "never_cut_off": [],
            "compared_by_words": [],
            "blends_on_labels": {},
            "after_a_blend": [],
            "grapes": [{"id": i, "name": i, "colour": "red"} for i in ("testone", "testtwo")],
            "legal_blends": [
                {"appellation": "tl-burgundy-hill", "colour": "red", "grape": "testone", "min_percent": 100}
            ],
        },
        "vintage_charts": {"charts": [chart]},
        "serving": {"after_peak": {"colours": ["red"], "decant_minutes": None, "advice": "Invented."}},
        "tasting_taxonomy": {
            "axes": {"acidity": {}, "body": {}},
            "terms": {"acidity": {"crisp": 1}, "body": {}},
            "mentions": ["crisp"],
            "aroma_families": {"citrus": ["lemon"]},
            "portrait": {"made": ["lees"], "spelled": {"lemon": ["lemons"]}},
            "negation": {"factor": -0.5, "negating": ["not"], "passed_over": ["very"], "steps": []},
        },
        "name_normalisation": names | {"steps": list(names["steps"])},
        "names_in_questions": {"also_called": {"tl": ["Testania"], "tl-burgundy": ["Bourgogne"]}},
    }

    def problems_after(name: str, edit: Edit) -> list[str]:
        edit(files[name])
        for file, content in files.items():
            (folder / f"{file}.yaml").write_text(yaml.safe_dump(content))
        return ontology.problems(folder)

    return problems_after


def test_the_small_ontology_is_sound(broken: Callable[[str, Edit], list[str]]):
    assert broken("grapes", lambda file: None) == []


def hill(**fields: Any) -> Edit:
    return lambda file: file["nodes"][2].update(fields)


def region_style(**fields: Any) -> Edit:
    return lambda file: file["styles"][0].update(fields)


def grape(**fields: Any) -> Edit:
    return lambda file: file["grapes"][1].update(fields)


def negation(**fields: Any) -> Edit:
    return lambda file: file["negation"].update(fields)


@pytest.mark.parametrize(
    ("file", "edit", "expected"),
    [
        ("regions_hierarchy", hill(parent="tl-nowhere"), "its parent tl-nowhere does not exist"),
        ("regions_hierarchy", hill(parent="tl-burgundy-hill"), "tl-burgundy-hill is its own ancestor"),
        ("regions_hierarchy", hill(id="tl-burgundy"), "node tl-burgundy is there twice"),
        ("regions_hierarchy", hill(id="tl-hill"), "an id starts with its parent's"),
        ("regions_hierarchy", hill(level="country"), "only a country has no parent"),
        ("regions_hierarchy", hill(name="Burgundy"), None),
        ("regions_hierarchy", hill(grapes=["testten"]), "unknown grape testten"),
        ("regions_hierarchy", hill(colours=["green"]), "unknown colour green"),
        ("regions_hierarchy", hill(pdo_id="PDO-1"), "pdo_id"),
        ("regions_hierarchy", lambda f: f["nodes"][1].update(name="Atlantis"), "region"),
        ("regions_hierarchy", region_style(structure={"acidity": 5.5}), "acidity 5.5 is outside 0 to 5"),
        ("regions_hierarchy", region_style(structure={"bite": 2}), "unknown axis bite"),
        ("regions_hierarchy", region_style(window=[1, 5, 4, 8]), "is not 4 numbers in order"),
        ("regions_hierarchy", region_style(serve_c=[14, 12]), "is not 2 numbers in order"),
        ("regions_hierarchy", region_style(glass="bucket"), "unknown glass bucket"),
        ("regions_hierarchy", region_style(windw=[1, 2, 3, 4]), "unknown fields ['windw']"),
        ("regions_hierarchy", region_style(nodes=["tl-moor"]), "there is no such node"),
        ("regions_hierarchy", region_style(colour="white"), "it makes no white wine"),
        ("regions_hierarchy", lambda f: f["styles"].append(f["styles"][0]), "red is there twice"),
        ("regions_hierarchy", lambda f: f["unlike_their_grape"].update({"A1": "Moor"}), "A1 is not a file"),
        ("regions_hierarchy", lambda f: f["rose_of_black_grapes"].append("tl-burgundy"), "makes rosé"),
        ("regions_hierarchy", lambda f: f["rules_name_every_grape"].update({"xx": "?"}), "names the node xx"),
        ("grapes", lambda f: f["compared_by_words"].append("Testfour"), "Testfour is not the name"),
        ("grapes", lambda f: f["blends_on_labels"].update(testone=["Testone"]), "testone is not a blend"),
        ("grapes", grape(id="testone"), "grape testone is there twice"),
        ("grapes", grape(aliases=["Testóne"]), "the name 'testone' could be grape testone or testtwo"),
        ("grapes", grape(colour="green"), "unknown colour green"),
        ("grapes", grape(sparkling=True), "whether it is sparkling goes with a glass"),
        ("grapes", lambda f: f["legal_blends"][0].update(grape="testten"), "the grape testten"),
        ("grapes", lambda f: f["grapes"][0].update(styles={"red": "testten"}), "the grape testten"),
        ("grapes", lambda f: f["grapes"][0].update(styles={"mauve": "testtwo"}), "unknown colour mauve"),
        ("grapes", lambda f: f["grapes"][0].pop("colour"), "unknown colour None"),
        ("grapes", lambda f: f["legal_blends"][0].update(appellation="tl-moor"), "the node tl-moor"),
        (
            "grapes",
            lambda f: f["serve_c_by_colour"].pop("orange"),
            "its colours are not those of the contract",
        ),
        ("grapes", lambda f: f["serve_c_by_colour"].update(red=[18, 14]), "red: serve_c [18, 14] is not 2"),
        ("soils_and_climate", lambda f: f["node_soils"].update({"tl-burgundy": ["cheese"]}), "cheese"),
        ("soils_and_climate", lambda f: f["node_climates"].update({"tl-moor": "alpine"}), "the node tl-moor"),
        ("soils_and_climate", lambda f: f.update(soils={"cheese": {}}), "its soils are not those"),
        ("vintage_charts", lambda f: f["charts"][0].update(node="tl-moor"), "the node tl-moor"),
        ("vintage_charts", lambda f: f["charts"].append(f["charts"][0]), "red 2001 is there twice"),
        (
            "serving",
            lambda f: f["after_peak"].update(colours=["purple"]),
            "after_peak: unknown colour purple",
        ),
        (
            "serving",
            lambda f: f["after_peak"].update(decant_minutes="half an hour"),
            "'half an hour' is not a",
        ),
        ("serving", lambda f: f["after_peak"].update(decant_minutes=-5), "-5 is not a whole number from 0"),
        ("serving", lambda f: f["after_peak"].update(advice=""), "after_peak: no advice"),
        ("tasting_taxonomy", lambda f: f["terms"].update(bite={"sharp": 1}), "an unknown axis bite"),
        ("tasting_taxonomy", lambda f: f["terms"]["body"].update({"as light as air": -1}), "not one or two"),
        ("tasting_taxonomy", lambda f: f["terms"]["body"].update(crisp=1), "'crisp' is there twice"),
        ("tasting_taxonomy", negation(negating=["not", False]), "False is not one plain lower-case word"),
        ("tasting_taxonomy", negation(passed_over=["not"]), "'not' is there twice"),
        ("tasting_taxonomy", negation(passed_over=["crisp"]), "'crisp' is never found"),
        ("tasting_taxonomy", lambda f: f["mentions"].append("grip"), "mentions: 'grip' is not a term"),
        (
            "tasting_taxonomy",
            lambda f: f["portrait"]["made"].append("on the lees"),
            "'on the lees' is not one or two",
        ),
        ("tasting_taxonomy", lambda f: f["aroma_families"]["citrus"].append("very"), "'very' is never found"),
        ("tasting_taxonomy", negation(steps=[["(far from", "not"]]), "is not a pattern"),
        ("tasting_taxonomy", negation(steps=[["far from", "\\1"]]), "is not a pattern"),
        ("tasting_taxonomy", negation(steps=[["far from"]]), "is not a pattern"),
        ("name_normalisation", lambda f: f["steps"].append(["(", ""]), "is not a pattern"),
        ("name_normalisation", lambda f: f.update(added_words=["Vin Jaune"]), "'Vin Jaune' is not one word"),
    ],
)
def test_mistakes_are_named(
    broken: Callable[[str, Edit], list[str]], file: str, edit: Edit, expected: str | None
):
    found = broken(file, edit)
    if expected is None:
        assert found == []  # a place inside another may share its name: the deeper one has it
    else:
        assert any(expected in problem for problem in found), found


def test_two_places_apart_cannot_share_a_name(broken: Callable[[str, Edit], list[str]]):
    moor = {"id": "tl-burgundy-moor", "name": "Moor", "level": "appellation", "parent": "tl-burgundy"}
    found = broken("regions_hierarchy", lambda f: f["nodes"].append(moor | {"aliases": ["Hill DOC"]}))
    assert found == ["the name 'hill' could be tl-burgundy-hill or tl-burgundy-moor"]


@pytest.mark.parametrize(
    ("name", "line", "again", "key"),
    [
        ("tasting_taxonomy", "    crisp: 0.75\n", "    crisp: 1\n", "crisp"),
        ("serving", "  colours: [red]\n", "  colours: [white]\n", "colours"),
    ],
)
def test_a_key_written_twice_is_a_problem(tmp_path: Path, name: str, line: str, again: str, key: str):
    shutil.copytree(settings.ONTOLOGY, tmp_path / "ontology")
    file = tmp_path / "ontology" / f"{name}.yaml"
    file.write_text(file.read_text().replace(line, line + again))
    (problem,) = ontology.problems(tmp_path / "ontology")
    assert f"written twice: ['{key}']" in problem


def test_yaml_is_read_without_its_c_library():
    """PyYAML may be built without it."""
    without = "import yaml; del yaml.CSafeLoader; import wine_registry.ontology"
    subprocess.run([sys.executable, "-c", without], check=True)


def test_a_broken_ontology_is_not_staged(lake: Lake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ontology, "problems", lambda: ["a node is upside down"])
    folder = tmp_path / "staged"
    folder.mkdir()
    with pytest.raises(ValueError, match="upside down"):
        ontology.stage(lake, folder)
    assert list(folder.iterdir()) == []
