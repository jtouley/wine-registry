"""How often a shop in the person's records is known again in the listing:  uv run python evals/shops/score.py

Prints the tables of README.md.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from wine_registry.recs.shops import same_shop

HERE = Path(__file__).parent
SAID = {"yes": "taken for it", "maybe": "the person is asked", "no name like it on record": "not recognised"}


def tables() -> str:
    """Both kinds of names, for the shops the rule was set on and for those written after it."""
    sets = json.loads((HERE / "names.json").read_text(encoding="utf-8"))
    lines = []
    for kind, title in (("same", "The same shop, noted otherwise"), ("others", "Another shop")):
        said = {
            key: Counter(same_shop(n, shop["listed"], shop["town"]) for shop in shops for n in shop[kind])
            for key, shops in sets.items()
        }
        lines += [f"| {title} | set on | held out |", "|---|---|---|"]
        for answer, words in SAID.items():
            shares = (_share(said[key][answer], said[key].total(), len(sets[key])) for key in sets)
            lines.append(f"| {words} | {' | '.join(shares)} |")
        lines.append("")
    return "\n".join(lines).strip()


def _share(part: int, whole: int, shops: int) -> str:
    """With its 95 % interval (Wilson), as if there were only as many cases as shops: the names of one shop may well go
    the same way."""
    z, share = 1.96, part / whole
    middle = (share + z * z / (2 * shops)) / (1 + z * z / shops)
    reach = z * math.sqrt(share * (1 - share) / shops + z * z / (4 * shops * shops)) / (1 + z * z / shops)
    return f"{part} of {whole}, {share:.0%} ({max(0, middle - reach):.0%} to {min(1, middle + reach):.0%})"


if __name__ == "__main__":
    print(tables())
