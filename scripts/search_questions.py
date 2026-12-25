#!/usr/bin/env python3
"""Make up questions a person might type about the reference wines, to measure the search with (scripts/measure_search.py).

It knows the wines only as dim_reference_wines holds them and shares no code with the search. The questions hold names from
the datasets, whose licences keep them private: write them outside the repository.

Producers are split by a salted hash of their name, so that all wines of one are on the same side: `tune` is for choosing the
settings in config/search.yaml, `test` for the numbers that are reported. "Château Bélisse" and "Belisse" are one producer, and
one is left out when its spellings fall on two sides. Within a side there are five kinds of question:

present          the wine is in the data
absent_producer  every wine of its producer is taken out of the data first
absent_wine      this wine is taken out, others of the producer stay; its name has a word that none of theirs has and that
                 few producers use, so not "Estate" or "Reserve"
absent_number    this wine is taken out, and one stays whose name differs by a number or a single letter: "Bin 7", "Bin 9".
                 The size of a box and the shares of a blend are no such numbers
absent_colour    asked for by its grape alone, "Grenache", where only the "Grenache Blanc" is there: the wines of that grape in
                 its usual colour are taken out

`ids` has the rows that hold the wine asked for, or that are taken out.

Usage: search_questions.py <registry.duckdb> <out.json> [--each N] [--asked <older.json> ...]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import duckdb

from wine_registry import settings

SALT = "cellar-search-1"
COMMON = 20  # producers that use a word of a name
TUNE_SHARE = 30  # percent of the producers
KINDS = {"absent_producer": 12, "absent_wine": 24}  # percent of the producers of a side; the rest is present
SPECIAL = {"absent_number": 100, "absent_colour": 50}  # percent, of the producers that have such wines
HOUSE_WORDS = frozenset(settings.config("recommendations")["matching"]["generic_words"])
COLOUR_WORDS = {
    word for names in settings.config("extraction")["matching"]["colour_words"].values() for word in names
}
NO_GRAPE = COLOUR_WORDS | {"blend", "meritage", "portuguese", "style", "champagne", "sparkling"}
SAYS_LITTLE = COLOUR_WORDS | {"blend", "wine", "nv"}
NEIGHBOURS = {
    "a": "sq",
    "e": "wr",
    "i": "uo",
    "o": "ip",
    "u": "yi",
    "n": "bm",
    "m": "n",
    "s": "ad",
    "t": "ry",
    "r": "et",
    "l": "k",
}
MISHEARD = (
    ("ph", "f"),
    ("ei", "ie"),
    ("ie", "ei"),
    ("ll", "l"),
    ("tt", "t"),
    ("nn", "n"),
    ("y", "i"),
    ("ch", "sh"),
    ("c", "k"),
)
Wine = dict[str, Any]


def plain(text: str) -> str:
    split = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in split if not unicodedata.combining(c))


def words(text: str | None) -> list[str]:
    return re.findall(r"[^\W_]+", plain(text or ""))


def share(*parts: str) -> int:
    """A number from 0 to 99 that depends on nothing but the salt and the parts."""
    return int(hashlib.sha256("|".join((SALT, *parts)).encode()).hexdigest()[:8], 16) % 100


def read(database: Path) -> list[Wine]:
    with duckdb.connect(str(database), read_only=True) as con:
        found = con.execute(
            "SELECT reference_id, title, producer, vintage, variety, colour, coalesce(appellation_label, region) AS place"
            " FROM dim_reference_wines WHERE producer IS NOT NULL ORDER BY reference_id"
        )
        names = [d[0] for d in found.description or []]
        wines = [dict(zip(names, row, strict=True)) for row in found.fetchall()]
    for wine in wines:
        wine["maker"] = house(wine["producer"])
        wine["name"] = own_name(wine)
    return wines


def house(producer: str) -> str:
    """A producer's name without what many call themselves: "Domaine Arsène Quillon Père & Fils" is "arsenequillon"."""
    every = words(producer)
    return "".join([w for w in every if w not in HOUSE_WORDS] or every)


def own_name(wine: Wine) -> str:
    """The title without the producer, the year, the place in brackets and the grape at its end."""
    name = wine["title"].removeprefix(wine["producer"]).strip()
    if wine["vintage"]:
        name = name.replace(str(wine["vintage"]), "", 1).strip()
    name = re.sub(r"\([^()]*(\([^()]*\))?[^()]*\)$", "", name).strip()
    for end in (wine["variety"], wine["place"]):
        if end and plain(name).endswith(plain(end)):
            name = name[: len(name) - len(end)].strip()
    return re.sub(r"^NV ", "", name)


def side_of(maker: str, spellings: Iterable[str]) -> str | None:
    """None when it depends on the spelling."""
    sides = {
        "tune" if share("side", name) < TUNE_SHARE else "test"
        for name in (maker, *("".join(words(spelling)) for spelling in spellings))
    }
    return sides.pop() if len(sides) == 1 else None


# --- how it is typed ------------------------------------------------------------------------------------------------


def typed(wine: Wine, rng: random.Random, brand: bool = False) -> tuple[str, str]:
    """One question about the wine, and which form it has. `brand` says that its name alone tells it apart."""
    maker, name, grape = wine["producer"], wine["name"], wine["variety"] or ""
    place, year = wine["place"] or "", str(wine["vintage"] or "")
    forms = {
        "producer, name": (3, [maker, name]),
        "producer, name, year": (3, [maker, name, year]),
        "producer, name, grape": (2, [maker, name, grape]),
        "producer, grape, place": (0 if name else 3, [maker, grape, place]),
        "producer in short, name, grape": (2, [short(maker), name, grape]),
        "the whole label": (2, [maker, name, grape, place, year, rng.choice(LABEL)]),
        "name, grape": (4 if brand else 0, [name, grape]),
        "name, a word, year": (
            4 if brand else 0,
            [name, rng.choice(("blend", "wine", "red wine", "bottle")), year],
        ),
    }
    if not name:  # a producer and a grape: the grape has to be there
        forms = {
            k: (w, p if grape in p else [*p, grape])
            for k, (w, p) in forms.items()
            if not k.startswith("name")
        }
    [form] = rng.choices(list(forms), [weight for weight, _ in forms.values()])
    text = " ".join(part for part in forms[form][1] if part)
    if form == "the whole label":
        return text, form
    return careless(text, rng), form


LABEL = (
    "Estate Bottled 750 ml",
    "Alc. 14.1% by vol.",
    "Product of the winery, contains sulfites",
    "Mis en bouteille au château 75 cl",
)


def short(maker: str) -> str:
    """As people name a producer: without the first word when it only says what it is, and at most two words."""
    kept = maker.split()
    if len(kept) > 1 and plain(kept[0]).strip(".") in (
        "domaine",
        "chateau",
        "weingut",
        "bodegas",
        "bodega",
        "tenuta",
        "cantina",
        "quinta",
        "vina",
    ):
        kept = kept[1:]
    return " ".join(kept[:2] if len(kept) > 2 and len(kept[1]) > 3 else kept[:3])


def careless(text: str, rng: random.Random) -> str:
    """Lower case, no accents, a word out of place, a slip of the finger or the ear, a name that stops half-way."""
    if rng.random() < 0.7:
        text = plain(text)
    if rng.random() < 0.6:
        text = re.sub(r"[^\w\s]", rng.choice(("", " ")), text)
    parts = text.split()
    if len(parts) > 2 and rng.random() < 0.1:
        parts.insert(rng.randrange(len(parts)), parts.pop())
    if rng.random() < 0.25:
        longest = sorted(range(len(parts)), key=lambda i: -len(parts[i]))[:3]
        at = rng.choice(longest)
        parts[at] = slip(parts[at], rng)
    if len(parts) > 1 and len(parts[-1]) > 6 and rng.random() < 0.1:
        parts[-1] = parts[-1][: rng.randint(4, len(parts[-1]) - 2)]
    return " ".join(parts)


def slip(word: str, rng: random.Random) -> str:
    if len(word) < 5 or not word.isalpha():
        return word
    at = rng.randrange(1, len(word) - 1)
    heard = [(a, b) for a, b in MISHEARD if a in word[1:]]
    ways: list[Callable[[], str]] = [
        lambda: word[:at] + word[at + 1 :],
        lambda: word[:at] + word[at] + word[at:],
        lambda: word[:at] + word[at + 1] + word[at] + word[at + 2 :],
        lambda: word[:at] + rng.choice(NEIGHBOURS.get(word[at], word[at])) + word[at + 1 :],
    ]
    if heard:
        a, b = rng.choice(heard)
        ways += [lambda: word[0] + word[1:].replace(a, b, 1)] * 2
    return rng.choice(ways)()


# --- the set --------------------------------------------------------------------------------------------------------


class Pool:
    """The wines of the producers that may be asked about, and what tells them apart."""

    def __init__(self, wines: list[Wine], left_out: set[str]):
        self.of: dict[str, list[Wine]] = defaultdict(list)
        self.makers_of: dict[str, set[str]] = defaultdict(set)
        colours: dict[str, Counter[str]] = defaultdict(Counter)
        for wine in wines:
            self.of[wine["maker"]].append(wine)
            for word in words(wine["name"]):
                self.makers_of[word].add(wine["maker"])
            if wine["variety"] and wine["colour"]:
                colours[" ".join(words(wine["variety"]))][wine["colour"]] += 1
        # The usual colour of each grape that is not named by one.
        self.colour = {
            grape: count.most_common(1)[0][0]
            for grape, count in colours.items()
            if not NO_GRAPE & set(grape.split())
        }
        self.sides = {
            maker: side_of(maker, {w["producer"] for w in own})
            for maker, own in sorted(self.of.items())
            if maker not in left_out
        }

    def picked(self, maker: str) -> tuple[str, Wine, list[Wine]] | None:
        """A kind of question, a wine to ask about, and the rows that are the right answer or that are taken out."""
        own, number = self.of[maker], share("kind", maker)
        rng = random.Random(share("pick", maker))  # noqa: S311 - a seeded draw, to repeat it
        numbered, coloured = with_sibling(own), [w for w in own if self.bare(w)]
        if numbered and number < SPECIAL["absent_number"]:
            wine = rng.choice(numbered)
            return "absent_number", wine, [w for w in own if one_name(w, wine)]
        if coloured and number < SPECIAL["absent_colour"]:
            wine = rng.choice(coloured)
            name, grape = self.bare(wine) or ("", "")
            asked = wine | {"name": name, "variety": None, "place": None}
            of_grape = [w for w in own if grape in " ".join(words(own_label(w))) or is_blend(w)]
            return "absent_colour", asked, [w for w in of_grape if w["colour"] in (self.colour[grape], None)]
        if number < KINDS["absent_producer"]:
            return "absent_producer", rng.choice(own), own
        if number < KINDS["absent_wine"]:
            rare = {w for wine in own for w in words(wine["name"]) if len(self.makers_of[w]) < COMMON}
            apart = [w for w in own if only_its(w, own, rare)]
            if not apart:
                return None
            wine = rng.choice(apart)
            return "absent_wine", wine, [w for w in own if one_name(w, wine)]
        wine = rng.choice(own)
        return "present", wine, [w for w in own if same_wine(w, wine)]

    def is_brand(self, wine: Wine) -> bool:
        return any(len(w) > 4 and len(self.makers_of[w]) <= 2 for w in words(wine["name"]))

    def bare(self, wine: Wine) -> tuple[str, str] | None:
        """The name without its colour word, and its grape, when that would be the name of a wine of another colour."""
        every = words(own_label(wine))
        left = [w for i, w in enumerate(every) if w not in COLOUR_WORDS and not joins(every, i)]
        grape = next(
            (" ".join(left[i:]) for i in range(len(left)) if " ".join(left[i:]) in self.colour), None
        )
        other = grape and wine["colour"] and self.colour[grape] != wine["colour"]
        return (" ".join(left), grape) if grape and other and len(left) < len(every) else None


def questions(wines: list[Wine], each: int, left_out: set[str]) -> dict[str, Any]:
    pool, found = Pool(wines, left_out), defaultdict(list)
    for maker, side in pool.sides.items():
        if side and (picked := pool.picked(maker)):
            found[side, picked[0]].append(picked[1:])
    out: dict[str, Any] = {}
    for (side, what), some in sorted(found.items()):
        rng = random.Random(f"{SALT} {side} {what}")  # noqa: S311 - a seeded draw, to repeat it
        chosen = rng.sample(some, min(each if what == "present" else each // 2, len(some)))
        asked = []
        for wine, rows in chosen:
            query, form = typed(wine, rng, what[-6:] not in ("number", "colour") and pool.is_brand(wine))
            asked.append({"query": query, "form": form, "ids": [w["reference_id"] for w in rows]})
        out.setdefault(side, {})[what] = asked
    return out


def own_label(wine: Wine) -> str:
    """Its name with the grape, which the title may leave out."""
    return (
        wine["name"]
        if set(words(wine["variety"])) <= set(words(wine["name"]))
        else f"{wine['name']} {wine['variety']}"
    )


def joins(every: list[str], i: int) -> bool:
    """Whether a word only joins a colour to a grape: "Rosé of Pinot Noir"."""
    return every[i] in ("of", "de", "di") and i > 0 and every[i - 1] in COLOUR_WORDS


def is_blend(wine: Wine) -> bool:
    return bool(NO_GRAPE & set(words(wine["variety"])))


def marks(wine: Wine) -> list[str]:
    """The numbers and single letters of its name."""
    name = re.sub(r"\b\d+([.,]\d+)? ?(l|ml|%)(?!\w)", " ", wine["name"].lower())
    return [w for w in words(name) if len(w) == 1 or w.isdigit()]


def with_sibling(own: Iterable[Wine]) -> list[Wine]:
    """The wines from which another of the house differs by nothing but its numbers and single letters."""
    by_rest: dict[tuple[str, ...], list[Wine]] = defaultdict(list)
    for wine in own:
        by_rest[tuple(sorted(set(words(wine["name"])) - set(marks(wine))))].append(wine)
    alike = [some for some in by_rest.values() if len({tuple(marks(w)) for w in some}) > 1]
    return [wine for some in alike for wine in some if marks(wine)]


def only_its(wine: Wine, own: Iterable[Wine], rare: set[str]) -> bool:
    """Its name has a longer word that no wine of the producer has under another name."""
    others = [w for w in own if not one_name(w, wine)]
    taken = {word for w in others for word in (*words(w["name"]), *words(w["variety"]))}
    taken |= set(words(wine["producer"]))
    return bool(others) and any(len(w) > 4 and w in rare - taken for w in words(wine["name"]))


def one_name(a: Wine, b: Wine) -> bool:
    """The same words but for those of colour, grape and place, whatever their order, and "vineyards" for "vineyard"; the same
    numbers in the same order."""
    grapes = {word for w in (a, b) for word in words(w["variety"])}
    names = [{x.rstrip("s") for x in {*words(without_place(w))} - SAYS_LITTLE - grapes} for w in (a, b)]
    return names[0] == names[1] and marks(a) == marks(b)


def without_place(wine: Wine) -> str:
    """Its name without the whole name of its place: "Rosso di Montalcino" keeps all when the place is a Brunello."""
    return f" {' '.join(words(wine['name']))} ".replace(f" {' '.join(place(wine)) or '-'} ", " ")


def place(wine: Wine) -> tuple[str, ...]:
    """The words of its place, without the state in brackets behind it."""
    return tuple(words(re.sub(r"\(.*\)", "", wine["place"] or "")))


def same_wine(a: Wine, b: Wine) -> bool:
    """The same name, place, colour and grape, whatever the year. Each but the name may be missing on one side, and a blend
    is named in many ways."""
    places = {place(w) for w in (a, b)} - {()}
    colours = {w["colour"] for w in (a, b) if w["colour"]}
    grapes = [set(words(w["variety"])) for w in (a, b)]
    of_one = all(grapes) and not is_blend(a) and not is_blend(b)
    return (
        one_name(a, b)
        and len(places) <= 1
        and len(colours) <= 1
        and not (of_one and not grapes[0] & grapes[1])
    )


def asked_before(files: Iterable[Path], wines: Iterable[Wine]) -> set[str]:
    """The producers that an older set of questions was about: what came out for them may have been seen."""
    maker = {w["reference_id"]: w["maker"] for w in wines}
    sets = [json.loads(file.read_text(encoding="utf-8")) for file in files]
    ids = {
        i
        for kinds in sets
        for some in kinds.values()
        for asked in some.values()
        for q in asked
        for i in q["ids"]
    }
    return {maker[i] for i in ids if i in maker}


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("database", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--each", type=int, default=3000, help="questions per side about wines that are there"
    )
    parser.add_argument(
        "--asked", type=Path, nargs="*", default=[], help="older sets, whose producers are left out"
    )
    args = parser.parse_args()
    wines = read(args.database)
    made = questions(wines, args.each, asked_before(args.asked, wines))
    args.out.write_text(json.dumps(made, ensure_ascii=False, indent=1), encoding="utf-8")
    for side, kinds in made.items():
        print(side, {what: len(asked) for what, asked in kinds.items()})


if __name__ == "__main__":
    main()
