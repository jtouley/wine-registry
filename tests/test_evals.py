"""The figures an eval's README gives are those its files give today, and none is worse than its floor."""

from __future__ import annotations

import runpy
from pathlib import Path
from typing import Any

import pytest

from wine_registry.settings import read_yaml

TASTE = Path(__file__).parent.parent / "evals" / "taste"


@pytest.fixture(scope="module")
def score() -> dict[str, Any]:
    return runpy.run_path(str(TASTE / "score.py"))


def test_the_figures_on_reading_a_remark_are_up_to_date(score: dict[str, Any]):
    """A change to the check, the words or the names changes them: run evals/taste/score.py and put its tables into the
    README, better or worse."""
    assert score["tables"]() in (TASTE / "README.md").read_text(encoding="utf-8")


def test_reading_a_remark_gets_no_worse(score: dict[str, Any]):
    """Putting a worse figure into the README is not enough: floors.yaml says how good the check has to stay."""
    counts, limits = score["counted"](), read_yaml(TASTE / "floors.yaml")
    least, most = limits["at_least"], limits["at_most"]
    assert {*least, *most} == {*counts}, "every count has one limit"
    worse = {name: counts[name] for name in least if counts[name] < least[name]}
    worse |= {name: counts[name] for name in most if counts[name] > most[name]}
    assert not worse
