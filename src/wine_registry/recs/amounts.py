"""How many bottles of what: "3 Chablis", "at least 4 reds", "no more than one bottle of any wine", "a little less Barbera"."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import cache, partial
from typing import Any

from .. import settings
from . import quoted


@dataclass(frozen=True)
class Total:
    """So many bottles of something. `change`: so many more or fewer than the case had."""

    said: str
    what: str
    least: int = 0
    most: int | None = None  # None: there is no end to it
    change: int = 0

    @property
    def is_of_any_one(self) -> bool:
        """ "At most two of each" counts the bottles of each wine by itself."""
        return self.what.lower() in _words()["of_any_one"]


def counted(line: str) -> tuple[int, str]:
    """A line of a case, as its bottles and its kind: "3 Chablis, white, Chardonnay"."""
    if not (match := re.fullmatch(r"\s*(\d{1,3})\s*(?:[x×]\s)?\s*(\S.*)", line, re.DOTALL)):
        raise ValueError(f"{quoted(line, 80)} has no number before it, as in '3 Chablis'")
    return int(match[1]), match[2].strip()


def total(line: str, size: int) -> Total:
    """A number as somebody hands it in. Raises ValueError when it holds none."""
    said = " ".join(line.split())
    if share := _patterns()["share"].fullmatch(said):
        return _share(share, size)
    for kind in ("change", "changed_behind"):
        if change := _patterns()[kind].fullmatch(said):
            return replace(_change(change), said=said, what=change["what"])
    match = _patterns()["number"].fullmatch(said)
    if not match or not match["what"]:
        raise ValueError(f"{quoted(line, 80)} has no number before it, as in '3 Chablis'")
    first = _number(match["n"])
    last = _number(match["to"]) if match["to"] else first
    limit = _which(match["limit"]) or _which(match["behind"] or match["at_the_end"], "_behind")
    if limit == "at_least":
        return Total(said, match["what"], first, None)
    return Total(said, match["what"], 0 if limit == "at_most" else first, last)


def of_any_one(some: Iterable[Total]) -> int | None:
    """What they want of one wine at most: "no more than two of each"."""
    return min((t.most for t in some if t.is_of_any_one and t.most), default=None)


def said_in(
    text: str,
    size: int,
    is_a_kind: Callable[[str], bool],
    is_a_taste: Callable[[str], bool],
    *,
    has_a_case: bool,
) -> tuple[list[Total], str]:
    """The numbers in what somebody says of the wine, and the text without them. "3 Chablis" is one only where it stands by
    itself, since they may have drunk them. "Some more Chablis" is a wish as long as there is no case, and so are the "crisp
    whites" of "mostly crisp whites"."""
    found: list[Total] = []

    def take(match: re.Match[str], build: Callable[[re.Match[str]], Total], is_whole: bool) -> str:
        """The longest name of a kind that begins there; else nothing is taken."""
        words, amount = match["what"].split(), build(match)
        start = next((i for i, w in enumerate(words) if not is_a_taste(w)), 0)
        ends = range(len(words), start, -1) if has_a_case or amount.change <= 0 else ()
        for end in ends[:1] if is_whole else ends:
            one = replace(amount, what=" ".join(words[start:end]))
            if one.is_of_any_one or is_a_kind(one.what):
                before = match[0].split()[: -len(words)]
                found.append(replace(one, said=" ".join([*before, *words[:end]])))
                return f" , {' '.join(words[:end] if start else ())} , {' '.join(words[end:])}"
        return match[0]

    kinds: dict[str, Callable[[re.Match[str]], Total]] = {
        "limited": _limited,
        "part": partial(_share, size=size),
        "change": _change,
        "better": _alone,
        "alone": _alone,
    }
    for kind, build in kinds.items():
        before = None
        while text != before:  # what stood behind the name of one may hold the next
            before = text
            text = _patterns()[kind].sub(partial(take, build=build, is_whole=kind == "alone"), text)
    return found, text


def _alone(match: re.Match[str]) -> Total:
    number = _number(match["n"])
    return Total("", "", number, number)


def _limited(match: re.Match[str]) -> Total:
    number = _number(match["n"])
    return Total("", "", number, None) if _which(match["limit"]) == "at_least" else Total("", "", 0, number)


def _share(match: re.Match[str], size: int) -> Total:
    least, most = (size // 2 + 1, None) if match["most_of_it"] else (size // 2, size - size // 2)
    return Total(match[0], match["what"], least, most)


def _change(match: re.Match[str]) -> Total:
    """With a number, "2 fewer", exactly so many."""
    given = match.groupdict()
    number = _number(given["n"]) if given["n"] else 0
    is_less = given.get("less") or (given["way"] or "").lower() in _words()["fewer"]
    return Total("", "", number, number or None, (number or 1) * (-1 if is_less else 1))


def _number(said: str) -> int:
    return int(said) if said.isdigit() else int(_words()["words"][" ".join(said.lower().split())])


def _which(said: str | None, behind: str = "") -> str | None:
    """at_least, at_most or neither."""
    plain = " ".join((said or "").lower().split())
    return next((k for k in ("at_least", "at_most") if plain in _words()[f"{k}{behind}"]), None)


def _words() -> dict[str, Any]:
    words: dict[str, Any] = settings.ontology("wine_wishes")["amounts"]
    return words


@cache
def _patterns() -> dict[str, re.Pattern[str]]:
    words = _words()

    def any_of(*kinds: str) -> str:
        listed = sorted((w for k in kinds for w in words[k]), key=len, reverse=True)
        return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in listed)

    better = "|".join(sorted(settings.ontology("wine_wishes")["a_better_one"], key=len, reverse=True))
    n = rf"\d{{1,3}}(?!\d)|(?:{any_of('words')})\b"
    limit, behind = any_of("at_least", "at_most"), any_of("at_least_behind", "at_most_behind")
    of_it = r"(?:(?:bottles?|wines?)\s+(?:(?:of|from)\s+)?|(?:of|from)\s+)?"
    way = any_of("fewer", "more")
    rest, less, most_of_it = r"(?P<what>[^,.;:!?()\n]+)", any_of("a_little_less"), any_of("most_of_it")
    number = rf"(?:(?P<limit>{limit}|{any_of('exactly')})\s+)?(?P<n>{n})(?:\s*(?:-|–|to)\s*(?P<to>{n}))?"
    share = rf"(?:(?P<most_of_it>{most_of_it})|{any_of('half_of_it')})\s+(?:of\s+)?"
    patterns = {
        "number": rf"{number}\s*(?:[x×]\s)?\s*(?P<behind>{behind})?\s*{of_it}(?P<what>.*?)\s*(?P<at_the_end>{behind})?",
        "share": rf"{share}(?P<what>.+)",
        "limited": rf"\b(?P<limit>{limit})\s+(?P<n>{n})\s+{of_it}{rest}",
        "part": rf"\b{share}{rest}",
        "better": rf"\b(?P<n>(?!no|zero|a\b|an\b)(?:{n}))\s+(?:{better})\s+{rest}",
        "alone": rf"(?:(?<=[,.;:!?\n])|^)\s*(?!(?:an?|one|no|none|zero)\b)(?P<n>{n})\s+{of_it}{rest}(?=[,.;:!?\n]|$)",
        "change": rf"\b(?:(?P<less>{less})|{any_of('a_little_more')}|(?!no|zero)(?P<n>{n})\s+(?:bottles?\s+)?(?P<way>{way}))"
        rf"\s+(?:bottles?\s+)?(?:of\s+)?(?:the\s+)?{rest}",
        "changed_behind": rf"(?!no|zero)(?P<n>{n})\s+{of_it}(?P<what>.+?)\s+(?P<way>{way})",
    }
    return {name: re.compile(pattern, re.IGNORECASE) for name, pattern in patterns.items()}
