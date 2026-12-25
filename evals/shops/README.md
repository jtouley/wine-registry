# Is it the shop they bought from?

A person notes a shop as they remember it, a listing has its full name. `same_shop` (`src/wine_registry/recs/shops.py`) says whether the
two can be one: yes, maybe, or no name like it. A maybe is a question to the person.

    uv run python evals/shops/score.py

prints the tables below, and a test compares them with this page. Behind each share is its 95 % interval, taken as if there were only as many
cases as shops (50 held out, 90 set on), because the names of one shop may well go the same way.

| The same shop, noted otherwise | set on | held out |
|---|---|---|
| taken for it | 174 of 271, 64% (54% to 73%) | 107 of 150, 71% (58% to 82%) |
| the person is asked | 86 of 271, 32% (23% to 42%) | 35 of 150, 23% (14% to 37%) |
| not recognised | 11 of 271, 4% (2% to 10%) | 8 of 150, 5% (2% to 15%) |

| Another shop | set on | held out |
|---|---|---|
| taken for it | 0 of 230, 0% (0% to 4%) | 0 of 150, 0% (0% to 7%) |
| the person is asked | 112 of 230, 49% (39% to 59%) | 93 of 150, 62% (48% to 74%) |
| not recognised | 118 of 230, 51% (41% to 61%) | 57 of 150, 38% (26% to 52%) |

## What this shows, and what it doesn't

- **No other shop was taken for the noted one**, held out in 150 pairs made to look alike, 43 of them the same name with another kind of
  shop. The interval still allows up to 7 %. For a yes, what is left of both names without the words that many shops share has to be the
  same, and the noted name may not say another kind of shop or another branch.
- **The price is questions:** about 6 of 10 such pairs are asked about, and a quarter of the right ones. Real records and real towns will
  have fewer names this close.
- **Eight of 150 went unrecognised:** a number written as a digit (three), "St" for Street, a dropped apostrophe (two), a town written
  in one word, and a shop called Castle noted with its town, Castle Ferry. When they name such a shop, the answer says that none is listed.
- **The rule was changed twice.** At first a name with another kind of shop was a yes, which no pair here showed: the review of the pull
  request did. Then 50 new shops showed "Cork Lantern Beer" taken for "Cork Lantern", in 8 of 150. Both sets now belong to the names the rule
  is set on, and the held-out ones were written after its last change and used once. Whoever changes it again needs new ones.
- **All names are invented, by one writer, who also wrote the rule.** How people really note their shops may be harder.
- **Not measured here:** that a yes becomes a question when another shop in the country can be meant too. `tests/test_shops.py` has that.
