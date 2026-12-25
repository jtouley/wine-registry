"""How often a shop in the person's records is known again in the listing:  uv run python evals/shops/score.py

Prints the tables of README.md. A hash of the listed name puts a shop, with all that is noted for it, in one half.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from wine_registry.recs.shops import same_shop

HERE = Path(__file__).parent
SAID = {"yes": "taken for it", "maybe": "the person is asked", "no name like it on record": "nothing said"}


def tables() -> str:
    """Both kinds of names, on the half the likeness was set on and on the other."""
    counts: dict[tuple[str, bool], Counter[str]] = {}
    for shop in json.loads((HERE / "names.json").read_text(encoding="utf-8")):
        held_out = hashlib.sha256(shop["listed"].encode()).digest()[0] % 2 == 1
        for kind in ("same", "others"):
            said = (same_shop(name, shop["listed"], shop["town"]) for name in shop[kind])
            counts.setdefault((kind, held_out), Counter()).update(said)
    lines = []
    for kind, title in (("same", "The same shop, noted otherwise"), ("others", "Another shop")):
        lines += [f"| {title} | half it was set on | held out |", "|---|---|---|"]
        for said, words in SAID.items():
            shares = (_share(counts[kind, half][said], counts[kind, half].total()) for half in (False, True))
            lines.append(f"| {words} | {' | '.join(shares)} |")
        lines.append("")
    return "\n".join(lines).strip()


def _share(part: int, whole: int) -> str:
    """With its 95 % interval (Wilson)."""
    z, share = 1.96, part / whole
    middle = (share + z * z / (2 * whole)) / (1 + z * z / whole)
    reach = z * math.sqrt(share * (1 - share) / whole + z * z / (4 * whole * whole)) / (1 + z * z / whole)
    return f"{part} of {whole}, {share:.0%} ({max(0, middle - reach):.0%} to {min(1, middle + reach):.0%})"


if __name__ == "__main__":
    print(tables())
