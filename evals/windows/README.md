# Is a window right when nobody stated the grape?

Where nobody stated a wine's grape, its place or the name of a blend on its label may still tell how it ages (`int_wine_styles.sql`,
`docs/ARCHITECTURE.md`). To see how often that is right, the grape a reviewer named is hidden, and the ageing curve the wine gets
without it is compared with the curve of that grape.

    make fetch && make dbt-build
    uv run python evals/windows/score.py

prints the tables below. The reviews are open datasets that stay in the lake (`docs/DATA_SOURCES.md`), so no test can compare the
tables with this page: a change to the rule or to the ontology's places has to bring new ones.

Two shares with a stroke between them are of two halves of the houses.

126,395 reviewed wines from places without a style of their own.

| Rule | Wines with a window | Share | Within 2 years | 5 or more off |
|---|---|---|---|---|
| the first usual grape | 111,992 | 89% / 89% | 63% / 63% | 26% / 26% |
| only where the usual grapes age alike | 53,830 | 43% / 42% | 73% / 72% | 15% / 16% |
| and the rules name grapes, as built | 3,162 | 2% / 3% | 96% / 95% | 1% / 1% |

| The rules of the place | Wines with a window | Share | Within 2 years | 5 or more off |
|---|---|---|---|---|
| name every grape allowed | 596 | 0% / 0% | 89% / 84% | 5% / 1% |
| leave room for others, or name one not known here | 2,566 | 2% / 2% | 98% / 97% | 1% / 1% |

| As built, by place and colour | Places | Wines | Within 2 years | 5 or more off |
|---|---|---|---|---|
| all | 111 | 3,162 | 95% | 1% |
| the five largest | 5 | 1,264 | 98% | 0% |
| the others | 106 | 1,898 | 94% | 2% |

Every place counted alike, 90% are within 2 years.
The structure comes from the same grape: for 93% of the wines all seven values are within one point of the stated grape's, for 1% one is two or more off.

| The name says | Wines | Classed as a blend | Within 2 years | 5 or more off |
|---|---|---|---|---|
| which blend it is | 324 | 89% | 87% | 12% |
| "Blend" and no more | 1,100 | 84% | 57% | 37% |

"Off" is the largest distance between the two curves at the start of the peak, its end, or the last year to drink it.

## What this shows, and what it doesn't

- **No figure here is held out for the rule as built.** The first form of the rule asked for a whole list of grapes, was chosen on one
  half of the houses and looked at on the other. That a list may leave room for others was decided after both halves had been seen. The
  halves show that the figures don't hang on single houses, no more.
- **The two halves share their places**, and the rule is about places. The third table counts by place instead.
- The curves of the grapes are estimates (`ontology/grapes.yaml`). This measures whether a wine gets the estimate its grape would give,
  not whether it is at its best then. The same goes for the structure.
- Nearly every reviewer names a grape. Wines on whose label none is named may be different ones.
- In the last table a wine classed as "Red Blend" can still be the blend that its name says, or not: the class doesn't tell. "Blend"
  alone is compared with the curve of any red or white blend.
- Rosé and orange wines aren't measured: every one of a colour has the same curve, whatever its grape.
