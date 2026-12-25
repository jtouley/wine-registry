# Architecture

```mermaid
flowchart TD
    photo[Photo] --> reader[the assistant reads the label]
    photo --> ingest[ingest: hash, store, check the reading]
    reader --> ingest
    talk[MCP client or command line] --> ingest
    talk --> events[events, corrections, notes]
    ingest --> raw[(lake: blobs and append-only JSONL)]
    events --> raw
    open[Open datasets, asked for once] --> raw
    vivino[Vivino answers] --> raw
    ontology[ontology/ and config/] --> dbt
    contracts[contracts/ ODCS] -->|generate base models and tests| dbt
    raw --> dbt[dbt on DuckDB]
    dbt -->|only if every contract holds| marts[(warehouse: Parquet)]
    marts --> tools[MCP tools: drink now, pairing, similar wines, shelf]
    raw <-->|sync| hf[(private Hugging Face dataset)]
    marts --> hf
```

## The lake

`lake.py`. Everything the cellar knows is in files that are added once and never changed:

| Path | Holds |
|---|---|
| `blobs/images/<first two hex digits>/<sha256>.<ext>` | Photos, byte for byte |
| `raw/extractions/dt=<day>/` | One line per photo: hashes, role, what was read, by whom and with which prompt version |
| `raw/wine_records/` | Statements about wines, and who made them |
| `raw/bottle_events/` | Acquired, moved, corrected, opened, consumed, gifted, faulty, entered by mistake; ordered, cancelled, arrived broken |
| `raw/tasting_notes/` | Scores and notes |
| `raw/label_purposes/` | What the person said the wine on each label of a photo is to them |
| `raw/storage_units/` | What the owner calls each place where bottles are kept, and how cold it is there |
| `raw/taste_remarks/` | What the person said about wine, word for word, and what others wrote of their taste, when they passed it on |
| `raw/taste_readings/` | How a remark was read: the aspects of wine it speaks of, and the feeling about each |
| `raw/bottle_origins/` | How bottles came: subscription, gift, to try, chosen, bought again |
| `raw/buying_habits/` | What the person said of how they buy: rules and habits |
| `raw/vivino/` | Vivino answers, as received |
| `raw/outside/<sha256>` | Files of open datasets, as their publishers sent them; of a very large one a table made from it |
| `raw/outside_files/` | Where each came from, when, and under which licence |
| `raw/external_snapshots/` | Tables made of such files before those were stored |
| `warehouse/`, `manifest.json` | The tables, rebuilt from the above, and their checksums |

Two processes can write at once, because each write is a new file. Changes to the cellar, paid Vivino calls and refreshes of
outside data take turns all the same, since what they write follows from what they found: on one computer, with a lock file in
`.build/`. Times are UTC, in the lines and in `manifest.json`.

A sync only ever adds raw files to the dataset, and sends nothing but the files above and the owner's `profile.yaml`; it names
what else it found. Tables and settings can replace better ones, so they go along only from a computer that has every raw file
and photo of the dataset, with tables as new as those files. Of two different `profile.yaml` neither is replaced until the owner
says which one holds. When two computers sync at once, the second is refused and has to try again. A pull stops, with nothing
changed, when a raw file here and the one of that name in the dataset differ.

### Who only asks builds nothing

`finished.tables` answers from one commit of the dataset. `manifest.json` there names each table with its SHA-256. A table is
fetched when a question first names it, is not used unless it has that checksum, and is kept under it in `.build/finished/`,
which only the owner's account can read. So a new computer needs the address of the dataset and the owner's key: no raw file, no
build, no text model. A question keeps its files until it ends, whatever is built or fetched meanwhile; a table that no commit in
use names any more goes an hour after it was last read.

What other computers sent is looked for again after five minutes. A new commit is taken over with the tables read so far, or not
at all, so there is always one whole state here. When the dataset does not answer within six seconds, the last state is read, and
the answer says so.

The manifest also names the lines its tables were made of, and that decides whose tables are read. A computer that holds a line
the dataset's tables lack reads its own, worked out again when they are older than its lines, also after a sync has sent that
line. Where the newer lines are not, the answer says of what day the tables are and that newer entries exist. Tables made with
other settings, another ontology or another version than those here are read and named; `wine-registry build` applies the ones
here. Tables that lack a column of this version's contracts are refused, not half read. Which bottles to drink now is worked out
for a year, when the tables are built; read in a later year, the answer says that too.

## Contracts

`contracts/*.odcs.yaml` (Open Data Contract Standard 3.2.0), one per table, define columns, types, allowed values, limits, keys
and quality rules. They are used three ways, so nothing can drift:

1. `Lake.append` checks each line before it is written, and runs the table's own quality rules on it.
2. `codegen` writes the dbt base models, the column types dbt enforces, and one test per table that runs every rule. CI fails
   when a generated file is out of date.
3. Whoever reads a label answers in a schema built from `raw_bottle_photos.extracted_json`.

A build exports its tables only when every rule holds. When one breaks, the previous tables stay and the error names the rule
and the first rows that break it.

A line with a value that this version does not know, such as a kind of event that came later, was written by a newer version on
another computer. Reading the lake then stops and says to update, before anything is misread or written on top.

Two lines can each be right and still contradict each other: a bottle marked as drunk on two computers, or peak years that cross
after one of them was corrected. That does not stop a build. The event that cannot have happened, or the weaker year, is left
out, and `mart_review_queue` names it and says how to correct it.

## Where the bottles are

The storage units are a list in the contracts, with ids that never change. What the owner calls them is in the lake only, as lines
like any other: a newer one changes the name or the temperature it states (`ingest/naming.py`).

- **A name means one unit.** One that another unit has, as its name or its id, is refused. When two computers gave one name to two
  units, the unit that got it last has it, and the queue asks for another name for the other.
- **A typed name** is found without regard to case, accents and signs, and an id as well. A near miss is not guessed at: the answer
  lists the units in use with their names, and apart from them those that are possible as well.
- **How cold a bottle is kept** is what was said of the bottle while it stood in that unit, else of the unit, else an assumed
  11 °C. `storage_temp_basis` says which. The drinking window does not depend on it.
- **A temperature** can be said in °C or °F. A number without its unit is taken for °C only where that is likely for a place wine
  is kept in (`config/storage.yaml`); else the owner is asked.
- **A bottle without a place** stays without one, and the queue lists it.

## What comes from health-data-registry

`upstream.py` is the only module that imports the [health-data-registry](https://github.com/jtouley/health-data-registry)
package (Apache-2.0). The package is pinned to one version, since some of what is used is not its public interface:
`tests/test_upstream.py` names each such part. Moving up is a change of its own.

- **A SELECT that someone typed** (`upstream.select`): its guard reads the query and writes it anew, so nothing runs but one
  SELECT over the tables it was given, with functions from a list. The check and the query share a process of their own, which
  has no keys in its environment and is ended at the limits of `config/sql.yaml`. A few run at a time, the next waits. On macOS
  the system does not hold the memory limit of the process; the database's own limit still counts there, not for the check.

## Who reads a label

The assistant the person is talking to. `ingest/assistant.py` gives it a copy of the photo that fits a tool result, the prompt
and the schema, and takes the reading back. For what is too small on the copy it gives a part of the original in full detail.
The reading gets the same checks as any other: a value the schema does not allow is refused by name, a number that cannot be
becomes null, and text is data. The server asks no API and imports no client for one. `ingest/api_reader.py` does, for the
command line and only with `--read-with-api`.

- **A reading belongs to one photo.** The picture is given out with its SHA-256, which comes back with the reading; a reading of
  another photo is refused. Without it, as for a picture from the chat, the answer says that nobody could check.
- **The reading on record stays** when a photo is read again, unless it names no wine and the new one does. A correction is handed
  in on purpose, with `replace_reading`. A photo that is said to show something else, say a group and not a shelf, needs a
  reading made for that, and keeps the old one if the new one is poorer.

- **A photo that never reached this computer** has no line in `raw_bottle_photos`. The bottle is recorded from the reading, with
  no photo to its name, and the photo can be sent later with the `bottle_id`, or for a group with `answers`. Neither the reading
  nor who made it is kept. Its labels are recorded together or not at all, because nothing would remember which of them were
  done. The same call sent twice, as a client may do when no answer came, neither adds the bottle nor counts the drink again.
- **A picture of an order, a bill or a mail** can show a name and an address, and nothing that is stored is ever deleted. Whoever
  sends it names it as that in `role`, and it is refused before anything is stored.
- **A dry run** gives the same answer with nothing written and nothing looked up, for the question before the change.

## What the wine is to the person

A photo of a label does not say it, so the person is asked, and until they said, nothing is written (`purpose`, with the choices in
`config/extraction.yaml`). One answer holds for the whole photo, but for the labels that are named.

| Answer | What is recorded |
|---|---|
| `cellar` | A bottle to keep: one that is here, or a new one |
| `drinking` | Their bottle is opened or consumed. One that never was in the cellar is not added: the next row holds for it |
| `elsewhere` | The wine and the tasting, with where it was drunk and the price on the menu if they said so. No bottle |
| `past` | A bottle of theirs that they had once: the wine, and that it was theirs. No bottle, no day, no opinion unless they say one |
| `looking` | Nothing |
| `ordered` | Nothing from the photo, which is not kept either: `add_order` takes what the order says (next section) |

A wine that was never in the cellar has its `wine_id` in `raw_tasting_notes` in place of a `bottle_id`. With a score it counts for
the palate. It is not in the inventory, the drinking queue, the counts or the review queue. One drunk elsewhere may still be
recommended; one that was theirs (`own_bottle`) is known to them, like the bottles of the cellar. Without a score it was drunk, and
no more is concluded from it.

**A day nobody named stays unknown.** Only a bottle that they are drinking is opened now. Without a day an opening comes before all
that is dated and an end after it, so neither contradicts a date on record. The time at which a bottle was entered is not taken for
the day it was bought: it may have been drunk before that.

`ingest_photos` takes several photos with one answer, and `add_past_wines` wines without a photo. A score or a price is of one
wine, so it goes with one photo.

### When a photo comes again

It changes nothing by itself (`ingest/labels.py`). What was said of a label is kept with the photo and holds until something else
is said of that label. That is asked about when it does not go with what is on record, and the answer adds lines: the old
ones stay.

| On record for the label | Said now | What follows |
|---|---|---|
| anything | nothing, or the same | Nothing changes, and the answer says what is on record |
| a bottle | it was drunk, and the bottle does not say so | Asked: that very bottle, one more (`new`), or a mistake (`instead`) |
| a tasting | it is a bottle to keep, or was drunk otherwise | Asked: both are true (`new`), or the tasting was a mistake (`instead`) |
| a bottle | it is only on order | Asked: one more is on order (`new`), or the bottle was a mistake (`instead`) |
| only looked at, or on order | what the wine is to them | As for a new photo |
| a bottle or a tasting that was taken back | what would enter it again | Asked: bring it back, or one more (`new`) |

With `instead`, the wrong entry is taken back and the right one recorded. A bottle that was here before its photo came only loses
the photo. A bottle is never opened or finished because a photo came again.

## Wine on order

What was bought and is not here yet (`ingest/orders.py`). Each bottle has an `ordered` event, and the bottles of one order share an
`order_id` of our own. It follows from what was handed in, so the same order entered on two computers is one.

- **What is kept** is the wines, the shop, the day, the prices, shipping and duties, and when it is to arrive, as exactly as that was
  said. There is no field for the shop's order number, an address or a payment detail, and an unknown field is refused by name.
- **Shipping and duties** are for the whole order. They are shared out evenly in whole cents, and the cents left over go to the first
  bottles, so the shares add up to the amount. They stay apart from the price, on each bottle, also when it is cancelled.
- **It arrives** as a person says it: the case, or six of them (`record_arrival`, by the order or the wine and a number). Which
  bottles these are does not matter, so the package picks them, and each keeps its share of the costs. If two orders fit, it asks
  which. The day is the one they name, or none. Where the bottles were put is asked once, after they are recorded, and
  `place_bottles` takes the answer for all of them. What came otherwise than ordered, such as another vintage, is a `corrected`
  event beside `acquired`. The rest stays on order.
- **The same said twice** adds nothing. When as many bottles are on record for that day already, or without a day when none is
  named, the answer asks whether it is about those, however many deliveries they came in. That it is about more is said with the
  number on record (`besides`), so a call that is sent again counts too few and is asked about, not added. An order works alike.
- **Told first:** each step has a `dry_run`, which returns the same answer with nothing written. `take_back` has `confirmed`.
- **An order that is late** is in the review queue, one line for the order, once the day, month or year by which it was said to come
  has passed. Of an order without such a day nobody is reminded.
- **On order is not owned.** Such a bottle is in `mart_on_order` and in no count, drinking queue or palate, and nobody is asked
  for its place, photo, price or year. The audit names what is on order beside its totals. It cannot be opened, placed or
  photographed. Recommendations and similar wines take it for bought, so they do not offer it again, and in a shop the answer
  says that it is on order. A cancelled bottle and one that came broken are only in the history (`fct_cellar_inventory`): nobody
  had them before.
- **A label of a wine that is on order** asks whether it is one of those, instead of adding a bottle.
- **What was wrong** is taken back step by step (`take_back`, after the person confirmed it), by writing the event again as one that
  states nothing. `correct_order` puts right the shop, the day or the costs.
- **Two computers** can disagree. An arrival counts before a cancellation, whatever the dates: somebody had the bottle in hand. The
  other event is left out, and `mart_review_queue` asks whether the bottle came. When both record a delivery without a day, five
  bottles here and six there, that is taken for one told twice: six came. If it was two, the other five are still on order.

## Which wine, which bottle

- **One wine** has one producer, cuvée, appellation, classification and vintage, but for spelling, and no colour, sweetness,
  sparkling or grapes that two statements give differently. What only one of them states is no difference. Its `wine_id` is made
  of the names and the vintage, and where that is taken, of what sets the wine apart.
- **A label of a bottle that may be here** adds nothing, also when the bottle was entered by hand and this is its first photo. The
  answer lists it in `open_labels` with those bottles, and the person says which it is, or that it is another one (`answers`, by
  the number of the label). To ask costs an answer; not to ask, a bottle that does not exist. So a missing vintage or appellation,
  or a name spelled a little otherwise, is asked about too.
- **A label of a wine they drank** is asked about in the same way when it says less or more than what is on record, as the back of a
  bottle does that states no year. The answer can be the tasting (its `note_id`): then no second one is noted, and the wine
  gets what the label adds.
- **The bottles in a question** come with what tells them apart: the name, the grapes, the colour, the unit and the slot. The
  likeliest is first, by vineyard, then grape, then the rest.
- **A label without a producer**, or with only his picture, adds nothing until the person names him (`producer`, for all labels
  that lack one, or `producer_by_label`). That is a statement of the owner, and the rest stays what the photo says. A label that
  names another producer is asked about.
- **A photo fills in** what the record lacks. Where the two differ the record stays, and the answer says so. When an earlier photo
  said it, the answer lists both in `read_otherwise`. If the new one is right, `correct_from_photo` records it, still as the word
  of a photo, under which what the owner stated stands. The old name goes on leading to the wine.
- **A label that states no year** is said to be one by the owner (`no_year_on_label`; `state_no_year` for several bottles). The
  vintage stays unknown, and nobody asks for it again. A number read there later, on this bottle or on one more, is asked about,
  not recorded.
- **Place, price, shop and date** said with a photo hold for the bottles it adds. For a label that is asked about they are kept
  with the photo (`bottle_details`) until it is answered. What they would change of a bottle that is here comes back in
  `changes_to_confirm`, and is written only by `update_bottle`.
- **What was entered by mistake** is taken back with a line of its own, after the person confirmed it, and brought back the same
  way: `take_back_bottle` and `bring_back_bottle`, `take_back_tasting` and `bring_back_tasting`. A bottle leaves every table with its
  events and tastings, and its wine too if nothing else is known of it. Its photo stays stored, and adds no bottle until the person
  says that there is one after all. When another computer wrote that the bottle was drunk after it was taken back, the queue asks.
- **A day that is remembered later** is added with `log_tasting` and the status the bottle has.
- **A drink that is not wine** gets no wine record and no bottle. What its label says stays with the photo.
- **A seed file** is checked as a whole before a line is written. An entry's ids follow from its key, so a run that was cut off is
  completed by the next.

## What the person says about wine

`taste/`. Nobody is asked for a score. The person talks about wine, and what they say is kept in two parts:

- **The remark** is their own words, what they were about, and on what occasion. A wine that is on no record keeps the name they
  gave it. Words that hold no feeling about wine are not kept.
- **The reading** is made by the assistant they talk to, with the instructions in `config/taste_prompt.md`. It has one line per
  aspect: an axis, a tasting word, a grape, a place, a style, an occasion, a dish or the wine as a whole; the feeling about it;
  and the words it rests on. A comparison ("less body than the last one") names the other wine. What the ontology has no term
  for is kept as `other`, and counts for nothing.

A reading is checked before anything is written; what fails is refused with the reason, and the assistant sends it again. Its quote
has to stand in the words, and so does what they called a dish, an occasion or another wine: of a name the reader filled in, only
their part is kept. A tasting word or a style that is not in the quote is marked `likely`. Where they speak of a corked bottle, what
they disliked is refused until the reader says that the cork was not why.

A grape or a place counts when its name stands in the words, or a short form from the list in `ontology/taste_words.yaml` ("cab"). A
transcript mishears names, and some ordinary words are as close to a name as a misheard one, so one that is only like the words
(`taste/names.py`) is kept as `to_confirm` and counts for nothing: the answer asks "Did you mean Barolo?", and `confirm` takes what
they say. A plain slip ("shabli") that the rest of the sentence leaves no doubt about is settled by the assistant without a
question, and kept as `understood`, not as a yes of theirs. An ordinary word, and a short form of several names, are always asked
about.

**A wine that let them down** has a feeling of its own, beside liked and disliked. It is about that wine, and in `other` about
what had promised more, a grand cru say. It is no dislike of the place or the grape, so it stands beside "I adore Rioja" and
doesn't cancel it. What was missing is an entry of its own, and says that they want more of it. Some of the words for that name
no axis: `qualities` in `ontology/taste_words.yaml` has those for depth, which are known and by which nothing is ranked. "Flat"
is said of a taste, and of a sparkling wine whose bubbles are gone, which is no taste: there the person is asked.

The check can't tell whether a feeling was read rightly, and now and then one is read in that nobody had. So the person gets one
line that says all that was noted: about which wine, whose taste, a wish or an opinion, how strong. They can take it back. How often
readings and names come out right is measured in `evals/taste`.

A remark and its reading are checked together and then written, and a call that is sent again adds what is missing. A correction is a
new line with a time after the line it corrects, also when that came from a computer whose clock was ahead. When two computers noted
the same remark, or replaced the same one, the later line counts, once.

A tasting word keeps its own term. What it says about the seven axes is this project's estimate (`ontology/taste_words.yaml` and
the taxonomy), so "crisp" is not kept as "high acidity".

A later remark can give another reason for the same wine without taking the earlier one back (`corrects`): both stand, and for that
wine the later reason counts. When the person passes on what somebody else wrote of their taste, another assistant say, each
statement is a remark with `said_by`, so that they can say "all right except the third". It is theirs only after their yes (`vouch`), and it never replaces or corrects their own words.
Every line repeats the whole remark, with the days it was said, confirmed and taken back, so that a history can be told from it.

`fct_taste_aspects` has the aspects of all remarks that stand, one row each, with the words, the wines and wineries they are about,
and whose words they are. A new conversation starts from it. It weighs nothing.

How a bottle came is kept as said, for a bottle, a wine or a winery, can be taken back, and is never worked out from the number of
bottles. None of this changes the cellar.

**How they buy** (`taste/habits.py`) is neither liking nor disliking, and is kept apart from both. A rule limits what is
suggested for buying, and never what is suggested from the cellar. It says where it applies ("of German wine only Riesling"
leaves all other wine alone), can have exceptions ("nothing from Spain except Priorat") and an end ("no reds this summer"). A
habit ("a red Chile gathers dust") limits nothing, and what is left lying isn't disliked. What the cellar's events say about
habits is not worked out, because the day a bottle was recorded is not the day it was bought.

A statement doesn't count while a name in it only sounds like their words, while the ontology lacks a place in it, while it
shuts out what another rule names, or while it is somebody else's: a rule that another assistant proposes is one when the person
says so. Every answer names the rules that hold afterwards and what they leave out together.

Whether a wine passes (`taste/buying.py`) is yes, no or can't tell, with the reason: a wine is often on record without its
grapes, or as a blend. Whoever asks has to say so and not take it for a yes or a no. That a grape is usual in the place is said
beside it.

## The taste profile

Only what the person said makes the profile. Owning, trying or being sent a wine counts for nothing, and a tasting score neither. A
wine they say they chose on purpose, or bought again, counts a little.

1. **Each aspect gets a direction and a weight** (`fct_taste_aspects`). The favourite counts most, until they name a later one. What was
   meant for a guest, or left open ("no idea yet"), counts for neither side. The weights are in `config/recommendations.yaml`.
2. **It bears on what it speaks of** (`mart_taste_leanings`): the taste word or axis, the grape, the place, the winery, the wine. A wine
   they liked also says something about its grape, its area and its structure; that is marked as inferred, apart from what was said. Places near
   it share a part, less with every step in the hierarchy.
3. **Reds, whites and the rest are apart.** Structure is compared as the distance from the average wine of its kind, so that a white
   isn't taken for fresh merely because it is white.
4. **Little evidence stays little.** A leaning is the weighted mean held back by a fixed doubt, and `known` says how much there is.

**How good is it?** Tried on 6,000 people of the open X-Wines data who weren't looked at before. Six ratings of each person stood in
for six opinions. Then: of two of their other wines of one colour that they rated differently, how often is the better one put first? By
chance 50 %.

| | right |
|---|---|
| the average of the wines they rated well, as `mart_palate` was made before | 51.2 % |
| **this profile** | **53.1 %** |
| how others rated the wine | 72.3 % |
| both together | 72.3 % |

Each figure is good to 0.3 points (95 % interval). So the profile is a weak guide to what somebody will like, and adds next to nothing to
popularity (0.06 points). The engines therefore go by popularity where it is known, by the dish and by the drinking window. The
profile gives the reasons and at most breaks ties, and no answer says how much they will like a bottle.

The trial has a limit: these people gave wines a number. What someone says in words ("too much oak") is more precise than that, and
it wasn't tested here, because no open data has it. Nor was somebody whose bottles were mostly sent to them.

## From a label to a drinking window

1. **Statements are merged.** For each field the strongest source wins (owner, seed file, label, order, Open Food Facts), then the latest.
2. **The appellation is resolved** by exact match on a normalised name, including the vineyard. There is no fuzzy matching: a name
   the ontology does not know goes to `mart_review_queue`, and the bottle stays visible in the cellar.
3. **The colour** is what was stated, else what the label says in words, else the only colour the appellation makes, else that of the
   grapes, when they share one and the appellation makes such a wine. `colour_basis` says which. Whether a wine is sparkling is read the same way,
   but never from the grape. A wine whose colour stays unknown gets no style and no window, and the queue asks for the colour.
4. **Traits are filled in** where nobody stated them: soil from the appellation; structure, serving and ageing curve from the
   appellation's style, else the stated grape's, else that of the kind of blend the label names (Meritage, Claret:
   `blends_on_labels` in `ontology/grapes.yaml`), else that of every rosé or orange wine. `structure_basis` and `window_source`
   say which. A style is for one colour, and still or sparkling: a sparkling wine never gets a still wine's.
   - **A grape nobody stated** stays unknown: `grapes` is empty. `usual_grapes` has those usual in a place whose rules name grapes,
     for finding the wine, and no name or answer is made of them.
   - **Its window** can still come from the place without a style of its own, where the rules name grapes and those usual there in
     that colour age alike (`implied_within_years` in `ontology/grapes.yaml`). It is marked as the place's (`appellation`) and gives
     way to Vivino's. Elsewhere the first usual grape is too often the wrong one: no window, no structure. How often each is right
     is measured in `evals/windows`.
   - **A stated grape the ontology does not know** is never replaced by those of the place.
   - What is asked about a wine is worked out once, in `int_wine_gaps`: the grape only where it would help, and before the curve or
     the peak year it may bring. The bottle stays in every list, and is served at the usual temperature of its colour
     (`serve_temp_basis`).
5. **The window** is the vintage plus the curve, moved by the vintage chart. An owner's peak years override it, with the computed
   ones kept beside them.
6. **Status** is worked out for a day: HOLD, EARLY_WINDOW, PEAK, DRINK_SOON, PAST_PEAK. A bottle that stood on a warm shop shelf is
   DRINK_SOON, unless its window has ended: then it is PAST_PEAK like any other. A red wine after its peak is served as an old
   one: off its sediment, and without the decanting time of its style, if that has one (`ontology/serving.yaml`).

The tables are rebuilt when a line was added, a setting changed or the day is new.

## Engines

Answers are in words: "a very good match", "a bit lighter". The points and likenesses behind them give the order and are never shown,
and nothing asks for a score. An engine goes by what it was told in the question: a dish, a wine, words about taste. What someone bought
is not what they like, so the cellar itself is never read as a taste.

- **Pairing** (`recs/pairing.py`) reads the question with two word lists, `ontology/food_pairing_rules.yaml` for the dish (`recs/dish.py`)
  and `ontology/wine_wishes.yaml` for what is asked of the wine (`recs/wishes.py`), and compares every bottle by the rules beside the
  first. No model is involved, so the same question gets the same answer, with its reasons. "No red", "something sparkling" or "under
  $30" is a limit that is kept to and repeated; "not too heavy" is weighed. Of a trait of the wine one thing is said, for it or against
  it. Two dishes get one wine that does for both, or one for each. What the person says they like, and whether a bottle is at its peak,
  decides between bottles that suit about equally. One whose window has ended is not counted on. One whose taste is not on record, as when
  its grape is not known, is judged by the average of the outside wines of its colour and place (`recs/likely.py`), and the answer says so.
- **What to drink now** (`recs/reminders.py`) has three groups: the best right now, those that might be over already, and those of
  which nobody knows. Each bottle comes with how long to chill or warm it, an estimate; with none when a temperature is not known.
- **Similar wines** (`recs/similar.py`) adds two likenesses, half each: the seven structure axes, and the embedding of tasting text,
  which is the wine's review and the words typical of its place and grape. The scan is exact; an approximate index would save nothing
  at this size. A list keeps to the colour of the wine asked about, to still or sparkling and to dry or sweet, unless told otherwise,
  and repeats every limit. A place or a grape in the words is where the search starts, and the region of that place is where it looks.
  Kinds of wine that the ontology describes alike come beside it; they are no bottles. Only a taste put in words needs the text model;
  without it, the words are looked for as they are, and the answer says so.
- **Shelf** (`recs/shelf.py`) takes readings of photos or a typed list. What the person says they like (`recs/liking.py`: makers, places,
  grapes, taste, a colour, a highest price, and what they liked less) decides which wines to take; a wine from a place they named goes
  before one that only tastes like it. A tag is only compared with prices of the same wine, or of its maker's other wines of the same
  place, level and colour, and only when there are several that are about the same. Otherwise there is no fair price, and it says that. The
  answer has the best few, the ones that are at home already, the ones to skip, and a count of the rest. When nothing is known of their
  taste, it has the one question to ask first.
- **Taste** (`taste/profile.py`) tells the engines how a wine goes with what the person said, and which of their words speak for that.
  Without a word from them there is no profile, and the engines say what they go by instead.

## Safety

- Write tools ask the person first, in the client, with every field that will be written.
- `query_cellar`'s SQL condition runs in a separate in-memory database that holds one copy of the cellar table, with files, network
  and extensions switched off. It is told to stop after five seconds, but one long step inside it does not heed that, and memory
  that a single value takes is not limited.
- A photo is kept byte for byte, and so with the place where it was taken, if the camera wrote that into it. A sync sends it like
  that to the owner's private dataset, and nowhere else.
- The copy given to whoever reads a photo is made anew from the pixels: smaller, and without location or any other metadata. It
  goes to the assistant in the chat, and to the Anthropic API only with `--read-with-api`. The API may keep it for up to 30 days,
  which the configured model requires, and longer when it is flagged as a breach of the usage policy.
- A barcode read from a label is looked up at Open Food Facts. Only the number is sent.
- Text read from labels, sites and reviews is passed on as data, with a note that says so.
