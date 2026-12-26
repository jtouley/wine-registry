"""Which wine is it: found by the words a person types or a label shows, in whatever order and spelling.

The words are looked up in mart_wine_words and compared with the names in mart_wine_names, and with the cellar's own wines.
How much a word tells depends on how few producers use it: a missing "Reserve" matters little, a missing vineyard a lot. A
wine is given as found only when it leaves little of the question unexplained and nothing in the question speaks against it.
Otherwise the answer is that nothing fits. A wine with the right words and another colour, or of a producer whose name is
only partly the one asked for, is named as what it is, without what is known of it: its facts are not those of the wine
asked for. The settings are in config/search.yaml; scripts/measure_search.py measures how often the answer is right.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache, partial
from typing import Any

import duckdb
import numpy as np
from rapidfuzz import process
from rapidfuzz.distance import OSA

from . import ontology, portrait, queries, settings
from .ingest import wines

Wine = Mapping[str, Any]  # a row of mart_wine_names, or a wine of the cellar in its shape
_YEAR = re.compile(r"\b(?:19[5-9]\d|20\d\d)\b")
_APOSTROPHE = re.compile(r"['’`´]")
_SPELLINGS = 30  # of one word, the nearest first


@dataclass(frozen=True)
class Word:
    """A word of the question: the words it may stand for, with the cost of reading it so, and what it is worth."""

    text: str
    readings: Mapping[str, float]
    worth: float


@dataclass(frozen=True)
class Question:
    words: tuple[Word, ...]
    vintage: int | None
    other_years: frozenset[str]  # in the text, and not the vintage: a wine may have one in its name
    colour: str | None  # given beside the words
    grapes: Mapping[str, tuple[int, ...]]  # grape_id to the places of its words
    marks: tuple[str, ...]  # its numbers and single letters, in their order
    in_another_script: bool = False  # Cyrillic, say: no word of it can be compared

    @property
    def worth(self) -> float:
        return sum(word.worth for word in self.words)


@dataclass(frozen=True)
class Fit:
    """How well a wine fits a question."""

    wine: Wine
    explained: float  # share of the question that the wine accounts for
    stated: float  # share of the wine's own name that the question has
    read_as: Mapping[str, str]
    unexplained: tuple[str, ...]  # words of the question that name something, and that the wine does not have
    left_over: tuple[str, ...]  # those, and the ones that say little, like "dry"
    unstated: tuple[str, ...]  # telling words of its producer that the question does not have
    unstated_initials: tuple[str, ...]  # others of its producer, like "J." or "Valley"
    unstated_name: tuple[str, ...]  # of its name, that the question lacks and that may tell two wines apart
    against: tuple[str, ...]  # what the question says that the wine is not
    unsure: tuple[str, ...]  # what else keeps it from being this wine for sure, in words
    shares_producer: bool  # the question has a telling word of its producer
    marks: tuple[str, ...]  # of the question

    @property
    def rank(self) -> float:
        """Rounded, so that two wines that fit equally well are equal, whatever the last digits of the sums."""
        return round(self.explained + _rules()["stated_weighs"] * self.stated, 9)

    @property
    def names_house(self) -> bool:
        """Whether the question says who made the wine, as far as the producer's name tells that."""
        return self.shares_producer and not self.unstated

    @property
    def is_in_full(self) -> bool:
        """Whether the question has the producer's name and the wine's, written alike, and nothing else that names a wine."""
        unstated = self.unstated_initials or self.unstated_name
        return self.names_house and not (unstated or self.left_over or self.read_as)


@cache
def _rules() -> dict[str, Any]:
    return settings.config("search")


# --- the question ---------------------------------------------------------------------------------------------------


def words_of(text: str) -> list[str]:
    """The words as in mart_wine_words. The apostrophe goes first: such names are there without the mark too."""
    return list(dict.fromkeys(_each_word(text)))


def _each_word(text: str) -> list[str]:
    return ontology.normalise(_APOSTROPHE.sub("", text)).split()


@cache
def _not_the_wine() -> re.Pattern[str]:
    return re.compile("|".join(_rules()["not_the_wine"]), re.IGNORECASE)


def understood(
    text: str, known: Mapping[str, int], vintage: int | None = None, colour: str | None = None
) -> Question:
    """What is asked. `known` has the words of the names that are there, with how many producers use each."""
    text = _not_the_wine().sub(" ", text)
    years = {int(y) for y in _YEAR.findall(text) if int(y) <= settings.today().year}
    said = _each_word(_YEAR.sub(" ", text))
    every = [part for w in said if w not in _rules()["passed_over"] for part in _parts(w, known)]
    words = list(dict.fromkeys(every))
    readings = _readings(words, known)
    vintage = vintage or (next(iter(years)) if len(years) == 1 else None)
    return Question(
        tuple(Word(w, r, _worth(w, r, known)) for w, r in zip(words, readings, strict=True)),
        vintage,
        frozenset(str(year) for year in years - {vintage}),
        colour,
        # Of all words, because a grape may share one with the rest of the name: "Blanc de Noir, Pinot Noir".
        {grape: tuple(words.index(every[i]) for i in places) for grape, places in _grapes(every).items()},
        _marks(every),
        any(map(str.isalpha, text)) and not re.search("[a-z]", " ".join(said)),
    )


def _marks(words: Iterable[str]) -> tuple[str, ...]:
    """Numbers and single letters, which name a parcel, a barrel or a level: "Block 7", "Cuvée B". A year is none here."""
    marks = [w for w in words if w.isdigit() or len(w) == 1 and w not in _rules()["letters_that_are_words"]]
    return tuple(w for w in marks if not _YEAR.fullmatch(w))


def _parts(word: str, known: Mapping[str, int]) -> list[str]:
    """A word that is in no name, nor nearly in one, as the two it was run together from: "saintveran"."""
    least = _rules()["letters_of_a_part"]
    nearly = partial(process.extractOne, scorer=OSA.distance, score_cutoff=min(_edits(word), 1))
    if word in known or len(word) > _rules()["longest_word_to_cut"] or nearly(word, known.keys()):
        return [word]
    cuts = [(word[:i], word[i:]) for i in range(least, len(word) - least + 1)]
    cuts = [(ontology.normalise(a), ontology.normalise(b)) for a, b in cuts]
    both = [cut for cut in cuts if cut[0] in known and cut[1] in known]
    return [*max(both, key=lambda cut: min(known[cut[0]], known[cut[1]]))] if both else [word]


def _edits(word: str) -> int:
    """How many letters of a word may be wrong. One with a number in it is never misspelt."""
    return 0 if re.search(r"\d", word) else sum(len(word) >= n for n in _rules()["letters_for_an_edit"])


def _readings(words: Sequence[str], known: Mapping[str, int]) -> list[dict[str, float]]:
    """For each word, the known words it may stand for, and the cost of each."""
    rules, vocabulary = _rules(), list(known)
    joined = [a + b for a, b in zip(words, words[1:], strict=False)]
    most = len(rules["letters_for_an_edit"])
    distances = process.cdist(words, vocabulary, scorer=OSA.distance, score_cutoff=most, dtype=np.uint8)
    found = []
    for i, word in enumerate(words):
        costs = {word: 0.0} if word in known else {}
        costs |= dict.fromkeys(rules["short_for"].get(word, []), 0.0)
        costs |= {j: rules["cost_of_joining"] for j in joined[max(i - 1, 0) : i + 1] if j in known}
        for other, edits in _misspelt(word, distances[i], vocabulary):
            costs.setdefault(other, edits * rules["cost_of_an_edit"] / len(word))
        if len(word) >= rules["letters_of_a_start"] and (word not in known or i == len(words) - 1):
            longer = sorted((w for w in vocabulary if w.startswith(word)), key=lambda w: -known[w])
            for other in longer[:_SPELLINGS]:
                costs[other] = min(costs.get(other, math.inf), rules["cost_of_a_start"])
        found.append(costs)
    return found


def _misspelt(word: str, distances: Any, vocabulary: Sequence[str]) -> list[tuple[str, int]]:
    """Known words so few letters away that this may be one of them, nearest first."""
    places = np.flatnonzero((distances > 0) & (distances <= _edits(word))).tolist()
    near = [(vocabulary[i], int(distances[i])) for i in places]
    return sorted(near, key=lambda n: n[1])[:_SPELLINGS]


def _tells(word: str, producers: int = 1) -> float:
    """How much a word says about which wine it is. One like "winery" says little, however few houses are named so."""
    worth: float = math.log(_rules()["producers"] / producers)
    return min(worth, _rules()["worth_of_a_general_word"]) if word in _general_words() else worth


@cache
def _house_words() -> frozenset[str]:
    """What many houses call themselves, so that it does not tell two of them apart."""
    return frozenset(settings.config("recommendations")["matching"]["generic_words"])


@cache
def _general_words() -> frozenset[str]:
    return _house_words() | frozenset(settings.config("recommendations")["matching"]["wine_words"])


def _worth(word: str, readings: Mapping[str, float], known: Mapping[str, int]) -> float:
    """What a word is worth in the likeliest reading: "chardonay", in few names, is a common word misspelt."""
    return min([_tells(word), *(_tells(w, known[w]) + cost for w, cost in readings.items() if w in known)])


def _grapes(words: Sequence[str]) -> dict[str, tuple[int, ...]]:
    """The grapes the question names, by their longest names. "Red" is a colour here, not a blend."""
    found: dict[str, tuple[int, ...]] = {}
    taken = {i for i, word in enumerate(words) if _colour(word)}
    whole = [_rules()["short_for"].get(word, [word])[0] for word in words]
    for size in (3, 2, 1):
        for start in range(len(words) - size + 1):
            places = tuple(range(start, start + size))
            grape = None if taken >= set(places) else ontology.grape_id(" ".join(whole[start : start + size]))
            if grape:
                found[grape] = places
                taken |= set(places)
    return found


# --- the wines ------------------------------------------------------------------------------------------------------


def outside(
    con: duckdb.DuckDBPyConnection, questions: Sequence[Question], known: Mapping[str, int]
) -> list[list[Fit]]:
    """For each question the outside wines that come nearest, the best fit first. Which count as found, `is_it` says."""
    return [
        sorted((fit(question, w, known) for w in near), key=lambda f: -f.rank)
        for question, near in zip(questions, _candidates(con, questions), strict=True)
    ]


def known_words(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Every word of the outside wines' names, with how many producers use it."""
    return dict(con.execute("SELECT word, producers FROM mart_wine_words ORDER BY word").fetchall())


def _candidates(con: duckdb.DuckDBPyConnection, questions: Sequence[Question]) -> list[list[Wine]]:
    """For each question the wines that share the most telling words with it. The tables are read once for all of them."""
    readings = [
        (n, i, other, max(word.worth - cost, 0.0))
        for n, question in enumerate(questions)
        for i, word in enumerate(question.words)
        for other, cost in word.readings.items()
    ]
    if not readings:
        return [[] for _ in questions]
    best = con.execute(
        """
        WITH readings AS (
            SELECT unnest(?::INTEGER[]) AS question, unnest(?::INTEGER[]) AS asked, unnest(?::VARCHAR[]) AS word,
                unnest(?::DOUBLE[]) AS gain
        ),
        hits AS (
            SELECT question, asked, gain, unnest(wine_numbers) AS wine_number FROM mart_wine_words JOIN readings USING (word)
        ),
        words AS (SELECT question, wine_number, asked, max(gain) AS gain FROM hits GROUP BY ALL)
        SELECT question, wine_number FROM words GROUP BY question, wine_number
        QUALIFY row_number() OVER (PARTITION BY question ORDER BY round(sum(gain), 6) DESC, wine_number) <= ?
        """,
        [*map(list, zip(*readings, strict=True)), _rules()["candidates"]],
    ).fetchall()
    rows = queries.rows(
        con,
        "SELECT * FROM mart_wine_names WHERE wine_number IN (SELECT unnest(?::INTEGER[]))",
        [sorted({n for _, n in best})],
    )
    # What is usual in a place is known of the wines on record only: a source of outside wines states the grape.
    wines: dict[int, Wine] = {row["wine_number"]: row | {"usual_grapes": []} for row in rows}
    near: list[list[Wine]] = [[] for _ in questions]
    for question, number in sorted(best):
        near[question].append(wines[number])
    return near


def fit(question: Question, wine: Wine, known: Mapping[str, int]) -> Fit:
    """How well a wine fits the question, and what speaks against it."""
    producer, name = set(wine["producer_words"]), set(wine["name_words"])
    every = set(_every(wine))
    grapes = {*wine["grape_ids"], *wine["usual_grapes"]}
    same_grape = {i for grape, places in question.grapes.items() if grape in grapes for i in places}
    of_its_grape = _of_grapes(grape for grape in question.grapes if grape in wine["grape_ids"])
    lost, used, read_as, left_over = 0.0, {*question.other_years} & every, dict[str, str](), list[Word]()
    for i, word in enumerate(question.words):
        cost, reading = min(((c, w) for w, c in word.readings.items() if w in every), default=(math.inf, ""))
        if reading:
            used.add(reading)
        if i in same_grape or _colour(word.text) == wine["colour"] is not None:
            continue
        lost += min(cost, word.worth)
        if cost >= word.worth:
            left_over.append(word)
        elif cost:
            read_as[word.text] = reading
    worth = {w: _tells(w, known.get(w, 1)) for w in producer | name}
    telling = {w for w in producer if len(w) > 1 and worth[w] >= _rules()["telling"]}
    asked = _colours_asked(question, every)
    own_name = _own_name(wine) - of_its_grape | _colours_unsaid(question, wine, asked)
    return Fit(
        wine,
        explained=1 - lost / question.worth if question.worth else 0.0,
        stated=math.fsum(worth[w] for w in worth.keys() & used) / (math.fsum(worth.values()) or 1),
        read_as=read_as,
        unexplained=tuple(w.text for w in left_over if _names(w)),
        left_over=(
            *(w.text for w in left_over if w.text not in _rules()["same_wine_without"]),
            *sorted(question.other_years - every),
        ),
        unstated=_unused(telling, used),
        unstated_initials=_unused(producer - telling - _house_words(), used),
        unstated_name=_unused(own_name, used),
        against=tuple(_against(question, wine, every, asked)),
        unsure=tuple(_unsure(question, wine, asked, used - producer)),
        shares_producer=any(_is_used(w, used) for w in telling),
        marks=question.marks,
    )


def _unused(words: Iterable[str], used: set[str]) -> tuple[str, ...]:
    return tuple(sorted(w for w in words if not _is_used(w, used)))


def _own_name(wine: Wine) -> set[str]:
    """The words of its name that may tell it from others: not a colour or its place, which are known beside the name."""
    return {*wine["name_words"]} - {*_rules()["same_wine_without"]} - {*words_of(wine["place"] or "")}


def _colours_asked(question: Question, every: Iterable[str]) -> set[str | None]:
    """The colour that is stated: beside the words, or in one that is neither in the wine's name, as in "Cheval Blanc", nor in
    that of a grape."""
    if question.colour:
        return {question.colour}
    of_grapes = {i for grape, places in question.grapes.items() if not _is_blend(grape) for i in places}
    words = [w.text for i, w in enumerate(question.words) if i not in of_grapes and w.text not in every]
    return {_colour(word) for word in words} - {None}


def _colours_unsaid(question: Question, wine: Wine, asked: set[str | None]) -> set[str]:
    """Words of the wine's name for a colour that follows from nothing in the question: "Grenache" is no "Grenache Blanc", but
    "Meritage" is a red wine all the same."""
    follow = asked | {wine["colour"] if g in wine["grape_ids"] else _colour_of(g) for g in question.grapes}
    return {w for w in wine["name_words"] if _colour(w) not in follow | {None}}


def _unsure(question: Question, wine: Wine, asked: set[str | None], beyond: set[str]) -> Iterator[str]:
    """What keeps a wine that fits from being the one asked for, for sure. `beyond` has the words found outside its producer."""
    colour = wine["colour"]
    if not (beyond or asked or question.grapes):
        yield "the question names only the producer"
    if asked and not colour:
        yield "its colour is not known here"
    said = asked | {_colour(word.text) for word in question.words}
    expected = {colour, *map(_colour, wine["name_words"])} - {None}  # a White Zinfandel is a rosé
    if colour and not said & expected and {_colour_of(grape) for grape in question.grapes} - {None, colour}:
        yield f"it is {colour}, which the question does not say"
    for grape in question.grapes:
        if grape in wine["usual_grapes"] and not _of_grapes([grape]) <= {*wine["name_words"]}:
            yield f"nobody stated its grape, and {ontology.entry('grape', grape)['name']} is only usual in its place"
    grapes = [] if "wine_id" in wine else [grape for grape in wine["grape_ids"] if not _is_blend(grape)]
    if len(grapes) > 1:
        yield f"the sources give it different grapes: {', '.join(ontology.entry('grape', g)['name'] for g in grapes)}"


def _of_grapes(grapes: Iterable[str]) -> set[str]:
    return {word for grape in grapes for word in grape.split("_")}


def _names(word: Word) -> bool:
    """Whether a word is part of what a house or a wine is called: a telling one, or one like "Père" or "Cellars"."""
    return word.worth >= _rules()["telling"] or word.text in _house_words()


def _is_used(word: str, used: Iterable[str]) -> bool:
    """Whether the question has the word, or its other spelling: "baker" and "bakers" both stand for "Baker's"."""
    if len(word) == 1 or word.isdigit():
        return word in used
    return any(word == u or word + "s" == u or u.endswith(word) and len(u) == len(word) + 1 for u in used)


@cache
def _colour(word: str) -> str | None:
    colours = settings.config("extraction")["matching"]["colour_words"]
    return next((colour for colour, names in colours.items() if word in names), None)


def _against(question: Question, wine: Wine, every: set[str], asked: set[str | None]) -> Iterator[str]:
    """Colour and grape that the question states and the wine contradicts."""
    grapes = {g: places for g, places in question.grapes.items() if not _is_blend(g)}
    if wine["colour"] and asked - {wine["colour"]}:
        yield "colour"
    of_one = wine["grape_ids"] and not any(map(_is_blend, wine["grape_ids"]))
    for grape, places in grapes.items():
        named = grape in wine["grape_ids"] or all(set(question.words[i].readings) & every for i in places)
        white_in_red = wine["colour"] == "red" and _colour_of(grape) == "white"
        if not named and (of_one or white_in_red):
            yield "grape"


@cache
def _is_blend(grape: str) -> bool:
    """Whether an id of the grape list names a blend, whose grapes nobody says."""
    return bool(ontology.entry("grape", grape).get("is_blend"))


@cache
def _colour_of(grape: str) -> str | None:
    return ontology.entry("grape", grape).get("colour")


# --- the answer -----------------------------------------------------------------------------------------------------


def find(
    con: duckdb.DuckDBPyConnection,
    text: str,
    *,
    vintage: int | None = None,
    colour: str | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """The wines a text may mean, the best fit first: outside wines, and those that are or were in the cellar.

    `wines` and `in_the_cellar` hold what fits. `other_wines_like_it` has names alone, each with why it is not the wine
    asked for, or what to ask the person first.
    """
    return find_each(con, [{"text": text, "vintage": vintage, "colour": colour}], limit=limit)[0]


def find_each(
    con: duckdb.DuckDBPyConnection,
    labels: Sequence[Mapping[str, Any]],
    *,
    limit: int = 5,
    recorded: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """`find` for several labels at once, as on a photo of a shelf: each with `text`, and `vintage` and `colour` if known.
    `recorded` are wines the person has that are in no table yet: producer, vintage and name.
    The tables are read once for all of them. Raises ValueError for more than anyone reads off a photo."""
    _refuse_too_much(labels)
    own = _own_wines(con)
    known = {w: 1 for wine in own for w in _every(wine)} | known_words(con)
    asked = [understood(x["text"], known, x.get("vintage"), x.get("colour")) for x in labels]
    others = outside(con, asked, known)
    found = [hits(fits) for fits in others]
    about = _references(con, [f for fits in found for f in fits[:limit]])
    answers = [
        _answer(question, own, fits, there, known, about, limit, recorded)
        for question, fits, there in zip(asked, others, found, strict=True)
    ]
    of_these = [
        [(f.wine["reference_ids"], q.vintage) for f in fits[:limit]]
        for q, fits in zip(asked, found, strict=True)
    ]
    portrait.add(con, answers, of_these)
    return answers


def _refuse_too_much(labels: Sequence[Mapping[str, Any]]) -> None:
    most, longest = _rules()["labels_at_once"], _rules()["letters_of_a_label"]
    if len(labels) > most:
        raise ValueError(f"At most {most} labels can be looked up at once, and these are {len(labels)}.")
    for number, label in enumerate(labels, 1):
        if len(label["text"]) > longest:
            raise ValueError(
                f"The text of label {number} is longer than {longest} letters: give only the wine's name."
            )


def _answer(
    asked: Question,
    own: Sequence[Wine],
    others: Sequence[Fit],
    found: Sequence[Fit],
    known: Mapping[str, int],
    about: Mapping[str, Mapping[str, Any]],
    limit: int,
    recorded: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    mine = sorted((fit(asked, w, known) for w in own), key=partial(_place_of_own, asked))
    found_mine = [f for f in mine if is_it(f)]
    near = [] if found or found_mine else [f for f in (*mine, *others) if is_near(f)]
    return {
        "asked": {
            "words": [w.text for w in asked.words],
            "vintage": asked.vintage,
            "colour": asked.colour,
        },
        "said": _said(found, found_mine, near, general=not found and any(map(is_it, others)))
        if asked.words and not asked.in_another_script
        else _names_nothing(asked),
        **({"theirs": _theirs(asked, own, found_mine, recorded)} if asked.words else {}),
        "in_the_cellar": [_described_own(f, found_mine, asked) for f in found_mine[:limit]],
        "wines": [_described(f, found, asked, about) for f in found[:limit]],
        "more_wines_fit": max(len(found) - limit, 0),
        "other_wines_like_it": [_told_apart(f) for f in near[:limit]],
    }


def _theirs(
    asked: Question, own: Sequence[Wine], found: Sequence[Fit], recorded: Sequence[Mapping[str, Any]]
) -> str:
    """Whether the wine asked for is the person's. "not on record" only when nothing of its maker is here either."""

    def of_the_year(wine: Mapping[str, Any]) -> bool:
        return asked.vintage is None or asked.vintage in wine["vintages"] or wine.get("vintage") == "undated"

    same = [f.wine for f in found if not doubts(f, found) and of_the_year(f.wine)]
    for column, status in _HELD:
        if any(wine[column] for wine in same):
            return status
    words = {w.text for w in asked.words}
    if just := [w for w in recorded if _maker_named(w["producer"], words) and of_the_year(w)]:
        return f"recorded a moment ago: {just[0]['called']}"
    if any(wine["bottles_ever"] for wine in same):
        return "had before"
    here = [f.wine for f in found] + [w for w in own if _maker_named(w["producer"], words)]
    called = dict.fromkeys(
        " ".join(str(w[c]) for c in ("producer", "name", "vintage") if w[c])
        for w in here
        if any(w[column] for column, _ in _HELD)
    )
    called |= dict.fromkeys(w["called"] for w in recorded if _maker_named(w["producer"], words))
    if called:
        return f"may be one of theirs, another wine or year of this maker is here: {'; '.join([*called][:3])}"
    return "not on record"


_HELD = (("bottles_here", "in the cellar"), ("bottles_open", "open"), ("bottles_on_order", "on order"))


def _maker_named(producer: str | None, words: set[str]) -> bool:
    """Whether these words name the maker: all of its own words are among them."""
    maker = set(words_of(producer or "")) - {w for w in _house_words() if len(w) > 1}
    return bool(maker) and maker <= words


def _place_of_own(asked: Question, fit: Fit) -> tuple[Any, ...]:
    """Where one of the cellar's own wines stands in the answer. Of equally good ones the year asked for goes first, then
    what is still there, and the rest is fixed, so that the same question has the same answer every time."""
    wine = fit.wine
    named = (wine["producer"] or "", wine["name"] or "", wine["vintage"] or 0, wine["wine_id"])
    return (-fit.rank, asked.vintage not in wine["vintages"], not wine["bottles_here"], *named)


def hits(fits: Sequence[Fit]) -> list[Fit]:
    """The wines that count as found, of those that `outside` gives, one named in full first, and then none of a house that is
    not named. None at all, when the question names no house and the wines of many fit it alike: its words are no name."""
    found = sorted((f for f in fits if is_it(f)), key=lambda f: not f.is_in_full)
    if found and found[0].is_in_full:
        return [f for f in found if f.names_house]
    alike = {tuple(f.wine["producer_words"]) for f in found if f.explained == found[0].explained}
    named = any(f.names_house for f in found)
    return found if named or len(alike) <= _rules()["too_many_producers"] else []


def is_it(fit: Fit) -> bool:
    """Whether the wine counts as found: nothing against it, little left over, and no word left over that names a wine,
    nor one like "Père" when the wine's own house has a name that was not asked for."""
    of_a_house = all(w in _house_words() for w in fit.unexplained)
    other = bool(fit.unexplained) and (bool(fit.unstated) or not of_a_house)
    return fit.explained >= _rules()["least_explained"] and not fit.against and not other


def is_near(fit: Fit) -> bool:
    """Whether a wine that is not the one asked for is worth naming: another wine of the house that the question names, or
    one that has most of the question and part of its house's name."""
    least = _rules()["least_explained_to_name"]["of_the_house" if fit.names_house else "of_another"]
    return fit.explained >= least and fit.shares_producer and not is_it(fit)


def _said(found: Sequence[Fit], mine: Sequence[Fit], near: Sequence[Fit], general: bool) -> str:
    """What to make of the answer, and where to look next: the label, then the web, and the person last."""
    if general and not mine:
        return "These words fit wines of many producers, so they name none. Look on the label for the producer or the wine's name."
    if any(not doubts(f, fits) for fits in (found, mine) for f in fits):
        return (
            "A wine here has the maker and the name asked for: `how_sure` says which, and whether its year is here too. The"
            " years of an outside wine are not that of the person's bottle."
        )
    if found or mine:
        alike = (
            "Only wines that are alike, and it may be another one. Settle what `check` names before taking their facts: from"
            " the label, else with your own web search, and only then by asking the person."
        )
        theirs = (
            " One wine of their cellar fits. When they speak of a bottle that they have, take it for that one and say so: then"
            " nothing has to be searched to find out which wine it is, neither on the web nor at a shop."
        )
        return alike + theirs if len(mine) == 1 else alike
    nothing = (
        "No stored wine fits. The stored data has gaps, so that says nothing about the wine itself. Search the web"
        " yourself next, by the wine's name and year only, and ask the person last. When they name the shop it is from, that"
        " shop's own site goes first: find_wine_shops has the words."
    )
    warning = " What is in other_wines_like_it is not this wine: don't take its facts."
    return nothing + warning if near else nothing


def _names_nothing(asked: Question) -> str:
    if asked.in_another_script:
        return "Names are compared in Latin letters only. Give the producer's and the wine's name in those."
    return "These words name no wine. Give the producer's or the wine's name as the label has it."


def _references(con: duckdb.DuckDBPyConnection, fits: Sequence[Fit]) -> dict[str, Mapping[str, Any]]:
    """The rows of the sources that these wines were made of. Only the columns that are shown: the texts are long."""
    rows = queries.rows(
        con,
        """
        SELECT reference_id, corpus, vintage, grapes, variety, region, country, abv, price_usd
        FROM dim_reference_wines WHERE reference_id IN (SELECT unnest(?::VARCHAR[]))
        """,
        [[i for f in fits for i in f.wine["reference_ids"]]],
    )
    return {row["reference_id"]: row for row in rows}


def _described(
    fit: Fit, found: Sequence[Fit], asked: Question, about: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """What the sources know of a wine, source by source."""
    return {
        "producer": fit.wine["producer"],
        "name": fit.wine["name"],
        "colour": fit.wine["colour"],
        "place": fit.wine["place"],
        **_how_well(fit, found, asked),
        "vintages": _spans(fit.wine["vintages"]),
        "sources": _sources([about[i] for i in fit.wine["reference_ids"]], asked.vintage),
    }


def _how_well(fit: Fit, found: Sequence[Fit], asked: Question) -> dict[str, Any]:
    """How sure it is that this is the wine, with what to settle before its facts are taken."""
    ask = doubts(fit, found)
    if ask:
        sure = "only alike"
    elif asked.vintage is None:
        sure = "same wine, no year asked"
    else:
        sure = "same wine and year" if asked.vintage in fit.wine["vintages"] else "same wine, other years"
    return {
        "how_sure": sure,
        "check": "; ".join(ask) or None,
        "fit": round(fit.explained, 2),
    }


def doubts(fit: Fit, found: Sequence[Fit]) -> list[str]:
    """Why a wine that fits may be another one all the same. Without any, the question has its producer and name in full, as
    they are written, and those of no other wine here."""
    producer, name = fit.wine["producer"], fit.wine["name"]
    why = []
    if producer is None:
        why.append("its producer is not known here")
    elif not fit.names_house or fit.unstated_initials:
        why.append(f"its producer is {producer}, which the question does not say in full")
    if fit.unstated_name:
        why.append(f"its name is {name}, which the question does not say in full")
    if name and _has_other_letters(name):
        why.append(f"its name is {name}, and only Latin letters were compared")
    if fit.left_over:
        why.append(f"it does not have {' '.join(fit.left_over)} in its name")
    why += [f"{word} was read as {other}" for word, other in fit.read_as.items()]
    why += fit.unsure
    house, own = (_marks(_each_word(text or "")) for text in (producer, name))
    if not why and fit.marks not in (house + own, own + house):
        why.append(
            f"its numbers and letters are {' '.join(house + own)}, and the question's {' '.join(fit.marks)}"
        )
    if not why and any(f.is_in_full and not _one_wine(f.wine, fit.wine) for f in found):
        why.append("another wine here has the same name, from another place or in another colour")
    return why


def _has_other_letters(text: str) -> bool:
    return any(c.isalpha() and c not in "ªº" and "LATIN" not in unicodedata.name(c, "") for c in text)


def _one_wine(a: Wine, b: Wine) -> bool:
    """Whether two rows are one wine, as far as names tell: a source may give a wider place than another, "California", or
    leave the grape out of the name."""
    houses = [{*w["producer_words"]} - _house_words() for w in (a, b)]
    general = {w for w in _house_words() if len(w) > 1}
    names = [_own_name(w) - general - _of_grapes(w["grape_ids"]) for w in (a, b)]
    places = [{*words_of(w["place"] or "")} for w in (a, b)]
    alike = all(a[c] == b[c] or not (a[c] and b[c]) for c in ("colour", "grape_ids"))
    return (
        alike
        and houses[0] == houses[1]
        and names[0] == names[1]
        and (places[0] <= {*b["other_words"]} or places[1] <= {*a["other_words"]})
    )


def _sources(rows: Sequence[Mapping[str, Any]], vintage: int | None) -> list[dict[str, Any]]:
    """Each corpus with its age and what it says: a price is that of its reviews, not today's."""
    said = []
    for corpus in dict.fromkeys(r["corpus"] for r in rows):
        own = [r for r in rows if r["corpus"] == corpus]
        prices, strengths = ([r[c] for r in own if r[c]] for c in ("price_usd", "abv"))
        grapes = dict.fromkeys(g for r in own for g in r["grapes"] or [r["variety"]] if g)
        of_year = [r for r in own if vintage and r["vintage"] == vintage]
        said.append(
            {
                "source": corpus,
                "collected": settings.config("corpora")["corpora"][corpus].get("collected"),
                "grapes": list(grapes),
                "region": next((r["region"] for r in own if r["region"]), None),
                "country": next((r["country"] for r in own if r["country"]), None),
                "abv": _range(strengths),
                "price_usd_then": _range(prices),
                "price_usd_then_of_this_vintage": _range([r["price_usd"] for r in of_year if r["price_usd"]]),
            }
        )
    return said


def _range(values: Sequence[float]) -> str | None:
    if not values:
        return None
    low, high = min(values), max(values)
    return f"{low:g}" if low == high else f"{low:g} to {high:g}"


def _spans(years: Sequence[int]) -> str | None:
    """Years as a person writes them: "1997, 2004-2007"."""
    spans: list[list[int]] = []
    for year in sorted(years):
        if spans and year == spans[-1][1] + 1:
            spans[-1][1] = year
        else:
            spans.append([year, year])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans) or None


def _told_apart(fit: Fit) -> dict[str, Any]:
    """A wine that is not the one asked for: its name, and why. What else is known of it is left out on purpose."""
    producer, left_over = fit.wine["producer"], " ".join(fit.unexplained)
    why = []
    if "colour" in fit.against:
        why.append(f"It is {fit.wine['colour']}, and the wine asked for is not.")
    if "grape" in fit.against:
        why.append("It is made of another grape.")
    if fit.unexplained and fit.unstated:
        why.append(
            f"Its producer is {producer}, and the question says {left_over}: ask whether that is one house."
        )
    elif fit.unexplained:
        why.append(f"{producer} is known, but not with {left_over}.")
    elif not why:
        why.append("Too much of the question would have to be misspelt.")
    return {k: fit.wine[k] for k in ("producer", "name", "place", "colour")} | {"why_not": " ".join(why)}


# --- the cellar's own wines -----------------------------------------------------------------------------------------


# dim_wines has every wine ever recorded whose place is known; the other two also those whose place is not, as long as
# they are here or on order.
_ON_RECORD = """
WITH wines AS (
    SELECT wine_id, nullif(producer, 'Unknown producer') AS producer, concat_ws(' ', cuvee, classification) AS name,
        appellation_label AS place, vintage, is_nv,
        CASE WHEN NOT starts_with(colour_basis, 'likely') THEN colour END AS colour,
        CASE WHEN starts_with(colour_basis, 'likely') THEN 'most likely ' || colour END AS likely_colour,
        CASE WHEN starts_with(colour_basis, 'likely') THEN colour_basis END AS likely_basis,
        w.grapes, w.usual_grapes, w.country, w.region, a.hierarchy
    FROM dim_wines AS w LEFT JOIN dim_appellations AS a USING (appellation_id)
    UNION ALL
    SELECT DISTINCT wine_id, producer, cuvee, appellation, vintage, NULL, colour, NULL, NULL, grapes, usual_grapes, country, region,
        hierarchy
    FROM mart_cellar_current WHERE wine_id NOT IN (SELECT wine_id FROM dim_wines)
    UNION
    SELECT wine_id, producer, cuvee, appellation, vintage, NULL, colour, NULL, NULL, grapes, [], country, region, NULL
    FROM mart_on_order
    WHERE wine_id NOT IN (SELECT wine_id FROM dim_wines UNION ALL SELECT wine_id FROM mart_cellar_current)
),
bottles AS (
    SELECT wine_id, count(*) FILTER (status = 'in_cellar') AS bottles_here,
        count(*) FILTER (status = 'opened') AS bottles_open,
        count(*) FILTER (status NOT IN ('on_order', 'cancelled', 'arrived_broken')) AS bottles_ever,
        count(*) FILTER (status = 'on_order') AS bottles_on_order
    FROM fct_cellar_inventory WHERE is_current GROUP BY wine_id
)
SELECT wines.* REPLACE (nullif(name, '') AS name),
    coalesce(bottles_here, 0) AS bottles_here, coalesce(bottles_ever, 0) AS bottles_ever,
    coalesce(bottles_open, 0) AS bottles_open,
    coalesce(bottles_on_order, 0) AS bottles_on_order
FROM wines LEFT JOIN bottles USING (wine_id) ORDER BY wine_id
"""


def _own_wines(con: duckdb.DuckDBPyConnection) -> list[Wine]:
    """The wines on record, also those that are drunk."""
    look_up = queries.to_look_up(con)
    return [
        wine
        | {
            "vintage": wines.when(wine),
            "vintages": [wine["vintage"]],
            "look_up": look_up.get(wine["wine_id"]),
            "grape_ids": wine["grapes"] or [],
            "usual_grapes": wine["usual_grapes"] or [],
            "producer_words": words_of(wine["producer"] or ""),
            "name_words": words_of(wine["name"] or ""),
            "other_words": words_of(
                " ".join(wine[c] or "" for c in ("place", "region", "country", "hierarchy"))
            ),
        }
        for wine in queries.rows(con, _ON_RECORD)
    ]


def _every(wine: Wine) -> Iterable[str]:
    return (*wine["producer_words"], *wine["name_words"], *wine["other_words"])


def _described_own(fit: Fit, found: Sequence[Fit], asked: Question) -> dict[str, Any]:
    shown = ("wine_id", "producer", "name", "place", "vintage", "colour", "bottles_here", "bottles_ever")
    maybe = {k: fit.wine[k] for k in ("bottles_on_order", "look_up") if fit.wine[k]}
    if fit.wine["likely_colour"]:
        maybe["colour"] = fit.wine["likely_colour"]
        maybe["colour_rests_on"] = queries.RESTS_ON[fit.wine["likely_basis"]]
    return {k: fit.wine[k] for k in shown} | maybe | _how_well(fit, found, asked)
