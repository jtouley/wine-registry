"""A dish described in words, read with the word list of ontology/food_pairing_rules.yaml: what is in it, what is said to be
left out, and what is not known. Two main ingredients that want different wines are two dishes. No model is called.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from typing import Any

from rapidfuzz import fuzz, process
from rapidfuzz.distance import OSA

from .. import ontology, settings
from . import clean, wishes
from .refusals import REFUSED
from .wishes import BREAK, VINTAGE, Wishes, words_of

CATEGORIES = ("protein", "cooking_method", "sauce_base")
_HALFWAY = ("fat", "umami", "weight")
_PARTING = frozenset({BREAK, "and", "or", "with", "in", "on", "then", "but", "for"})

_WHOSE = re.compile(r"\w+['\u2019]s\b")

type _Phrase = tuple[str, ...]


@dataclass(frozen=True)
class _Lexicon:
    phrases: Mapping[_Phrase, Mapping[str, Any]]
    groups: Mapping[_Phrase, str]  # the group of the lexicon each is listed in
    ignored: frozenset[_Phrase]
    before: Mapping[_Phrase, frozenset[str]]  # a negation, to the words that carry it on
    after: frozenset[_Phrase]
    made_of: frozenset[_Phrase]
    passed_over: frozenset[str]
    read_as: Mapping[_Phrase, _Phrase]
    forms: Mapping[str, str]  # a word as people write it, in the plural too, to the word of the lexicon
    longest: int

    def knows(self, phrase: _Phrase) -> bool:
        return any(
            phrase in group for group in (self.phrases, self.ignored, self.before, self.after, self.made_of)
        )


@dataclass(frozen=True)
class _Found:
    """A phrase of the dish: its words as written, its place among them, and its entry in the lexicon."""

    shown: str
    start: int
    end: int
    entry: Mapping[str, Any]
    group: str


@dataclass
class Dish:
    """The traits, 0 to 5, and the categories; `sources` has the words that brought each."""

    name: str
    attributes: dict[str, float | None]
    categories: dict[str, str | None]
    sources: dict[str, str] = field(default_factory=dict)


def nothing() -> Dish:
    """No food at all: only what was asked of the wine counts."""
    traits = settings.ontology("food_pairing_rules")["attributes"]
    return Dish("", {t: 0.0 for t in traits} | {"weight": None}, dict.fromkeys(CATEGORIES))


@dataclass(frozen=True)
class Reading:
    words: tuple[str, ...]
    dishes: tuple[Dish, ...]  # none when no food was named; several when one wine has to do for all
    understood: tuple[str, ...]
    left_out: tuple[str, ...]
    unknown: tuple[tuple[str, ...], ...]  # words side by side that are not known, as they were written
    refused: frozenset[int]  # which of those a negation stands before
    respelled: Mapping[str, str]
    wishes: Wishes
    has_a_main: bool  # False when an unknown word may be what the dish is about, with nothing else named that could be


# --- the word list --------------------------------------------------------------------------------------------------


@cache
def _lexicon() -> _Lexicon:
    rules = settings.ontology("food_pairing_rules")
    negations = rules["negations"]
    entries = [
        (_key(spelling), entry, group)
        for group, named in rules["lexicon"].items()
        for name, entry in named.items()
        for spelling in (name, *entry.get("also", []))
    ]
    listed = [
        *map(_key, (*rules["ignored"], *negations["before"], *negations["after"], *rules["made_of"])),
        *(_key(p) for pair in rules["read_as"].items() for p in pair),
    ]
    forms = _plurals([*(key for key, *_ in entries), *listed])

    def key(phrase: str) -> _Phrase:
        return tuple(forms.get(w, w) for w in words_of(phrase))

    phrases: dict[_Phrase, Mapping[str, Any]] = {}
    for words, entry, _ in entries:
        singular = tuple(forms.get(w, w) for w in words)
        if singular in phrases:
            raise ValueError(f"food_pairing_rules.yaml: {' '.join(words)!r} is there twice")
        phrases[singular] = entry
    of_the_wine = settings.ontology("wine_wishes")
    passed_over = (
        *rules["ignored"],
        *of_the_wine["cues"],
        *of_the_wine["passed_over"],
        *of_the_wine["followed_by"],
    )
    ignored, after, made_of = (
        frozenset(map(key, words)) for words in (passed_over, negations["after"], rules["made_of"])
    )
    return _Lexicon(
        phrases,
        {key(" ".join(words)): group for words, _, group in entries},
        ignored,
        {key(p): frozenset(joining) for p, joining in negations["before"].items()},
        after,
        made_of,
        frozenset(negations["passed_over"]),
        {_key(p): _key(meant) for p, meant in rules["read_as"].items()},
        forms,
        longest=max(map(len, (*phrases, *listed))),
    )


def _key(phrase: str) -> _Phrase:
    return tuple(words_of(phrase))


def _plurals(known: Collection[_Phrase]) -> dict[str, str]:
    """Each plural of a word in the lists, to the word: but for one that means something else by itself, as "chips" do."""
    words = {w for phrase in known for w in phrase}
    forms: dict[str, str] = {}
    for word in words:
        plurals = [
            *([] if word.endswith("s") else [word + "s"]),
            *([word + "es"] if word.endswith(("s", "x", "z", "ch", "sh", "o", "i")) else []),
        ]
        plurals += [word[:-1] + "ies"] if word.endswith("y") else []
        forms |= {p: word for p in plurals if (p,) not in known}
    return forms


@cache
def _words_meant() -> tuple[list[str], frozenset[str]]:
    """The words a slip of the pen can stand for, and those of them that name a food."""
    lexicon = _lexicon()
    in_food = {w for p in lexicon.phrases for w in p}
    food = in_food | {w for w, one in lexicon.forms.items() if one in in_food}
    return sorted(w for w in {w for p in lexicon.ignored for w in p} | food if len(w) > 3), frozenset(food)


@cache
def _words_of_wines() -> frozenset[str]:
    """Every word in the name of a grape, a place or a country: "noir" is no "nori"."""
    names = [*ontology.all_names("grape"), *ontology.all_names("place"), *ontology.countries()]
    return frozenset(w for name in names for w in words_of(name))


@cache
def _respelled(word: str) -> str | None:
    """The word of the lexicon that an unknown one is a slip of the pen for."""
    rule = settings.ontology("food_pairing_rules")["spelling"]
    if word in rule["heard_as"]:
        return str(rule["heard_as"][word])
    if word.isdigit() or word in rule["other_words"] or word in _words_of_wines():
        return None
    known, food = _words_meant()
    near = [w for w, *_ in process.extract(word, known, scorer=OSA.distance, score_cutoff=1, limit=None)]
    for kind, letters in rule["slips"].items():
        meant = [w for w in near if len(word) >= letters and _slip(word, w) == kind]
        if meant := [w for w in meant if w in food] or meant:
            return meant[0] if len({_lexicon().forms.get(w, w) for w in meant}) == 1 else None
    if len(word) < rule["alike"]["letters"]:
        return None
    found = process.extractOne(word, known, scorer=fuzz.ratio, score_cutoff=rule["alike"]["likeness"])
    return found[0] if found and not word.endswith(found[0]) else None  # "unsalted" is not "salted"


def _slip(word: str, meant: str) -> str | None:
    """The kind of the one slip between two words, as the ontology names them; None for a changed first letter."""
    at = next(
        (i for i, (a, b) in enumerate(zip(word, meant, strict=False)) if a != b), min(len(word), len(meant))
    )
    if len(word) != len(meant):
        longer = max(word, meant, key=len)
        if longer[at] in (longer[at - 1 : at], longer[at + 1 : at + 2]):
            return "doubled"
        return None if at == 0 else "missing" if len(word) < len(meant) else "extra"
    if word[at : at + 2] == meant[at : at + 2][::-1]:
        return "swapped"
    if at == 0:
        return None
    return "vowel" if {word[at], meant[at]} <= set("aeiouy") else "other"


# --- reading --------------------------------------------------------------------------------------------------------


def read(description: str, names: Collection[str] = ()) -> Reading:
    """`names` are the words in the names of the wines at home: none of them is a slip of the pen for a food."""
    lexicon = _lexicon()
    written = words_of(description)
    for phrase, meant in lexicon.read_as.items():
        written = _replaced(written, phrase, meant)
    known = {w for p in (*lexicon.phrases, *lexicon.ignored, *lexicon.before, *lexicon.after) for w in p}
    known |= {*lexicon.forms, *names}
    respelled = {w: r for w in written if w not in known and (r := _respelled(w))}
    words = [lexicon.forms.get(w, w) for w in (respelled.get(w, w) for w in written)]
    spans = list(_split(words, lexicon))
    asked = wishes.read(
        written,
        {p for start, end in spans if _is_a_food(words[start:end], lexicon) for p in range(start, end)},
        is_a_wine=lambda name: bool(ontology.grape_meant(name) or ontology.resolve(name)),
        all_food={
            p for start, end in spans if tuple(words[start:end]) in lexicon.phrases for p in range(start, end)
        },
    )
    shown = [respelled.get(w, w) for w in written]
    found, left_out, unknown = _sorted(shown, words, spans, asked.used, lexicon)
    runs = _runs(unknown)
    named = {p for f in (*found, *left_out) for p in range(f.start, f.end)}
    return Reading(
        tuple(written),
        _dishes(found, left_out, words, lexicon),
        tuple(f.shown for f in found),
        tuple(f.shown for f in left_out),
        tuple(tuple(written[p] for p in run) for run in runs),
        frozenset(i for i, run in enumerate(runs) if _is_refused(run, unknown, asked)),
        {w: respelled[w] for i, w in enumerate(written) if w in respelled and i in named},
        asked,
        _has_a_main(
            found,
            words,
            [r for r in runs if not unknown[r[0]] and not _is_no_food(r, words, found, description)],
        ),
    )


def _is_refused(run: Sequence[int], unknown: Mapping[int, bool], asked: Wishes) -> bool:
    """The name of a wine by what was made of it (see refusals.py), anything else by the word right before it."""
    named = {asked.places[p] for p in run if p in asked.places}
    return REFUSED in named if named else unknown[run[0]]


def _replaced(words: list[str], phrase: _Phrase, meant: _Phrase) -> list[str]:
    out: list[str] = []
    at = 0
    while at < len(words):
        if tuple(words[at : at + len(phrase)]) == phrase:
            out.extend(meant)
            at += len(phrase)
        else:
            out.append(words[at])
            at += 1
    return out


def _is_a_food(phrase: Sequence[str], lexicon: _Lexicon) -> bool:
    """A name of several words, in which a "red" or a "dry" says nothing of the wine: red onion, dry rub. "White wine" may."""
    return len(phrase) > 1 and phrase[-1] != "wine" and lexicon.knows(tuple(phrase))


def _split(words: Sequence[str], lexicon: _Lexicon) -> Iterator[tuple[int, int]]:
    """Where each phrase starts and ends: the longest known one at every point, or a single word."""
    start = 0
    while start < len(words):
        ends = range(min(start + lexicon.longest, len(words)), start, -1)
        end = next((e for e in ends if lexicon.knows(tuple(words[start:e]))), start + 1)
        yield start, end
        start = end


def _sorted(
    shown: Sequence[str],
    words: Sequence[str],
    spans: Iterable[tuple[int, int]],
    used: frozenset[int],
    lexicon: _Lexicon,
) -> tuple[list[_Found], list[_Found], dict[int, bool]]:
    """What the dish has, what it is said to be without, and the places of unknown words, with whether each is refused."""
    found: list[_Found] = []
    left_out: list[_Found] = []
    unknown: dict[int, bool] = {}
    negation: _Phrase | None = None  # the one that still waits for the phrase it leaves out
    for start, end in spans:
        phrase = tuple(words[start:end])
        if used.intersection(range(start, end)):
            negation = None
        elif phrase in lexicon.phrases:
            one = _Found(
                " ".join(shown[start:end]), start, end, lexicon.phrases[phrase], lexicon.groups[phrase]
            )
            unwanted = negation or tuple(words[end : end + 1]) in lexicon.after
            (left_out if unwanted else found).append(one)
            negation = _reaches_on(negation, words[end : end + 1], lexicon)
        elif phrase in lexicon.before:
            negation = phrase
        elif not lexicon.knows(phrase) and phrase != (BREAK,) and not _is_a_count(phrase[0]):
            unknown[start] = negation is not None
            negation = None
        elif not (negation and _carries_on(phrase, lexicon, negation)):
            negation = None
    return found, left_out, unknown


def _reaches_on(negation: _Phrase | None, behind: Sequence[str], lexicon: _Lexicon) -> _Phrase | None:
    """The negation, if it goes on: in "without cream or chilli" it reaches the second through the joining word."""
    return negation if negation and lexicon.before[negation].intersection(behind) else None


def _is_a_count(word: str) -> bool:
    """A number, but for one that can be a vintage."""
    return word.isdigit() and not VINTAGE.fullmatch(word)


def _carries_on(phrase: _Phrase, lexicon: _Lexicon, negation: _Phrase) -> bool:
    return set(phrase) <= lexicon.passed_over | lexicon.before[negation]


def _runs(places: Iterable[int]) -> list[list[int]]:
    """Places side by side together: "pouilly fume" is one name."""
    runs: list[list[int]] = []
    for place in sorted(places):
        if runs and runs[-1][-1] == place - 1:
            runs[-1].append(place)
        else:
            runs.append([place])
    return runs


# --- one dish or several --------------------------------------------------------------------------------------------


def _dishes(
    found: list[_Found], left_out: list[_Found], words: Sequence[str], lexicon: _Lexicon
) -> tuple[Dish, ...]:
    """A dish for each main ingredient that wants another wine, with all the rest of the plate; mostly one."""
    if any(not f.entry.get("alone") for f in found):
        found = [f for f in found if not f.entry.get("alone")]
    if not found:
        return ()
    desserts = [f for f in found if f.group == "desserts"]
    food = [f for f in found if f.group != "desserts"]
    is_savoury = any(_is_savoury(f.entry) for f in food)
    if not is_savoury:
        return (_combined(found, left_out),)
    food = [
        replace(f, entry=f.entry["savoury"]) if "savoury" in f.entry else f
        for f in _settled(food, words, lexicon)
    ]
    dishes = [_combined(_served_with(food, main), left_out, main.shown) for main in _mains(food)]
    dishes = dishes or [_combined(food, left_out)]
    if desserts:
        dishes.append(_combined(desserts, left_out, desserts[0].shown))
    return tuple(dishes)


def _is_savoury(entry: Mapping[str, Any]) -> bool:
    """Food that a "pie" or an apple beside it doesn't make a dessert of: not cream, a nut or a fruit."""
    return "savoury" not in entry and (
        "protein" in entry or bool(entry.get("umami")) or bool(entry.get("salt"))
    )


def _settled(found: list[_Found], words: Sequence[str], lexicon: _Lexicon) -> list[_Found]:
    """A "tuna steak" is tuna: the usual meat of a dish gives way to the main ingredient named right before it, or behind
    "made of"."""

    def real(i: int, one: _Found) -> _Found | None:
        behind = (f for f in found[i + 1 :] if tuple(words[one.end : f.start]) in lexicon.made_of)
        before = (f for f in reversed(found[:i]) if not _PARTING.intersection(words[f.end : one.start]))
        return next((f for f in (*before, *behind) if _is_main(f.entry)), None)

    return [
        replace(one, shown=f"{other.shown} {one.shown}", entry=_made_with(one.entry, other.entry))
        if one.entry.get("usual")
        and (other := real(i, one))
        and other.entry.get("protein") != one.entry["protein"]
        else one
        for i, one in enumerate(found)
    ]


def _is_main(entry: Mapping[str, Any]) -> bool:
    """What a dish is made of. Cured meat, cheese and an egg go on top of it."""
    groups = settings.ontology("food_pairing_rules")["main_ingredients"]
    return bool(entry.get("main")) or entry.get("protein") in (*(p for g in groups for p in g), "plant")


def _is_no_food(run: Sequence[int], words: Sequence[str], found: Sequence[_Found], description: str) -> bool:
    """Somebody or somewhere: "Emma's lasagna", "barbecue at Dave's", "grilled asparagus for Bob"."""
    rule, last = settings.ontology("food_pairing_rules")["no_food"], words[run[-1]]
    before, behind = words[run[0] - 1] if run[0] else "", words[run[-1] + 1 : run[-1] + 2]
    is_for_somebody = before == "for" and any(f.end < run[0] and not _is_a_side(f) for f in found)
    is_whose = last.endswith("s") and (
        any(f.start == run[-1] + 1 for f in found) or last in words_of(" ".join(_WHOSE.findall(description)))
    )
    return is_whose or is_for_somebody or before in rule["behind"] or bool({*behind} & {*rule["before"]})


def _has_a_main(found: Sequence[_Found], words: Sequence[str], unknown: Sequence[Sequence[int]]) -> bool:
    """`unknown` has the unknown words that may be food, those side by side together."""
    return not unknown or any(_may_be_all(f, words, unknown) for f in found)


def _is_a_side(one: _Found) -> bool:
    return one.group in settings.ontology("food_pairing_rules")["sides"]["groups"] or bool(
        one.entry.get("side")
    )


def _may_be_all(one: _Found, words: Sequence[str], unknown: Sequence[Sequence[int]]) -> bool:
    """Whether a dish can be about this. Of what goes on top of others, only when no unknown word stands before it but as
    what kind it is: "zlorp cheese", and not "zlorp with cheese". The "zlorp" of "zlorp chops" may be their meat."""
    described_by = [
        words[run[-1]]
        for run in unknown
        if run[-1] < one.start and not _PARTING.intersection(words[run[-1] : one.start])
    ]
    qualities = tuple(settings.ontology("food_pairing_rules")["no_food"]["endings"])
    is_described = bool(described_by)
    if _is_a_side(one) or (
        one.entry.get("usual") == "any" and not all(w.endswith(qualities) for w in described_by)
    ):
        return False
    if one.group in ("dishes", "desserts"):
        return True
    on_top, entry = settings.ontology("food_pairing_rules")["sides"]["on_top"], one.entry
    if one.group in on_top["groups"] or entry.get("protein") in on_top["proteins"] or entry.get("minor"):
        return is_described or one.start < unknown[0][0]
    return is_described or one.group != "eggs_and_plants" or _is_main(entry)


def _made_with(usual: Mapping[str, Any], real: Mapping[str, Any]) -> dict[str, Any]:
    """The dish without its usual meat: how fat, savoury and heavy it is lies halfway between the two."""
    own = {k: v for k, v in usual.items() if k != "protein"}
    return own | {t: (float(usual.get(t, 0)) + float(real.get(t, 0))) / 2 for t in _HALFWAY}


def _mains(food: Sequence[_Found]) -> list[_Found]:
    """The heaviest main ingredient of each group; none when they are all of one."""
    heaviest: dict[int, _Found] = {}
    for one in food:
        group = _group(one)
        if group is not None and _weight(one) > _weight(heaviest.get(group)):
            heaviest[group] = one
    return sorted(heaviest.values(), key=lambda f: f.start) if len(heaviest) > 1 else []


def _group(one: _Found) -> int | None:
    if one.entry.get("minor"):
        return None
    groups = settings.ontology("food_pairing_rules")["main_ingredients"]
    return next((i for i, group in enumerate(groups) if one.entry.get("protein") in group), None)


def _weight(one: _Found | None) -> float:
    return float(one.entry.get("weight") or 0) if one else -1.0


def _served_with(food: Sequence[_Found], main: _Found) -> list[_Found]:
    """All that is on the table but the main ingredients of the other dishes. Of a paella beside chicken, all but its shrimp."""
    others = {f.start for f in food if _group(f) is not None and _group(f) != _group(main)}
    return [
        replace(f, entry=_made_with(f.entry, main.entry)) if f.start in others else f
        for f in food
        if f.start not in others or f.group == "dishes"
    ]


# --- the traits -----------------------------------------------------------------------------------------------------


def _combined(found: Sequence[_Found], left_out: Sequence[_Found], name: str = "") -> Dish:
    """Each trait is the strongest contribution, not the sum."""
    names = settings.ontology("food_pairing_rules")["attributes"]
    dish = Dish(clean(name, 40), {n: 0.0 for n in names} | {"weight": None}, dict.fromkeys(CATEGORIES))
    _add_attributes(dish, found)
    _add_categories(dish, found, unwanted={f.entry.get("sauce_base") for f in left_out})
    caps = [f.entry["at_most"] for f in found if "at_most" in f.entry]
    caps += [f.entry["without"] for f in left_out if "without" in f.entry]
    for trait, limit in (item for cap in caps for item in cap.items()):
        dish.attributes[trait] = min(dish.attributes[trait] or 0.0, float(limit))
    return dish


def _add_attributes(dish: Dish, found: Sequence[_Found]) -> None:
    # Ingredients before words such as "spicy", so that of two equal contributions the reasons name the ingredient.
    for one in sorted(found, key=lambda f: "noun" in f.entry):
        for trait in dish.attributes.keys() & one.entry.keys():
            if one.entry[trait] > (dish.attributes[trait] or 0.0):
                dish.attributes[trait] = float(one.entry[trait])
                dish.sources[trait] = one.entry.get("noun", one.shown)


def _add_categories(dish: Dish, found: Sequence[_Found], unwanted: set[str | None]) -> None:
    """Each category from the first phrase that has one."""
    # The heaviest main ingredient is what the dish is about: steak with anchovy butter is a steak, lobster mac and cheese
    # is lobster.
    by_weight = sorted(found, key=lambda f: (_group(f) is None, -_weight(f)))
    for category, phrases in (("protein", by_weight), ("cooking_method", found), ("sauce_base", found)):
        barred = unwanted if category == "sauce_base" else set()
        first = next((f for f in phrases if f.entry.get(category) and f.entry[category] not in barred), None)
        if first:
            dish.categories[category] = first.entry[category]
            dish.sources[category] = first.entry.get("noun", first.shown)
