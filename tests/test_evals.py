"""The figures an eval's README gives are those its files give today."""

from __future__ import annotations

import runpy
from pathlib import Path

EVALS = Path(__file__).parent.parent / "evals"


def test_the_figures_on_reading_a_remark_are_up_to_date():
    """A change to the check, the words or the names changes them: run evals/taste/score.py and put its tables into the
    README, better or worse."""
    tables = runpy.run_path(str(EVALS / "taste" / "score.py"))["tables"]()
    assert tables in (EVALS / "taste" / "README.md").read_text(encoding="utf-8")


def test_the_figures_on_knowing_a_shop_again_are_up_to_date():
    tables = runpy.run_path(str(EVALS / "shops" / "score.py"))["tables"]()
    assert tables in (EVALS / "shops" / "README.md").read_text(encoding="utf-8")
