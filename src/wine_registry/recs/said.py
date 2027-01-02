"""What they said of wine, held against a bottle of theirs. Only their own words that still count; that they own or bought a
wine says nothing of their taste. A wish for one evening says nothing of it either, nor does what is meant for somebody else or
was said of a faulty bottle. A remark that was taken back or replaced is not in fct_taste_aspects at all."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import combinations
from typing import Any

import duckdb

from .. import ontology, settings
from ..queries import rows
from ..taste import vocabulary
from . import MIDDLE, clean, config
from .colour import colour_name
from .dish import Dish
from .liking import Liking, Named, Places, Wine, names_maker
from .liking import read as read_liking
from .rules import how_met
from .wishes import Limits, words_of

_LIKED, _DISLIKED = "liked", "disliked"
# The latest first, since the last word on a wine, a place or a taste is the one that counts. A reason that a later remark
# corrected (`corrected_by`) still counts in general, and no longer for the wine it was said of.
_TASTE = """
SELECT a.*, coalesce(a.subject, w.display_name) AS name, w.colour AS its_colour
FROM fct_taste_aspects AS a
LEFT JOIN dim_wines AS w ON list_contains(a.wine_ids, w.wine_id)
WHERE a.is_own AND a.meant_for = 'themselves' AND a.kind <> 'request' AND a.is_faulty IS NOT TRUE
ORDER BY a.said_on DESC NULLS LAST, a.noted_at DESC, a.aspect_id, w.wine_id
"""


@dataclass(frozen=True)
class Heard:
    """What their words come to for one bottle."""

    level: int = 0  # 2 this wine, liked; 1 its maker, place or grape; -1 something speaks against it
    likeness: float | None = None  # to what they liked, 0 to 100; None when nothing on record can be compared
    because: str | None = None  # what they liked, in their words
    against: str | None = None  # why it is not offered, in their words
    doubts: Sequence[str] = ()
    is_off_style: bool = False  # what speaks for many wines is against calling it their style

    @property
    def taste(self) -> float:
        """For the order: what they said of it first, then how near it is to what they liked, in a few steps."""
        near = 50 if self.likeness is None else self.likeness
        return self.level * 100 + round(near / config()["pairing"]["equal_liking"])


class Said:
    """What they ask for this time, `limits`, what they name `now` and the names the bottles are kept to (`named`), goes
    before what they said of it before: the very dislike that they ask against is then a doubt about the bottle, not a
    reason to keep it back. Every other dislike holds."""

    def __init__(
        self,
        con: duckdb.DuckDBPyConnection,
        places: Places,
        limits: Limits,
        now: Liking,
        named: Sequence[str],
    ) -> None:
        of_any = [_as_stored_alike(a) for a in rows(con, _TASTE)]
        said = [
            a for a in of_any if a["than"] is None
        ]  # a comparison says how two differ, not what they like
        self._limits = limits
        kept_to = read_liking(places, ", ".join(named) or None)[0].likes.named
        self._asked = [*now.likes.named, *kept_to]
        whole = [a for a in said if a["aspect_kind"] == "whole" and a["name"]]
        self._of_wines = [a for a in whole if a["about_kind"] != "winery"]
        self._of_makers = [a for a in whole if a["about_kind"] == "winery"]
        self._complaints = [  # also "softer than the other one"
            a
            for a in of_any
            if a["aspect_kind"] in ("axis", "word", "style")
            and a["feeling"] == _DISLIKED
            and not a["corrected_by"]
        ]
        # A grape or a place praised through wines of some colours counts for those; said in general, for every colour.
        colours: dict[str, set[str | None]] = {}
        for a in said:
            if a["aspect_kind"] in ("grape", "place") and a["term"] and a["feeling"] == _LIKED:
                colours.setdefault(a["term"], set()).add(a["its_colour"])
        self._of_names = [
            (named, a)
            for a in _last_words(
                (a for a in said if a["aspect_kind"] in ("grape", "place") and a["term"]), "term"
            )
            for named in read_liking(places, ontology.name(a["aspect_kind"], a["term"]))[0].likes.named
        ]
        self._praised_in = {
            named.name: colours[a["term"]]
            for named, a in self._of_names
            if a["feeling"] == _LIKED and None not in colours[a["term"]]
        }
        self._looks = {
            a["term"]: a
            for a in _last_words(
                _general([a for a in said if a["aspect_kind"] == "style" and a["term"]]), "term"
            )
            if a["feeling"] == _DISLIKED
        }
        wanted, unwanted = _wishes(_general(said))
        self._too_much = read_liking(places, None, ", ".join(unwanted) or None)[0].tastes
        self._tannin = _bothering_tannin(said)
        self._liked = _likings(
            places, self._of_wines, self._of_makers, self._of_names, self._praised_in, wanted, unwanted
        )
        # What they say of wine in general, for a wine of a colour that none of those speaks for.
        self._in_general = read_liking(places, ", ".join(wanted) or None, ", ".join(unwanted) or None)[0]
        self._wanted_in_general = read_liking(places, ", ".join(wanted))[0]
        # One liked wine or maker alone makes no style; a grape or a place they like does, and so do two of them.
        liked = [a for a in (*self._of_wines, *self._of_makers) if a["feeling"] == _LIKED]
        self._has_style = bool(wanted or unwanted or _speaks_widely(liked)) or any(
            a["feeling"] == _LIKED for _, a in self._of_names
        )

    def of(self, bottle: Mapping[str, Any], wine: Wine) -> Heard:
        counted = [liking for colours, liking in self._liked if not colours or wine.colour in colours]
        fits = [fit.points for liking in counted or [self._in_general] if (fit := liking.fit(wine))]
        asked = [named for named in self._asked if named.holds(wine)]
        level, because, against, doubts = self._verdict(bottle, wine, asked)
        looks = [(look, a) for look, a in self._looks.items() if look in _looks_of(bottle)]
        if held := next((a for look, a in looks if not self._asks_for(look, asked)), None):
            against, because, level = _quoted(held), None, 0
        elif looks:
            doubts, level = [*doubts, *(_quoted(a) for _, a in looks)], level if level > 0 else -1
        likely = []
        if level == 0 and not against:
            likely = self._likely_too_much(bottle, wine)
            doubts = [*doubts, *likely]
            level = -1 if doubts else 0
        likeness = max(fits, default=None)
        # Far from their style: from all they liked, of whatever colour, and from what they said in general that they want.
        # What they don't care for brings no wine near.
        everything = [self._wanted_in_general, *(liking for _, liking in self._liked)]
        of_all = [fit.points for liking in everything if (fit := liking.fit(wine))]
        is_far = bool(of_all) and max(of_all) < config()["pairing"]["good_from"]
        of_its_name = any(named.holds(wine) and a["feeling"] != _LIKED for named, a in self._of_names)
        is_off_style = bool(likely or looks or of_its_name) or (self._has_style and is_far)
        return Heard(level, likeness, because, against, doubts, is_off_style)

    def _verdict(
        self, bottle: Mapping[str, Any], wine: Wine, asked: Sequence[Named]
    ) -> tuple[int, str | None, str | None, list[str]]:
        """By the last word on this wine, else on its maker, else on its grape or place."""
        found: Mapping[str, Any] | None
        found, level = (
            next((a for a in self._of_wines if bottle["wine_id"] in (a["wine_ids"] or ())), None),
            2,
        )
        if found is None:
            found, level = next((a for a in self._of_makers if _is_by(a, bottle)), None), 1
        if found is None:
            held = [(n, a) for n, a in self._of_names if self._holds(n, a, wine)]
            found = held[0][1] if held else None
            if found and found["feeling"] == _DISLIKED:
                return _of_disliked_names(held, asked)
        if found is None:
            return self._of_complaints(bottle)
        if found["feeling"] == _LIKED:
            # Liked, and still with something against this very wine: "good, but softer than the other".
            since = _when(found) if level == 2 else ("", "")  # a later word on this wine goes before
            but = self._complaint(bottle, since)
            return (-1, None, None, [_quoted(but)]) if but else (level, _quoted(found), None, [])
        if found["feeling"] == _DISLIKED:
            return 0, None, _quoted(found), []
        return -1, None, None, [_quoted(found)]

    def _holds(self, named: Named, aspect: Mapping[str, Any], wine: Wine) -> bool:
        """Praise given through wines of some colours holds no wine of another."""
        colours = self._praised_in.get(named.name) if aspect["feeling"] == _LIKED else None
        return named.holds(wine) and (not colours or wine.colour in colours)

    def _of_complaints(self, bottle: Mapping[str, Any]) -> tuple[int, str | None, str | None, list[str]]:
        """Of a wine they said nothing else of: perhaps a complaint of this very one, or of its maker."""
        but = self._complaint(bottle, ("", ""))
        return (-1, None, None, [_quoted(but)]) if but else (0, None, None, [])

    def _complaint(self, bottle: Mapping[str, Any], since: tuple[str, str]) -> Mapping[str, Any] | None:
        """The latest one of this wine or its maker that is no older than `since`."""
        return next(
            (
                a
                for a in self._complaints
                if (
                    bottle["wine_id"] in (a["wine_ids"] or ())
                    or (a["about_kind"] == "winery" and _is_by(a, bottle))
                )
                and _when(a) >= since
            ),
            None,
        )

    def _asks_for(self, look: str, asked: Sequence[Named]) -> bool:
        """Whether this colour, these bubbles or this sweetness is what they ask for now, by itself or by a name that is
        never anything else."""
        limits = self._limits
        if look in (
            limits.colour,
            *limits.colours,
            limits.sweetness,
            "sparkling" if limits.sparkling else None,
        ):
            return True
        return any(
            named.styles
            and (
                all(style["colour"] == look for style in named.styles)
                or (look == "sparkling" and all(style["is_sparkling"] for style in named.styles))
            )
            for named in asked
        )

    def _likely_too_much(self, bottle: Mapping[str, Any], wine: Wine) -> list[str]:
        least = config()["pairing"]["reason_from"]
        again = [
            config()["explain"]["words"][t.axis]["high" if t.end == "low" else "low"]
            for t in self._too_much
            if how_met(t, wine.axes) <= -least
        ]  # in a sweet wine it is something else
        if not again or bottle["sweetness"] == "sweet":
            return []
        colour = colour_name(bottle["colour"]) if bottle["colour"] else "wine"
        return [f"A {colour} of its kind likely has {' and '.join(again)}, which you said you liked less."]

    def grips(self, axes: Mapping[str, Any], dishes: Sequence[Dish]) -> str | None:
        """A very tannic wine with fatty red meat, for somebody whom tannin has bothered. Fat softens it and doesn't take
        it away. The real rule is step 3 of issue #164 (steps.py)."""
        limits = config()["pairing"]
        tannin = axes.get("tannin")
        # A complaint of this very wine counts no more once they have liked it since.
        said = next((a for a in self._tannin if not self._is_outdone(a, wine_id=axes.get("wine_id"))), None)
        if not said or tannin is None or tannin < limits["tannic_from"]:
            return None
        if not any(
            d.categories["protein"] in ("red_meat", "game")
            and (d.attributes["fat"] or MIDDLE) >= limits["fatty_from"]
            for d in dishes
        ):
            return None
        return f"Very tannic, even with the fat. {_quoted(said)}"

    def _is_outdone(self, aspect: Mapping[str, Any], wine_id: str | None) -> bool:
        if wine_id not in (aspect["wine_ids"] or ()):
            return False
        last = next((a for a in self._of_wines if wine_id in (a["wine_ids"] or ())), None)
        return last is not None and last["feeling"] == _LIKED and _when(last) > _when(aspect)


def _as_stored_alike(aspect: dict[str, Any]) -> dict[str, Any]:
    """ "full_bodied" and "full-bodied" are "full bodied"; an axis or a style goes by the ontology's id."""
    kind, term = aspect["aspect_kind"], aspect["term"]
    if kind not in ("axis", "word", "style") or not term:
        return aspect
    plain = " ".join(term.lower().replace("_", " ").replace("-", " ").split())
    return aspect | {"term": vocabulary.term_id(kind, term) or plain}


def _last_words(said: Iterable[Mapping[str, Any]], of: str) -> list[Mapping[str, Any]]:
    last: dict[str, Mapping[str, Any]] = {}
    for aspect in said:
        last.setdefault(aspect[of], aspect)
    return list(last.values())


def _quoted(aspect: Mapping[str, Any]) -> str:
    # Whose it was said of, where it was one wine or maker; a grape or a place may have been named in passing.
    is_of_one = aspect["aspect_kind"] == "whole" or aspect["subject"] or len(aspect["wine_ids"] or ()) == 1
    is_of_one = is_of_one and aspect["aspect_kind"] not in ("grape", "place")
    of = f" of {clean(aspect['name'], 80)}" if is_of_one and aspect["name"] else ""
    day = f" on {date.fromisoformat(str(aspect['said_on'])):%-d %B %Y}" if aspect["said_on"] else ""
    return f"You said{of}{day}: “{clean(aspect['quote'], 160)}”."


def _is_by(aspect: Mapping[str, Any], bottle: Mapping[str, Any]) -> bool:
    return bool(bottle["producer"]) and names_maker(words_of(aspect["name"]), bottle["producer"])


def _of_disliked_names(
    held: Sequence[tuple[Named, Mapping[str, Any]]], asked: Sequence[Named]
) -> tuple[int, str | None, str | None, list[str]]:
    """Of a wine whose grape or place they spoke against: it is kept back by any such remark that they don't ask against now."""
    disliked = [(named, a) for named, a in held if a["feeling"] == _DISLIKED]
    for named, a in disliked:
        if not any(_is_asked_by(named, other) for other in asked):
            return 0, None, _quoted(a), []
    return -1, None, None, [_quoted(a) for _, a in disliked]


def _is_asked_by(disliked: Named, asked: Named) -> bool:
    """The same grape or place, a place within it, or a place of that one grape."""
    if not asked.place:
        return asked.grape == disliked.grape
    if disliked.place:
        return disliked.place in ontology.path(asked.place)
    return ontology.entry("place", asked.place).get("grapes") == [disliked.grape]


def _looks_of(bottle: Mapping[str, Any]) -> set[str | None]:
    return {bottle["colour"], "sparkling" if bottle["is_sparkling"] else None, bottle["sweetness"]}


def _when(aspect: Mapping[str, Any]) -> tuple[str, str]:
    return str(aspect["said_on"] or ""), str(aspect["noted_at"] or "")


def _of_whom(aspect: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    """The wines a remark speaks of, and their makers. A remark of a maker has no wines; one of wine in general, neither."""
    makers = set(aspect["wineries"] or ())
    if aspect["about_kind"] == "winery":
        return set(), makers or {str(aspect["subject"])}
    return set(aspect["wine_ids"] or ()) or ({str(aspect["subject"])} if aspect["subject"] else set()), makers


def _is_general(aspect: Mapping[str, Any]) -> bool:
    return not any(_of_whom(aspect))


def _same(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether two remarks may speak of the same: wines that overlap, a maker and a wine of theirs, or both of wine in
    general."""
    (wines, makers), (others, their) = _of_whom(one), _of_whom(other)
    if _is_general(one) or _is_general(other):
        return _is_general(one) and _is_general(other)
    return bool(wines & others) if wines and others else bool(makers & their)


def _speaks_widely(remarks: Sequence[Mapping[str, Any]]) -> bool:
    """Said of wine in general, or of two that are not the same."""
    return any(map(_is_general, remarks)) or any(not _same(a, b) for a, b in combinations(remarks, 2))


def _side_on_tannin(aspect: Mapping[str, Any]) -> bool | None:
    """True: too much tannin, or a liking for little of it. False: the opposite. None: takes no side."""
    if aspect["aspect_kind"] not in ("axis", "word"):
        return None
    more = vocabulary.effects(aspect["aspect_kind"], aspect["term"]).get("tannin", 0)
    if aspect["amount"] == "a_little":
        more = -more
    if not more or aspect["feeling"] not in (_LIKED, _DISLIKED, "mixed"):
        return None
    if aspect["feeling"] == "mixed":
        return True if more > 0 else None
    if (more > 0) == (aspect["feeling"] == _DISLIKED):
        return True
    return False if _is_of_tannin(aspect) else None


def _is_of_tannin(aspect: Mapping[str, Any]) -> bool:
    """Plainly about tannin, so that it may answer a complaint of it. "Soft" is as much about acidity."""
    if aspect["aspect_kind"] == "axis":
        return aspect["term"] == "tannin"
    listed = settings.ontology("wine_wishes")["tastes"]["tannin"].values()
    return set(vocabulary.effects("word", aspect["term"])) == {"tannin"} or any(
        aspect["term"] in w for w in listed
    )


def _bothering_tannin(said: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """What they said against tannin and have not since said the opposite of, about the same thing. The latest first."""
    found: list[Mapping[str, Any]] = []
    answers: list[Mapping[str, Any]] = []
    for a in said:
        if (side := _side_on_tannin(a)) is False:
            answers.append(a)
        elif side and not any(_same(a, later) for later in answers):
            found.append(a)
    return found


def _general(said: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Without what was said of one wine or maker only, for or against: that is no taste of theirs. It counts for every
    wine when it was said of wine in general, or when the same was said of another too."""
    of: dict[object, list[Mapping[str, Any]]] = {}
    for a in said:
        if a["feeling"] in (_LIKED, _DISLIKED):
            of.setdefault(_pull(a), []).append(a)
    widely = {pull for pull, remarks in of.items() if _speaks_widely(remarks)}
    return [a for a in said if _is_general(a) or (a["feeling"] in (_LIKED, _DISLIKED) and _pull(a) in widely)]


def _pull(aspect: Mapping[str, Any]) -> object:
    """What it pulls towards: a style for or against, or one end of a quality."""
    is_for = aspect["feeling"] == _LIKED
    if aspect["aspect_kind"] in ("axis", "word") and (
        word := _known_word(aspect["aspect_kind"], aspect["term"])
    ):
        axis, is_high = _end_of(word)
        return axis, is_high == (is_for == (aspect["amount"] != "a_little"))
    return aspect["term"], is_for


def _wishes(said: Iterable[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """The tastes they want and those they don't, in words that wishes.read knows. "I like little oak" asks for none. Of
    two remarks of one thing that pull one quality opposite ways, the later counts."""
    wanted: dict[str, bool] = {}
    taken: list[tuple[Mapping[str, Any], str, bool]] = []  # the quality, and is its high end wanted
    for a in said:
        if a["aspect_kind"] not in ("axis", "word") or a["feeling"] not in (_LIKED, _DISLIKED):
            continue
        if word := _known_word(a["aspect_kind"], a["term"]):
            is_wanted = (a["feeling"] == _LIKED) == (a["amount"] != "a_little")
            axis, is_high = _end_of(word)
            to_high = is_high == is_wanted
            if not any(x == axis and end != to_high and _same(a, later) for later, x, end in taken):
                taken.append((a, axis, to_high))
                wanted.setdefault(word, is_wanted)
    return [w for w, is_wanted in wanted.items() if is_wanted], [
        w for w, is_wanted in wanted.items() if not is_wanted
    ]


def _end_of(word: str) -> tuple[str, bool]:
    """The quality a wish's word is about, and whether it asks for much of it."""
    return next(
        (axis, end == "high")
        for axis, ends in settings.ontology("wine_wishes")["tastes"].items()
        for end, words in ends.items()
        if word in words
    )


def _known_word(kind: str, term: str) -> str | None:
    """Their word, or else the plainest one a wish has for what theirs says most about."""
    tastes = settings.ontology("wine_wishes")["tastes"]
    if any(term in words for ends in tastes.values() for words in ends.values()):
        return term
    axis, effect = max(vocabulary.effects(kind, term).items(), key=lambda e: abs(e[1]), default=("", 0.0))
    words = tastes.get(axis, {}).get("high" if effect > 0 else "low")
    return words[0] if words and effect else None


def _likings(
    places: Places,
    of_wines: Sequence[Mapping[str, Any]],
    of_makers: Sequence[Mapping[str, Any]],
    of_names: Sequence[tuple[Any, Mapping[str, Any]]],
    praised_in: Mapping[str, set[str | None]],
    wanted: Sequence[str],
    unwanted: Sequence[str],
) -> list[tuple[set[str | None], Liking]]:
    """What a bottle is compared with: each wine, maker, place and grape they liked, by itself, with the tastes they want, and
    the colours it was praised in: none, when it counts for all."""
    wines = _last_words([*of_wines, *of_makers], "name")
    liked = [
        (a["name"], a["its_colour"], {a["its_colour"]} - {None}) for a in wines if a["feeling"] == _LIKED
    ]
    liked += [(n.name, None, praised_in.get(n.name, set())) for n, a in of_names if a["feeling"] == _LIKED]
    less = ", ".join(unwanted)
    found = [
        (colours, read_liking(places, ", ".join([name, *wanted]), less, colour)[0])
        for name, colour, colours in liked[: config()["liking"]["most_said_before"]] or [("", None, set())]
    ]
    return [(colours, replace(liking, known="you have liked")) for colours, liking in found]
