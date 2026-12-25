"""Whether a grape or a place was named: people dictate, and a transcript hears "barrel oh" for Barolo.

A reader who knows wine is quick to add a name nobody said. So the name it understood is held against the words it says
stand for it. What stands there as written, or cut short as people do, was said. What only sounds alike may be a plain slip,
which the rest of the sentence settles, or an ordinary word ("summer" is near Merlot): that is for the person to say.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from functools import cache, lru_cache

from rapidfuzz import fuzz

from .. import ontology, settings

SAID, TO_CONFIRM, NOT_MEANT = "said", "to_confirm", "not_meant"
UNDERSTOOD, CONFIRMED = "understood", "confirmed"
COUNT = (SAID, UNDERSTOOD, CONFIRMED)


def known(kind: str) -> dict[str, str]:
    """Every normalised name of the grapes or the places to its id, as people speak of them."""
    if kind == "grape":
        return ontology.all_names(kind)
    spoken = settings.ontology("taste_words")["places"]
    return ontology.all_names(kind) | {name: key for key, names in spoken.items() for name in names}


def basis(kind: str, key: str, heard: str) -> str | None:
    """How the words name the grape or the place: `said`, `to_confirm`, or None when they can't."""
    said, everyday = ontology.normalise(heard), settings.ontology("taste_words")["everyday"]
    stands = written(kind, key, heard)
    if stands:
        return TO_CONFIRM if stands in everyday else SAID
    either = (said, said.removesuffix("s"))
    if key in (meant := next((_short(kind)[one] for one in either if one in _short(kind)), ())):
        return SAID if len(meant) == 1 else TO_CONFIRM
    is_another = any(one in known(k) and one not in everyday for one in either for k in ("grape", "place"))
    return TO_CONFIRM if not is_another and _sounds_like(kind, key, said) else None


def may_be_a_slip(kind: str, key: str, heard: str) -> bool:
    """Whether the words are no more than close to the name. An ordinary word that is a name as well, and a short form of
    several names, leave a choice, and that is the person's."""
    said = ontology.normalise(heard)
    is_short = any(one in _short(kind) for one in (said, said.removesuffix("s")))
    return basis(kind, key, heard) == TO_CONFIRM and not is_short and not written(kind, key, heard)


def written(kind: str, key: str, words: str) -> str | None:
    """The name of the grape or the place that stands in the words, in the plural or not. A longer name goes before one that
    is part of it: Petite Sirah is not Syrah. A place is named by one inside it: "Chablis Premier Cru" is Chablis."""
    names = known(kind)
    found = dict(_names_in(names, words))
    for (start, end), name in found.items():
        around = [names[n] for (s, e), n in found.items() if s <= start and end <= e and e - s > end - start]
        if names[name] == key and all(_is_in(kind, other, key) for other in around):
            return name
    return None


def _names_in(names: Mapping[str, str], words: str) -> Iterator[tuple[tuple[int, int], str]]:
    """Every known name in the words, with where it stands."""
    spoken = ontology.normalise(words).split()
    longest = 1 + max(name.count(" ") for name in names)
    for start in range(len(spoken)):
        for end in range(start + 1, min(len(spoken), start + longest) + 1):
            name = " ".join(spoken[start:end])
            if one := next((n for n in (name, name.removesuffix("s")) if n in names), None):
                yield (start, end), one


def _is_in(kind: str, key: str, other: str) -> bool:
    """Whether it is the other one, or a place within it."""
    return key == other or (kind == "place" and other in ontology.path(key))


@cache
def _short(kind: str) -> dict[str, tuple[str, ...]]:
    """How people cut a name short, to the ids of what they can mean."""
    written_down = settings.ontology("taste_words")[f"short_{kind}s"]
    return {
        said: tuple(known(kind)[ontology.normalise(name)] for name in names)
        for said, names in written_down.items()
    }


def _sounds_like(kind: str, key: str, said: str) -> bool:
    least = settings.config("recommendations")["taste"]["name_likeness"]
    return any(_likeness(name, said) >= least for name, other in known(kind).items() if other == key)


def _likeness(name: str, said: str) -> float:
    """How much a name is like the words, 0 to 100, by letters or by sound. A short name has too little sound of its own:
    "more" sounds like Maury, and "when" like Wien."""
    letters = fuzz.ratio(said.replace(" ", ""), name.replace(" ", ""))
    sound, other = sound_of(said), sound_of(name)
    enough = settings.config("recommendations")["taste"]["sound_letters"]
    return max(letters, fuzz.ratio(sound, other)) if min(len(sound), len(other)) >= enough else letters


@lru_cache(maxsize=2**14)
def sound_of(name: str) -> str:
    """A name or a word as an English ear hears it, roughly: what is spelled differently and sounds the same is the same."""
    text = name.replace(" ", "")
    for pattern, sound in settings.ontology("taste_words")["sounds"]:
        text = re.sub(pattern, sound, text)
    return text
