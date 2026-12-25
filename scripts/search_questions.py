#!/usr/bin/env python3
"""Make up questions a person might type about the reference wines, to measure the search with (scripts/measure_search.py).

It knows the wines only as dim_reference_wines holds them and shares no code with the search. The questions hold names from
the datasets, whose licences keep them private: write them outside the repository.

Producers are split by a salted hash of their name, so that all wines of one are on the same side: `tune` is for choosing the
settings in config/search.yaml, `test` for the numbers that are reported. Within a side there are three kinds of question:

present          the wine is in the data
absent_producer  every wine of its producer is taken out of the data first
absent_wine      this wine is taken out, others of the producer stay; its name has a word that none of theirs has and that
                 few producers use, so not "Estate" or "Reserve"

Usage: search_questions.py <registry.duckdb> <out.json> [--each N]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import duckdb

SALT = "cellar-search-1"
COMMON = 20  # producers that use a word of a name
TUNE_SHARE = 30  # percent of the producers
KINDS = {"absent_producer": 12, "absent_wine": 24}  # percent of the producers of a side; the rest is present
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
            "SELECT reference_id, title, producer, vintage, variety, coalesce(appellation_label, region) AS place"
            " FROM dim_reference_wines WHERE producer IS NOT NULL ORDER BY reference_id"
        )
        names = [d[0] for d in found.description or []]
        wines = [dict(zip(names, row, strict=True)) for row in found.fetchall()]
    for wine in wines:
        wine["maker"] = "".join(words(wine["producer"]))
        wine["name"] = own_name(wine)
    return wines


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


def kind(maker: str) -> tuple[str, str]:
    side = "tune" if share("side", maker) < TUNE_SHARE else "test"
    number = share("kind", maker)
    return side, next((k for k, below in KINDS.items() if number < below), "present")


# --- how it is typed ------------------------------------------------------------------------------------------------


def typed(wine: Wine, rng: random.Random, brand: bool) -> tuple[str, str]:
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


def questions(wines: list[Wine], each: int) -> dict[str, Any]:
    by_maker: dict[str, list[Wine]] = defaultdict(list)
    makers_of: dict[str, set[str]] = defaultdict(set)
    for wine in wines:
        by_maker[wine["maker"]].append(wine)
        for word in words(wine["name"]):
            makers_of[word].add(wine["maker"])
    pools: dict[tuple[str, str], list[tuple[Wine, list[Wine]]]] = defaultdict(list)
    for maker, own in sorted(by_maker.items()):
        side, what = kind(maker)
        rare = {word for wine in own for word in words(wine["name"]) if len(makers_of[word]) < COMMON}
        picked = pick(own, what, rare, random.Random(share("pick", maker)))
        if picked:
            pools[side, what].append(picked)
    out: dict[str, Any] = {}
    for (side, what), pool in sorted(pools.items()):
        rng = random.Random(f"{SALT} {side} {what}")
        chosen = rng.sample(pool, min(each if what == "present" else each // 2, len(pool)))
        asked = []
        for wine, same in chosen:
            brand = any(len(w) > 4 and len(makers_of[w]) <= 2 for w in words(wine["name"]))
            query, form = typed(wine, rng, brand)
            asked.append({"query": query, "form": form, "ids": [w["reference_id"] for w in same]})
        out.setdefault(side, {})[what] = asked
    return out


def pick(own: list[Wine], what: str, rare: set[str], rng: random.Random) -> tuple[Wine, list[Wine]] | None:
    """A wine to ask about, with the rows that are the right answer, or that are taken out."""
    if what == "absent_wine":
        own_words = {id(w): set(words(w["name"])) for w in own}
        apart = [w for w in own if only_its(w, own, own_words, rare)]
        if not apart:
            return None
        wine = rng.choice(apart)
        return wine, [w for w in own if words(w["name"]) == words(wine["name"])]
    wine = rng.choice(own)
    return wine, (own if what == "absent_producer" else [w for w in own if same_name(w, wine)])


def only_its(wine: Wine, own: Iterable[Wine], own_words: dict[int, set[str]], rare: set[str]) -> bool:
    """Its name has a longer word that no wine of the producer has under another name."""
    others = [w for w in own if words(w["name"]) != words(wine["name"])]
    taken = set().union(
        *(own_words[id(w)] | set(words(w["variety"])) for w in others), words(wine["producer"])
    )
    return bool(others) and any(len(w) > 4 and w in rare - taken for w in own_words[id(wine)])


def same_name(a: Wine, b: Wine) -> bool:
    """The same name, grape and place, whatever the year. The place may be missing on one side."""
    places = {tuple(words(w["place"])) for w in (a, b) if w["place"]}
    return (
        words(a["name"]) == words(b["name"])
        and words(a["variety"]) == words(b["variety"])
        and len(places) <= 1
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("database", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--each", type=int, default=3000, help="questions per side about wines that are there"
    )
    args = parser.parse_args()
    made = questions(read(args.database), args.each)
    args.out.write_text(json.dumps(made, ensure_ascii=False, indent=1), encoding="utf-8")
    for side, kinds in made.items():
        print(side, {what: len(asked) for what, asked in kinds.items()})


if __name__ == "__main__":
    main()
