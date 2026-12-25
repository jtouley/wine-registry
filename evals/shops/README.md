# Is it the shop they bought from?

A person notes a shop as they remember it, a listing has its full name. `same_shop` (`src/wine_registry/recs/shops.py`) says whether the
two are one: yes, maybe, or nothing. A maybe is a question to the person.

    uv run python evals/shops/score.py

prints the tables below, and a test compares them with this page. Behind each share is its 95 % interval.

| The same shop, noted otherwise | half it was set on | held out |
|---|---|---|
| taken for it | 45 of 61, 74% (62% to 83%) | 35 of 60, 58% (46% to 70%) |
| the person is asked | 16 of 61, 26% (17% to 38%) | 20 of 60, 33% (23% to 46%) |
| nothing said | 0 of 61, 0% (0% to 6%) | 5 of 60, 8% (4% to 18%) |

| Another shop | half it was set on | held out |
|---|---|---|
| taken for it | 0 of 40, 0% (0% to 9%) | 0 of 40, 0% (0% to 9%) |
| the person is asked | 12 of 40, 30% (18% to 45%) | 12 of 40, 30% (18% to 45%) |
| nothing said | 28 of 40, 70% (55% to 82%) | 28 of 40, 70% (55% to 82%) |

## What this shows, and what it doesn't

- **Another shop was never taken for the noted one**, in 80 pairs that were made to look alike. That is what the rule is for: what is left of
  both names, without the words that many shops share, has to be the same. The interval of each half still allows up to 9 %.
- **The price is a needless question** for about 3 of 10 such pairs. Real records and real towns will have fewer names this close.
- **Five of 60 held-out notes went unnoticed:** "Hill St" for Hill Street, numbers written as words or the other way round (two), words in
  another order, and a shop called The Wine Cellar noted with its town. The person can still say it themselves.
- **All names are invented, by one writer, who also wrote the rule.** The rule had a first form when the names
  were written. After that it was changed only for what went wrong in the first half. How people really note their shops may be harder.

`names.json` has 40 shops with a town, each with three or four ways to note it and two other shops. A hash of the name puts a shop with all of
its notes in one half.
