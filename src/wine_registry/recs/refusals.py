"""Whether a person wants what they name or refuses it, by the words before it and behind it: "I wouldn't want a red", "red is
out", "neither sweet nor oaky". The words are in ontology/wine_wishes.yaml.

A wish taken for its opposite is the worst that can happen here. So a refusal that is there, but can't be tied to the wish or
kept off it for sure, makes the wish UNCLEAR, and whoever reads it asks.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from typing import Any

from .. import settings

BREAK = ","  # stands for any punctuation that ends a clause
WANTED, REFUSED, OPEN, UNCLEAR = "wanted", "refused", "open", "unclear"
IN_PASSING = "in passing"  # named only to say which are refused: the red of "no big reds"
_KINDS = ("colour", "sparkling", "country", "name")  # of wine; the other traits say how it tastes
_HAVING = frozenset({"have", "own", "know", "got", "need"})
_NOTHING = frozenset({"nothing", "none", "no"})
_A = ("a", "an", "any", "another", "the", "no")

type _Phrase = tuple[str, ...]


@dataclass(frozen=True)
class Item:
    """Something that is named: its place among the words, and the trait it speaks of."""

    start: int
    end: int
    trait: str

    @property
    def is_a_kind(self) -> bool:
        return self.trait in _KINDS


@dataclass(frozen=True)
class Stance:
    meaning: str
    start: int  # the words it was read from
    end: int
    is_dislike: bool = False  # and not a thing that was missing, as in "it wasn't crisp"
    is_degree: bool = False  # refused only when there is too much of it
    is_a_way_out: bool = False  # it stands behind an "except" that takes back a part of a refusal
    only_with: tuple[
        int, ...
    ] = ()  # refused together with these other items alone: the reds of "no Italian reds"


def stances(
    words: Sequence[str], items: Sequence[Item], food: Collection[int] = (), *, is_complaint: bool = False
) -> list[Stance]:
    """One for each item; the items in the order of the words. `food` are the places of words that name a food. A complaint is
    about a wine they had: "too oaky" and "I hate the oak" say there how it was, and "not crisp" what it lacked."""
    sentence = _Sentence(words, items, food, is_complaint)
    for i in range(len(items)):
        sentence.judge(i)
    return [
        replace(s, meaning=WANTED) if is_complaint and s.meaning == REFUSED and s.is_dislike else s
        for s in sentence.found
    ]


def meaning_of_name(words: Sequence[str], at: int, items: Sequence[Item]) -> str:
    """The same for a word that is none of the items and may be the name of a maker: "anything but Gaja"."""
    word = Item(at, at + 1, "name")
    listed = sorted((*items, word), key=lambda i: i.start)
    return stances(words, listed)[listed.index(word)].meaning


# --- the words ------------------------------------------------------------------------------------------------------


@cache
def _phrases(kind: str) -> frozenset[_Phrase]:
    file = settings.ontology("wine_wishes")
    listed = (*file["refusals"][kind], *(file["passed_over"] if kind == "passed_over" else ()))
    return frozenset(tuple(p.split()) for p in listed)


_NEGATING = ("contractions", "before", "dislikes", "of_a_kind")
# What a phrase does that ends where the search stands. Of two that are as long, the first goes.
_BEFORE = (
    *("wants", "leaves_open", "excess", "lifts", *_NEGATING),
    *("than", "ends", "whether", "joining", "passed_over", "nouns"),
)


_BEHIND = ("behind", "makes_me", "leaves_open", "contractions", "before", "dislikes")


def _ending(words: Sequence[str], at: int, kinds: Sequence[str]) -> tuple[str, int]:
    """The longest phrase of these kinds that ends with the word at that place, as its kind and its length; "" and 1 for a
    word that is in none."""
    best = ("", 0)
    for kind in kinds:
        for size in range(_longest(kind), best[1], -1):
            if size <= at + 1 and tuple(words[at + 1 - size : at + 1]) in _phrases(kind):
                best = (kind, size)
                break
    return best if best[1] else ("", 1)


def _starting(words: Sequence[str], at: int, kinds: Sequence[str]) -> tuple[str, int]:
    """The same for one that starts there; "" and 0 for none."""
    best = ("", 0)
    for kind in kinds:
        for size in range(_longest(kind), best[1], -1):
            if tuple(words[at : at + size]) in _phrases(kind) and at + size <= len(words):
                best = (kind, size)
                break
    return best


@cache
def _longest(kind: str) -> int:
    return max(map(len, _phrases(kind)))


def is_negated_at(words: Sequence[str], at: int) -> bool:
    """Whether a phrase that refuses something ends there."""
    return _ending(words, at, _NEGATING)[0] != ""


def goes_on_about_it(words: Sequence[str], at: int) -> bool:
    """Whether what begins there goes on about the wine before it: "red isn't", "red is out", "white rather than"."""
    return _starting(words, at, ("contractions", "behind", "before", "lifts", "than"))[1] > 0


def says_how_much(words: Sequence[str], at: int) -> bool:
    """Whether a phrase begins there that is said of what follows: "light on tannin", "a big fan of reds"."""
    return _starting(words, at, ("before", "passed_over"))[1] > 1


def _is_any(word: str, kind: str) -> bool:
    return (word,) in _phrases(kind)


# --- a sentence -----------------------------------------------------------------------------------------------------


@dataclass
class _Seen:
    """What the search to the left has passed on its way."""

    strange: list[int] = field(default_factory=list)  # places of words that are in no list
    parted_by: str | None = None  # a word that joins or parts, before the first strange one
    parted_at: int = -1
    joined_by: str | None = None
    is_too_much: bool = False


class _Sentence:
    def __init__(
        self, words: Sequence[str], items: Sequence[Item], food: Collection[int], is_complaint: bool
    ) -> None:
        self.words, self.items, self.food, self.is_complaint = words, items, food, is_complaint
        self.found: list[Stance] = []

    def judge(self, i: int) -> None:
        before = self._before(i)
        behind = self._behind(i, is_wanted=before.meaning == WANTED)
        if behind is None or before.meaning == IN_PASSING:
            self.found.append(before)
            return
        both = {before.meaning, behind.meaning}
        if before.meaning == WANTED or both == {OPEN}:
            self.found.append(behind)
        else:  # "I don't think a red would be wrong"
            self.found.append(Stance(UNCLEAR, before.start, behind.end))
        self._said_of_all_of_it(i)

    def _said_of_all_of_it(self, i: int) -> None:
        """ "An oaky white isn't for me" is about the oak."""
        while i and self.items[i - 1].end == self.items[i].start and self.found[i - 1].meaning == WANTED:
            i -= 1
            behind = self.found[i + 1]
            if behind.meaning == REFUSED and self._are_two_kinds(i + 1):  # "Italian reds aren't for me"
                self.found[i + 1] = replace(self._only_together(i + 1), end=behind.end)
                return
            self.found[i] = replace(behind, start=self.items[i].start)
            if not self.items[i].is_a_kind and self.items[i + 1].is_a_kind:
                self.found[i + 1] = replace(behind, meaning=IN_PASSING)

    # --- what stands before it --------------------------------------------------------------------------------------

    def _before(self, i: int) -> Stance:
        item, seen = self.items[i], _Seen()
        at = item.start - 1
        while at >= 0 and self.words[at] != BREAK:
            if i and self.items[i - 1].end == at + 1:
                return self._beside(i, seen)
            kind, size = _ending(self.words, at, _BEFORE)
            if stance := self._decided(i, kind, at + 1 - size, at + 1, seen):
                return stance
            at -= size
        if i and at >= 0 and not seen.is_too_much:
            return self._behind_a_break(i, at, seen)
        return self._without_a_not(i, at + 1, seen)

    def _without_a_not(self, i: int, start: int, seen: _Seen) -> Stance:
        """ "Too oaky" is a complaint without one."""
        if seen.is_too_much and not self.is_complaint:
            return self._stance(REFUSED, i, start, is_degree=True)
        return self._stance(WANTED, i)

    def _stance(self, meaning: str, i: int, start: int | None = None, **more: Any) -> Stance:
        item = self.items[i]
        return Stance(meaning, item.start if start is None else start, item.end, **more)

    def _decided(self, i: int, kind: str, start: int, end: int, seen: _Seen) -> Stance | None:
        """What a phrase before the item makes of it; None when the search goes on."""
        if kind == "of_a_kind" and not self.items[i].is_a_kind:  # "enough acidity" is no refusal
            return None
        if kind in _NEGATING:
            return self._negated(i, kind, start, end, seen)
        if kind in ("wants", "leaves_open"):
            return self._stance(WANTED if kind == "wants" else OPEN, i, start)
        if kind == "ends":
            return self._without_a_not(i, end, seen)
        if kind == "lifts":
            return self._lifted(i, start) or self._without_a_not(i, end, seen)
        if kind == "whether":
            return None if self._negation_before(start) is None else self._stance(OPEN, i, start)
        if kind == "than":
            return self._compared(i, start)
        self._pass(kind, start, seen)
        return self._beside_a_dish(i, start, seen) if start in self.food else None

    def _compared(self, i: int, at: int) -> Stance:
        """ "I'd rather have white than red", but "lighter than a Barolo"."""
        is_refused = {"rather", "prefer", "sooner"} & {*self._clause_before(at)}
        return self._stance(REFUSED, i, at) if is_refused else self._stance(WANTED, i)

    def _beside_a_dish(self, i: int, at: int, seen: _Seen) -> Stance:
        """A dish parts the wine from what was said before, but for "I wouldn't serve salmon with a red"."""
        clause = [*self._clause_before(at)]
        since = max((n + 1 for n, w in enumerate(clause) if w in ("but", "so")), default=0)
        nots = [
            n for n in range(since, len(clause)) if _is_any(clause[n], "contractions") or clause[n] == "not"
        ]
        is_had_with = (
            seen.parted_by == "with" and nots and any(_is_any(w, "has_it_with") for w in clause[nots[-1] :])
        )
        return self._stance(UNCLEAR, i, at - len(clause)) if is_had_with else self._stance(WANTED, i)

    def _pass(self, kind: str, start: int, seen: _Seen) -> None:
        word = self.words[start]
        if kind == "excess":
            seen.is_too_much = True
        elif kind == "joining":
            seen.joined_by = seen.joined_by or word
        elif kind == "":
            seen.strange.append(start)
        is_a_joint = kind == "joining" or word in ("with", "for", "to", "in", "on") or word == "so"
        if is_a_joint and not seen.strange and not seen.parted_by:
            seen.parted_by, seen.parted_at = word, start

    def _negated(self, i: int, kind: str, start: int, end: int, seen: _Seen) -> Stance:
        item = self.items[i]
        between = self.words[end : item.start]
        if self._opens_a_question(start, end, kind):  # "couldn't we have a red"
            return self._stance(WANTED, i)
        if seen.strange and not self._is_a_maker(item, seen.strange):
            return self._stance(WANTED if self._is_apart(item, kind, seen) else UNCLEAR, i, start)
        if {"if", "when"} & {*self.words[max(start - 2, 0) : start]}:  # "if you don't have a white"
            is_there = not any(_is_any(w, "there_may_be_none") for w in between)
            return self._stance(UNCLEAR if is_there else OPEN, i, start)
        if self._negation_before(start) is not None:  # "I don't hate"
            return self._stance(UNCLEAR, i, start)
        is_dislike = kind in ("dislikes", "of_a_kind") or any(_is_any(w, "liking") for w in between)
        degrees = settings.ontology("wine_wishes")["degrees"]
        return self._stance(
            REFUSED, i, start, is_dislike=is_dislike, is_degree=any(w in degrees for w in between)
        )

    def _is_apart(self, item: Item, kind: str, seen: _Seen) -> bool:
        """ "Without garlic and a crisp white", but not "I can't eat this with a red" and "don't sit there and drink reds"."""
        if not seen.parted_by or (kind == "contractions" and seen.parted_by not in ("and", "so")):
            return False
        return not any(_is_any(w, "has_it_with") for w in self.words[seen.parted_at : item.start])

    def _is_a_maker(self, item: Item, strange: Sequence[int]) -> bool:
        """Unknown words right before the name of a place or a grape."""
        return item.trait == "name" and [*strange] == [item.start - 1 - n for n in range(len(strange))]

    def _opens_a_question(self, start: int, end: int, kind: str) -> bool:
        is_first = start == 0 or self.words[start - 1] in (BREAK, "why", "but", "so", "and")
        return kind == "contractions" and is_first and _is_any(self.words[end], "subjects")

    def _negation_before(self, at: int) -> int | None:
        """Where another negation starts, with nothing but words that are passed over in between."""
        at -= 1
        while at >= 0 and self.words[at] != BREAK and not any(x.start <= at < x.end for x in self.items):
            kind, size = _ending(self.words, at, _BEFORE)
            if kind in _NEGATING:
                opens = self._opens_a_question(at + 1 - size, at + 1, kind)
                return None if opens else at + 1 - size
            if kind not in ("passed_over", "excess", "whether"):
                return None
            at -= size
        return None

    def _clause_before(self, at: int) -> Sequence[str]:
        start = at
        while start and self.words[start - 1] != BREAK:
            start -= 1
        return self.words[start:at]

    def _lifted(self, i: int, start: int) -> Stance | None:
        """Behind an "except" or a "but": what is left out of "anything", or let in after a refusal."""
        word, clause = self.words[start], self._clause_before(start)
        other = i - 1 if i and self.items[i - 1].start >= start - len(clause) else None
        if word == "but" and self.words[start + 1] != "for":
            since = start - len(clause) if other is None else self.items[other].end
            clause, other = self.words[max(since, start - 3) : start], None
            if not any(_is_any(w, "everything") or w in _NOTHING for w in clause):
                return None  # it only goes on: "no red but a crisp white"
        elif i and self._reaches(i - 1, start):
            other = i - 1
        return self._let_in(i, start, clause, None if other is None else self.found[other])

    def _let_in(self, i: int, start: int, clause: Sequence[str], before: Stance | None) -> Stance:
        may_be = UNCLEAR if self.words[start] == "unless" else REFUSED
        if before:
            is_refused = before.meaning in (REFUSED, IN_PASSING)
            return self._stance(UNCLEAR if is_refused else may_be, i, before.start, is_a_way_out=is_refused)
        if _NOTHING & {*clause}:  # "nothing but a red"
            return self._stance(WANTED, i, start - len(clause))
        return self._stance(may_be, i, start)

    def _reaches(self, k: int, at: int) -> bool:
        """Whether nothing but a break and small words stand between an item and this place."""
        gap = self.words[max(self.items[k].end, self.found[k].end) : at]
        return all(w == BREAK or _is_any(w, "nouns") or _is_any(w, "passed_over") for w in gap)

    # --- beside another one -----------------------------------------------------------------------------------------

    def _beside(self, i: int, seen: _Seen) -> Stance:
        """In one clause with the item before it: "sweet or oaky", "oaky reds", "reds with tannin"."""
        item, other, said = self.items[i], self.items[i - 1], self.found[i - 1]
        gap = [w for w in self.words[other.end : item.start] if not _is_any(w, "nouns")]
        same = replace(said, start=item.start, end=item.end, is_a_way_out=False)
        if said.meaning == WANTED or said.end > other.end:
            return self._stance(WANTED, i)
        if gap[:1] in (["like"], ["such"]) and item.trait == "name":
            return self._as_an_example(i, same)
        if seen.strange:  # "no red with noticeable tannin", but "no red tonight, rather a white"
            is_new = any(w in _A for w in gap[1:]) or not other.is_a_kind and item.is_a_kind
            return self._stance(WANTED if is_new else UNCLEAR, i, None if is_new else said.start)
        if not gap:
            return self._one_phrase(i, same)
        if seen.joined_by:
            return self._joined(i, same, gap, seen)
        return self._in_other_words(i, same, gap)

    def _as_an_example(self, i: int, same: Stance) -> Stance:
        """The Barolo of "not a red like Barolo", which leaves other reds."""
        if self.items[i - 1].is_a_kind:
            self.found[i - 1] = replace(self.found[i - 1], meaning=IN_PASSING)
        return replace(same, meaning=OPEN if same.meaning == OPEN else REFUSED)

    def _joined(self, i: int, same: Stance, gap: Sequence[str], seen: _Seen) -> Stance:
        item, other = self.items[i], self.items[i - 1]
        if seen.joined_by in ("or", "nor"):
            return same
        if gap != ["and"]:  # "and a crisp white"
            return self._without_a_not(i, other.end, seen)
        return same if item.trait == other.trait else self._stance(UNCLEAR, i, self.found[i - 1].start)

    def _in_other_words(self, i: int, same: Stance, gap: Sequence[str]) -> Stance:
        """With an "of", an "as" or a "with" between the two."""
        said = self.found[i - 1]
        if said.is_degree and gap[0] == "of" and self.items[i].is_a_kind:  # "not too big of a red"
            return self._stance(WANTED, i)
        if "as" in gap:  # "not as heavy as a Barolo"
            return self._stance(IN_PASSING, i)
        if said.meaning == REFUSED and {"that", "which", "with", "from", "of", "in"} & {*gap}:
            return self._told_apart(i, same)
        return self._stance(WANTED, i)

    def _one_phrase(self, i: int, same: Stance) -> Stance:
        """ "No big reds" refuses a kind of red, and "a not too sweet white" is a white."""
        item, other, said = self.items[i], self.items[i - 1], self.found[i - 1]
        if (said.is_degree and item.is_a_kind) or _is_any(self.words[other.start - 1], "prefixes"):
            return self._stance(WANTED, i)
        if said.is_a_way_out and item.is_a_kind and other.is_a_kind:  # "no reds except Willamette Pinot Noir"
            self.found[i - 1] = replace(said, meaning=IN_PASSING)
            return replace(said, end=item.end, only_with=(*said.only_with, i - 1))
        if said.meaning != REFUSED or "like" in self.words[said.start : other.start]:
            return replace(same, meaning=OPEN if said.meaning == OPEN else IN_PASSING)
        if self._are_two_kinds(i):  # "no red Burgundy"
            return self._only_together(i)
        return replace(same, meaning=IN_PASSING) if item.is_a_kind and not other.is_a_kind else same

    def _told_apart(self, i: int, same: Stance) -> Stance:
        """ "No reds with tannin" refuses the tannin. "No whites from Burgundy" refuses neither all whites nor all Burgundy."""
        item, other = self.items[i], self.items[i - 1]
        if item.is_a_kind and other.is_a_kind:
            return self._only_together(i)
        if item.is_a_kind or not other.is_a_kind:
            return self._stance(UNCLEAR, i, self.found[i - 1].start)
        self.found[i - 1] = replace(self.found[i - 1], meaning=IN_PASSING)
        return same

    def _are_two_kinds(self, i: int) -> bool:
        """Whether this and the one before it say a different thing of one wine."""
        item, other = self.items[i], self.items[i - 1]
        return item.is_a_kind and other.is_a_kind and (item.trait != other.trait or item.trait == "name")

    def _only_together(self, i: int) -> Stance:
        """Both are clear, but one word can't say it, so whoever has no place for a pair asks."""
        start, first = self.found[i - 1].start, i - 1
        while (
            first and self.items[first - 1].trait == self.items[i - 1].trait
        ):  # "no Italian or Spanish reds"
            if self.words[self.items[first - 1].end : self.items[first].start] not in (
                ["or"],
                ["and"],
                ["nor"],
            ):
                break
            first -= 1
        for k in range(first, i):
            self.found[k] = replace(self.found[k], meaning=IN_PASSING)
        return self._stance(UNCLEAR, i, start, only_with=tuple(range(first, i)))

    def _behind_a_break(self, i: int, at: int, seen: _Seen) -> Stance:
        """After a comma a new wish begins, unless it is a list: "no Chardonnay, Riesling or Merlot"."""
        item, other, said = self.items[i], self.items[i - 1], self.found[i - 1]
        gap = [w for w in self.words[at + 1 : item.start] if w not in ("or", "nor", "and")]
        wanted, same = self._stance(WANTED, i), replace(said, start=item.start, end=item.end)
        if said.meaning not in (REFUSED, UNCLEAR) or not self._reaches(i - 1, at) or seen.strange:
            return wanted
        if self.words[item.end : item.end + 1] in (
            ["too"],
            ["either"],
            ["neither"],
        ):  # "red is out, sweet too"
            return same
        if gap or said.end > other.end:
            return wanted
        last = seen.joined_by or self._list_ends_with(i)
        if last == "nor" or (last and last != "and" and item.trait == other.trait == "name"):
            return same
        is_one_name = item.trait == other.trait == "name"
        is_one_phrase = not (other.is_a_kind or _is_any(self.words[other.start], "things"))
        is_one_phrase &= (
            other.end == at and self._follows_an_article(other.start) and self._leads_to_a_wine(i)
        )
        if last == "or" or is_one_name or is_one_phrase:
            return self._stance(UNCLEAR, i, said.start)
        return wanted

    def _list_ends_with(self, i: int) -> str | None:
        """The word before the last of a list that goes on behind the item: the "or" of "sweet, oaky or heavy"."""
        for item, following in zip(self.items[i:], self.items[i + 1 :], strict=False):
            gap = self.words[item.end : following.start]
            if gap in (["or"], ["nor"], [BREAK, "or"], [BREAK, "nor"]):
                return gap[-1]
            if gap != [BREAK]:
                return None
        return None

    def _leads_to_a_wine(self, i: int) -> bool:
        """The "oaky" of "a sweet, oaky red", but not that of "no sweet, oaky"."""
        end, following = self.items[i].end, self.items[i + 1 : i + 2]
        is_before_one = any(x.start == end for x in following) or _is_any(
            "".join(self.words[end : end + 1]), "nouns"
        )
        return self.items[i].is_a_kind or is_before_one

    def _follows_an_article(self, at: int) -> bool:
        degrees = settings.ontology("wine_wishes")["degrees"]
        while at and self.words[at - 1] in degrees:
            at -= 1
        return at > 0 and self.words[at - 1] in _A

    # --- what stands behind it --------------------------------------------------------------------------------------

    def _behind(self, i: int, *, is_wanted: bool) -> Stance | None:
        """What the rest of the clause says of it: "red is out", "Chardonnay, no thanks", "sweet ones I can't stand"."""
        item = self.items[i]
        if _is_any("".join(self.words[item.end : item.end + 1]), "behind_at_once"):
            return self._stance_to(REFUSED, i, item.end + 1)
        rest = range(item.end, len(self.words))
        end = next((p for p in rest if self.words[p] in (BREAK, "but", "and", "though")), len(self.words))
        at = self._past(item.end, end, "nouns")
        if at == end:
            return self._answered(i, end) if is_wanted else None
        verb = self._past(at, end, "copulas")
        if at < verb == end - 1 and _is_any(self.words[verb], "harmless"):  # "red would be bad"
            return self._stance_to(REFUSED, i, end)
        said = self._said_of_it(i, at, verb, end)
        is_last = all(x.start >= end for x in self.items[i + 1 : i + 2])
        return said or (self._answered(i, end, "behind_it_all") if is_wanted and is_last else None)

    def _said_of_it(self, i: int, at: int, verb: int, end: int) -> Stance | None:
        """`verb` is where it begins, behind the small words from `at` on."""
        kind, size = _starting(self.words, verb, _BEHIND)
        if kind in ("makes_me", "leaves_open"):
            return self._stance_to(UNCLEAR if kind == "makes_me" else OPEN, i, end)
        if kind == "behind" and self._is_small_talk(verb + size, end):
            return self._stance_to(REFUSED, i, verb + size)
        phrase = " ".join(self.words[verb : verb + size])
        is_by_somebody = any(self.words[p] in ("i", "we", "they", "he", "she") for p in range(at, verb))
        is_said_of_it = kind == "contractions" or phrase in ("not", "never", "no longer")
        if is_said_of_it or (kind == "dislikes" and is_by_somebody):
            return self._denied(i, phrase, verb + size, end)
        return None

    def _denied(self, i: int, negation: str, at: int, end: int) -> Stance | None:
        """What a "not" behind it is said with."""
        following = self.items[i + 1].start if i + 1 < len(self.items) else end
        if following < end and self._is_small_talk(at, following):  # "white, not red"
            return None
        if negation in ("havent", "hasnt", "hadnt") or _HAVING & {
            *self.words[at:end]
        }:  # "reds we haven't tried"
            return None
        about_the_dish = (
            p for p in range(at, end) if p in self.food or self.words[p] in ("with", "alongside")
        )
        end = next(about_the_dish, end)
        rest = [w for w in self.words[at:end] if not _is_any(w, "suits") and not self._is_small(w)]
        if any(_is_any(w, "harmless") for w in rest):
            return self._stance_to(OPEN, i, end)
        is_said_of_it = _is_any(self.words[at - 2], "copulas")  # "Malbec is not my friend"
        if rest and negation == "not" and not is_said_of_it:  # "a red not yet open"
            return None
        return self._stance_to(UNCLEAR if rest else REFUSED, i, end)

    def _answered(self, i: int, at: int, kind: str = "behind") -> Stance | None:
        """ "Bubbles? No." and "Reds, we have enough": a clause that says no more than that."""
        words = self.words
        if words[at : at + 1] != [BREAK]:
            return None
        start = at + 1 + (words[at + 1 : at + 2] in (["i"], ["we"]))
        size = _starting(words, start, (kind, "behind_it_all"))[1]
        after = range(start + size, len(words))
        end = next(
            (p for p in after if words[p] in (BREAK, "but") or _starting(words, p, ("ends",))[1]), len(words)
        )
        is_a_number = "more" in words[start + size : end]  # "six reds, no more"
        is_it = size and not is_a_number and self._is_small_talk(start + size, end)
        return self._stance_to(REFUSED, i, end) if is_it else None

    def _stance_to(self, meaning: str, i: int, end: int) -> Stance:
        return Stance(meaning, self.items[i].start, end, is_dislike=True)

    def _past(self, at: int, end: int, kind: str) -> int:
        while at < end:
            _, size = _starting(self.words, at, (kind,))
            if not size or at + size > end:
                return at
            at += size
        return at

    def _is_small(self, word: str) -> bool:
        return any(_is_any(word, kind) for kind in ("passed_over", "copulas", "nouns"))

    def _is_small_talk(self, start: int, end: int) -> bool:
        return all(self._is_small(w) for w in self.words[start:end])
