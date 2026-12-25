# Is a remark read right?

A person talks about wine, an assistant reads what they said (`config/taste_prompt.md`), and the program checks the reading before it
is kept (`src/wine_registry/taste/`). This folder measures both.

    uv run python evals/taste/score.py

prints the tables below. A test compares them with this page, so a change to the check, the tasting words or the ontology's names that
changes a figure has to change it here too, better or worse.

The two keys have the same thing in 76 of 91, 84% (75% to 90%).

| As read | large reader | small reader |
|---|---|---|
| feelings found | 74 of 76, 97% (91% to 99%) | 71 of 76, 93% (86% to 97%) |
| the right way | 74 of 74, 100% (95% to 100%) | 70 of 71, 99% (92% to 100%) |
| read in: in neither key | 7 of 96, 7% (4% to 14%) | 7 of 89, 8% (4% to 15%) |
| not in both keys, the worst case | 17 of 96, 18% (11% to 27%) | 13 of 89, 15% (9% to 23%) |

| What the check lets count at the first go | large reader | small reader |
|---|---|---|
| feelings found | 66 of 76, 87% (77% to 93%) | 65 of 76, 86% (76% to 92%) |
| the right way | 66 of 66, 100% (94% to 100%) | 64 of 65, 98% (92% to 100%) |
| read in: in neither key | 6 of 86, 7% (3% to 14%) | 6 of 81, 7% (3% to 15%) |
| not in both keys, the worst case | 15 of 86, 17% (11% to 27%) | 12 of 81, 15% (9% to 24%) |

| Entries | large reader | small reader |
|---|---|---|
| counted | 86, of these 71 right | 81, of these 69 right |
| the person is asked about the name | 4, of these 4 right | 4, of these 4 right |
| sent back to the reader | 6, of these 4 right | 4, of these 3 right |

| A kind of wine | large reader, before | large reader, now | small reader, before | small reader, now |
|---|---|---|---|---|
| one liking of several things: read as one | 0 of 22, 0% (0% to 15%) | 22 of 22, 100% (85% to 100%) | 0 of 22, 0% (0% to 15%) | 20 of 22, 91% (72% to 97%) |
| one of the things read as liked by itself | 22 of 22, 100% (85% to 100%) | 0 of 22, 0% (0% to 15%) | 21 of 22, 95% (78% to 99%) | 2 of 22, 9% (3% to 28%) |
| kept as one | 0 of 22, 0% (0% to 15%) | 21 of 22, 95% (78% to 99%) | 0 of 22, 0% (0% to 15%) | 19 of 22, 86% (67% to 95%) |
| kept, with one of them liked by itself | 3 of 22, 14% (5% to 33%) | 0 of 22, 0% (0% to 15%) | 8 of 22, 36% (20% to 57%) | 2 of 22, 9% (3% to 28%) |
| sent back to the reader | 19 of 22, 86% (67% to 95%) | 1 of 22, 5% (1% to 22%) | 13 of 22, 59% (39% to 77%) | 1 of 22, 5% (1% to 22%) |
| two likings in one breath: read as one | 0 of 8, 0% (0% to 32%) | 0 of 8, 0% (0% to 32%) | 0 of 8, 0% (0% to 32%) | 0 of 8, 0% (0% to 32%) |
| kept as one, wrongly | 0 of 8, 0% (0% to 32%) | 0 of 8, 0% (0% to 32%) | 0 of 8, 0% (0% to 32%) | 0 of 8, 0% (0% to 32%) |

| A wine that let them down | large reader | small reader |
|---|---|---|
| it let them down: read as that | 14 of 14, 100% (78% to 100%) | 10 of 14, 71% (45% to 88%) |
| kept as that | 13 of 14, 93% (69% to 99%) | 9 of 14, 64% (39% to 84%) |
| it did not: read as if it had | 0 of 26, 0% (0% to 13%) | 2 of 26, 8% (2% to 24%) |
| one wine: read against its grape or place | 0 of 34, 0% (0% to 10%) | 1 of 34, 3% (1% to 15%) |
| kept against its grape or place | 0 of 34, 0% (0% to 10%) | 0 of 34, 0% (0% to 10%) |
| a grape or a place as such: read against it | 6 of 6, 100% (61% to 100%) | 6 of 6, 100% (61% to 100%) |

| Misheard names, under the right name | half it was set on | held out |
|---|---|---|
| counts | 0 of 143, 0% (0% to 3%) | 0 of 130, 0% (0% to 3%) |
| the person is asked | 84 of 143, 59% (51% to 66%) | 75 of 130, 58% (49% to 66%) |
| sent back to the reader | 59 of 143, 41% (34% to 49%) | 55 of 130, 42% (34% to 51%) |

| Everyday words, under the nearest name | half it was set on | held out |
|---|---|---|
| counts | 0 of 386, 0% (0% to 1%) | 0 of 234, 0% (0% to 2%) |
| the person is asked | 39 of 386, 10% (7% to 14%) | 26 of 234, 11% (8% to 16%) |
| sent back to the reader | 347 of 386, 90% (86% to 93%) | 208 of 234, 89% (84% to 92%) |

"The right way" is liked or disliked, and more or less of a thing. Behind each share is its 95 % interval.

## What this shows, and what it doesn't

- Now and then a feeling is read in that nobody had: 7 of 96 and 7 of 89 entries. No check finds those. The person is told what was noted
  and can take it back.
- What is sent back is not lost: the assistant gets the reason and tries again. That second try isn't measured, so the second table is
  the least that counts.
- **The remarks are invented, and those who wrote, labelled and read them are models of one family.** They may share habits a real person
  doesn't have, and real talk may be harder. Nothing here was said by the owner of a cellar.
- The readings were made once, before the check had its present form. The first table is about the readers alone. The other two are about
  the check as it is now, which was set on other remarks.
- That nothing counts by its sound alone is so by design. What the name tables measure is how often the person gets a question: a useful one
  for 58 % of the misheard names, and for 11 % of ordinary words a needless one, if a reader took such a word for the name nearest to it.
- "Whites from Tuscany" is one liking and says nothing about white wine or Tuscany. Without a way to say so, the parts always came apart.
  "Before" is the instructions of then, with the check of now. In 2 of 22 the small reader still leaves something alone: one has no term
  and counts for nothing, the other is a liking for ripe fruit that nobody has. There are 43 such remarks: 13 were for working on the
  instructions, and the table is about the other 30. Those are no longer fresh: earlier wordings had been tried on them, and one rule of
  the check, that what was named once can't be entered twice, came after a reading of them.
- A wine that let somebody down is told from one they disliked, and the letdown hardly ever goes to its place or its grape. The small
  reader misses 4 of 14, and in 2 of 5 remarks in which somebody else was disappointed, or nothing was expected, it takes the letdown
  for theirs. These 40 had been read once before, and since then the instructions changed for other reasons than what came out.
- The voices are synthetic and speak clearly, and most names are heard by two recognisers, so the misheard names are not all independent.

## The files

- `remarks.json`: 60 remarks, with what the talk was about before, and the key of their writer: one label for each thing the person has a
  feeling about, and every right way (`terms`) to say it in the ontology's words. The writer had to include dictated and sloppily typed
  remarks, misheard names, comparisons, requests for guests, jokes, private matters beside the wine, and at least ten remarks with no
  feeling in them. `trap` says what a careless reader would read in.
- `second_key.json`: the labels of a second labeller, who worked from the same description and didn't see the first ones. Feelings are
  counted on the 76 things that both labelled in the same way.
- `readings_large.json`, `readings_small.json`: what two assistants made of the remarks, a large and a small one. They saw the instructions
  and the fields, and none of the labels. The instructions have a few lines more since then: on text that the person only passes on, on
  two wines in one breath, on a wine liked better than another, on "nothing against it", and on who settles a name. The readers
  weren't measured again with them.
- `kinds.json`: the 43 remarks about kinds of wine. A writer who hadn't seen the instructions made 39 of them, with the key; the other
  four come from those who built it. With what a large and a small reader made of each, by the instructions before and now.
- `let_downs.json`: 40 remarks on wines that let somebody down and on those that didn't, by a writer who hadn't seen the instructions,
  with the key: which of the two it `is`, and the grape or place that they like or dislike `in_general`.
- `names.json`: 180 grapes and places drawn at random from the ontology, spoken in a sentence by one or two of three synthetic voices and
  written down by two open speech recognisers. `heard` is what was written where the name should stand. A hash of the name puts it in
  one half; three names seen too early were moved to the half the limits were set on.
- `everyday.json`: the words of the remarks, without names of wines, grapes and places. The held-out ones are those of the 60 remarks here;
  the others come from 60 earlier ones, on which the instructions and the check were set.

How things are counted was fixed before any reading was made, and is described in `score.py`.
