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
    marts --> tools[MCP tools: search, pairing, drink now, changes, orders, shops]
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
| `raw/web_facts/` | What the assistant found with its own web search: one line per page, or per search that found nothing |
| `raw/buying_habits/` | What the person said of how they buy: rules and habits |
| `raw/vivino/` | Vivino answers, as received |
| `raw/outside/<sha256>` | Files of open datasets, as their publishers sent them; of a very large one a table made from it |
| `raw/outside_files/` | Where each came from, when, and under which licence |
| `raw/external_snapshots/` | Tables made of such files before those were stored |
| `warehouse/`, `manifest.json` | The tables, rebuilt from the above, the SQL that the app asks with, and their checksums |

Two processes can write at once, because each write is a new file. Changes to the cellar, paid Vivino calls and refreshes of
outside data take turns all the same, since what they write follows from what they found: on one computer, with a lock file in
`.build/`. Times are UTC, in the lines and in `manifest.json`.

A sync only ever adds raw files to the dataset, and sends nothing but the files above and the owner's `profile.yaml`; it names
what else it found. Tables and settings can replace better ones, so they go along only from a computer that has every raw file
and photo of the dataset, with tables as new as those files. Of two different `profile.yaml` neither is replaced until the owner
says which one holds. When two computers sync at once, the second is refused and has to try again. A pull stops, with nothing
changed, when a raw file here and the one of that name in the dataset differ.

What two computers, or two versions, wrote may not go together. Whatever is refused stays here as it was:

- **A line that no build can read,** or that breaks a rule of its table, is not sent, nor is a line that needs it. The answer names
  the file and the line, and what to do. The other lines go, and the tables stay until it is put right. The same holds while a file
  here is not the one the dataset has under that name.
- **Two lines that say something different under one id** are named by the pull that brings one of them, with the columns and the
  files. Both stay, and the later counts until the owner states it again. A correction made on another computer looks the same, so
  it is named too, but as what it may be. Where a line under the same id is what the table expects, as when a remark is taken back
  or a photo is read again, its contract says so (`sameIdAgain`), and it is named only when neither computer knew of the other's. Not covered: two computers
  that correct one bottle or wine by lines of their own ids. Then the later line counts, and nobody is told.
- **An older version** sends its lines, but neither tables nor settings, while the dataset holds a raw file of a kind, or a column,
  that it does not know. It says to update.
- **Tables of an older version, or made with less** than those in the dataset stay here: without the text model or some outside data, or
  without a table or column. `manifest.json` names what they were made with and the date of the code (`code_date`), which tells the
  older version, and what a newer one left out on purpose. A copy of the code without git brings the date in a file, `CODE_DATE`;
  where there is none, `sync --replace-tables` sends tables that lack something on purpose. The option also
  replaces those of a newer version, though never with tables that lack lines. The online server does so by itself when
  `WINE_REGISTRY_OWNS_TABLES` is `yes`, which is the way back to an older version of it.

### A question reads one build

Each build is a folder of its own under `.build/builds/`: the tables, the queries and the manifest. Which one is in use is one
small file (`builds.py`), and a build writes it last, once every rule holds. A question holds its build until it is answered, so it
never reads two. The build in use, the one before and any that a question still holds stay; the next build clears the rest away.
`wine-registry build --back` puts the one before in use again, until the next build.

`warehouse/` and `manifest.json` are second names of the same files, for the sync and for a program of an older version that is
still running. When such a program has built, or a lake came as a copy without `.build/`, the next question takes the tables it
finds there into a folder.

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
here. What counts as another version is what a build is made with, not the code that only asks (`warehouse.definitions`). Tables
that lack a column of this version's contracts are refused, not half read. Which bottles to drink now is worked out
for a year, when the tables are built; read in a later year, the answer says that too.

### After a change

A chat app gives up on a call after a while, and a call it gave up on reads as "not recorded". So a change is not kept waiting
for a build, nor for a dataset that is silent: its lines are appended and sent in one commit, the answer says `recorded`, and the
tables follow in a thread of their own (`renewal.py`).

- **Before a change** the lines of other computers are fetched, for eight seconds at the most. When that fails, the change is made
  from what is here and the answer says so. The next change does not wait for the same dataset again.
- **`recorded` stands for lines that are in the dataset**, or here when none is set. When they could not be sent within fifteen
  seconds the answer says `not_in_the_dataset_yet` instead, and they go along with the next try, a few minutes later.
- **Several changes in a row** lead to one build. The tables go to the dataset only on top of the lines they were made of; when
  another computer sent lines meanwhile, they are fetched and the tables worked out again.
- **A question asked in between** is answered at once from the last whole tables, and begins with a note that names the changes
  they lack ("Recorded, but not in this answer yet"). The note is worked out from the line files, so another program, or this one
  after a restart, says the same. `explain_bottle` knows a new bottle from its lines.
- **If the server ends in between**, the lines are safe and the tables are older than they are. The next question, on any computer
  that has the outside data, finishes the job.
- **The server never downloads the text model.** Where `wine-registry fetch` did not get it, tables in the dataset that hold the
  vectors of tasting text are kept, and only this computer uses its own.
- **The same bottle twice** within a quarter of an hour is added once: `add_bottle` looks for the first while it holds the lake's
  lock, by its wine and details, says so, and adds another when the person says that there is one more.

### Taking a change back

Every answer to a change has a `change_id`: the time of the first line it wrote. `take_back` finds all lines of that change, or of
the last one, and adds lines that state again what stood there before (`ingest/undo.py`). So a bottle added twice leaves, one drunk
by mistake is here again with its notes gone, and a corrected name has its old spelling. Nothing is deleted, and a change taken
back can be taken back itself. Where a later change rests on the one that is meant, the answer says how the bottle stands now and
writes nothing.

### What day it is

The lake's times are in UTC. A day is the owner's: `WINE_REGISTRY_TIME_ZONE`, else the clock of the computer that runs the server.
Nine in the evening in New York is the next day in UTC, so no date is cut out of a stored time: every one that an answer shows, or
that two events are compared by, comes from `settings.day_of`, and in the models from the macro `local`. `tests/test_days.py`
notices a new one that doesn't. The one time in the lake that isn't UTC is the one a camera wrote into its photo
(`captured_at_source` is `exif`): that is the owner's clock already. A day that somebody named is stored as the moment at which it
began for the computer that wrote it down, so the day of an order is told from `purchase_date`, which is the day itself. The tables
name some days too: made under another zone, they are not fresh.
A day to come is refused. A bottle cannot have been drunk before the day it was bought, by the purchase date as it was last stated.
Where nobody stated one, any earlier day is accepted.

## Contracts

`contracts/*.odcs.yaml` (Open Data Contract Standard 3.2.0), one per table, define columns, types, allowed values, limits, keys
and quality rules. They are used three ways, so nothing can drift:

1. `Lake.append` checks each line before it is written, and runs the table's own quality rules on it.
2. `codegen` has [covenant](https://github.com/jtouley/covenant) write the dbt base models, the column types dbt enforces, and
   one test per table that runs every rule. `make lint` and CI fail when a generated file is out of date, and when a contract
   says something else than at the merge base without the higher `version` that change needs.
3. Whoever reads a label answers in a schema built from `raw_bottle_photos.extracted_json`.

A build exports its tables only when every rule holds. When one breaks, the previous tables stay and the error names the rule
and the first rows that break it.

A line with a value that this version does not know, such as a kind of event that came later, was written by a newer version on
another computer. A change that reads such a line stops and says to update, before anything is misread or written on top. One
that does not need it, such as a tasting beside an unknown photo role, goes through. An answer of the server that comes from the
tables passes over the line. It says in one sentence that there is one, and names the bottle it is about.

Two lines can each be right and still contradict each other: a bottle marked as drunk on two computers, or peak years that cross
after one of them was corrected. That does not stop a build. The event that cannot have happened, or the weaker year, is left
out, and `mart_review_queue` names it and says how to correct it.

## How a bottle is found

`query_cellar` and `get_drink_now_queue` read what was asked in one way (`asked.py`). Case, accents, hyphens and apostrophes are
no difference, and small words between names are passed over. A colour is understood as one, and a place by any of its names,
with all that lies in it: other names are in `ontology/names_in_questions.yaml`, and which place holds which in
`ontology/regions_hierarchy.yaml`. A wine of which only the region is on record is in that region's country.

When nothing is found, the answer says what was searched and how many bottles there are, which part of the question found nothing,
the closest names, and how many bottles have, say, no country on record. So "you have none" is not said of a bottle that is only
spelled otherwise. A long list ends after 200 lines and says how much it left out.

## What a wine is like

`mart_wine_summaries` has one portrait for each wine on record, and `look_up_wine` makes the same for an outside wine it
found, with the same SQL: `queries` in `covenant.yaml` names what dbt ran for the `int_portrait_*` models, and `portrait.py`
asks that with the found wine. The app takes that SQL from `.build/query/`: a build here writes it there, and where none
has, `warehouse.own_queries` runs those models alone over no lines, which takes some 20 s and 300 MB in each of two processes.
No review is quoted and no model asked: `mart_review_words` holds for each
stored review which axes it moves and which words of `ontology/tasting_taxonomy.yaml` it has, and the portrait counts them.
Scores and prices are left out.

- **Two parts that never mix.** What the wine is like rests on one level, said with it: this very wine in this year, else
  other makers' wines of its grape at its appellation (`typical_of_its_kind`). `sets_it_apart` is a report about other years: the words that reviews of
  the wine say clearly more often than the kind does; where nothing is stored of the wine, the maker's other wines there.
- **Why so.** On held-out reviews, other years or the maker's other wines alone agreed less than the kind did. But words
  that set them apart came back in the year held out more often than the kind says them
  (`scripts/measure_portrait.py`, with and without `--apart`). The kind agrees only a little better than all reviews of
  the grape and colour.
- A wine with no reviews at all has its clearly high or low axes, said as typical of its grape or place.
- **Typical means often said.** An end of an axis needs a third of all reviews and two thirds of those that speak of it,
  another word a tenth and two reviews (`said`, `disagree` in `config/search.yaml`; estimates).
- **A match describes only when it is safe:** of the maker's own colour and spelled as the same house, a premier or grand cru never for the village wine, and a name of maker and place alone only with the
  one stated grape, or when all the maker's wines there agree.
- An answer carries portraits only when a few wines are shown.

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
  Nothing calls it yet: the SQL condition of `query_cellar` still has a check of its own.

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

### When more is said of a wine they drank

What is said now goes to the time on record (`ingest/occasions.py`). The label decides which wine that is, not the picture: an app
that sends a photo on makes another file of it. It holds for a photo, for `add_past_wines` and for `log_drunk_elsewhere`.

| On record for the wine | Said now | What follows |
|---|---|---|
| one time | nothing new | Nothing is noted, and the answer says what is on record (`already_drunk`, `already_gone`) |
| one time | a word, a score or a day that was not known | It is added there. Words come after those that are there |
| one time | another score | Asked: it is written there with the answer, or is of another time (`new`) |
| one time, in a restaurant or at friends' | nothing new, and no day | Asked: it can have been poured on another evening too |
| any | that they had it again (`again`), another day, another place, or one they are drinking now | Another time is noted |
| several that can be meant | anything, also words that one of them has | Asked, with the latest first (`tastings` in `open_labels`), before anything is written |
| one time, and a bottle is here | anything | Asked, with both: the time with its day, the bottle with its place |

The answer to such a question is a `note_id`, a `bottle_id` or `new`. A bottle that is still here stays as it is unless it is the
answer. One that was given away was not drunk by them, so words about the wine are of another bottle.

When it is in doubt, no word is lost and no day is moved: it is asked, or noted as another time.

- **A day** that is on record stays. One that nobody had said can be added later, but not a day after the tasting was first noted:
  what was written down in June was not drunk in October, so that is another time.
- **Words** are on record already when each remark of them is there as a remark of its own. "Flat" is not in "Not flat".
- **An evening** does not end at midnight. What they are drinking now is of the tasting that began some hours ago
  (`one_evening_hours` in `config/extraction.yaml`).
- **The same call twice** is one that comes again within minutes (`occasions` there). Later, the same words with `again` or `new` are of
  another time: a wine can be as good as it was. This holds for a label that was read in the chat, without its photo, too.
- **By hand**, a wine that may be one on record, such as one without its year, is asked about before anything is written.
- **The server** takes no words with a photo. Its answer says so in `what_they_said`, and gives the `wine_id` for a tool that does.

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
- **The same said twice** adds nothing. When as many bottles are on record already, for that day or where one of the two has no
  day, the answer asks whether it is about those, however many deliveries they came in, and says how many are still to come. That
  it is about more is said with the number on record (`besides`), so a call that is sent again counts too few and is asked about,
  not added. An order works alike. What is on record of an order that all came is meant only on the day it was written down.
- **Told first:** each step has a `dry_run`, which returns the same answer with nothing written. `take_back` has `confirmed`.
- **In a chat** `add_order` and `update_order` try a step that way first, to find what is open, then write it and say in words
  what was saved (`order_words.py`).
  `get_orders` tells what is on order, and what the bottles still to come cost, when asked. `update_bottle` puts a whole case away
  at once. `query_cellar` and `look_up_wine` name what is on order beside what is here, so that nobody buys it again.
- **An order that is late** is in the review queue, one line for the order, once the day, month or year by which it was said to come
  has passed. Of an order without such a day nobody is reminded.
- **On order is not owned.** Such a bottle is in `mart_on_order` and in no count, drinking queue or palate, and nobody is asked
  for its place, photo, price or year. The audit names what is on order beside its totals. It cannot be opened, placed or
  photographed. Recommendations and similar wines take it for bought, so they do not offer it again, and in a shop the answer
  says that it is on order. A cancelled bottle and one that came broken are only in the history (`fct_cellar_inventory`): nobody
  had them before.
- **A label of a wine that is on order** asks whether it is one of those, instead of adding a bottle.
- **What was wrong** is taken back step by step (`take_back`), by writing the event again as one that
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
- **What was entered by mistake** is taken back with a line of its own, and brought back the same way: `take_back_bottle` and `bring_back_bottle`, `take_back_tasting` and `bring_back_tasting`. A bottle leaves every table with its
  events and tastings, and its wine too if nothing else is known of it. Its photo stays stored, and adds no bottle until the person
  says that there is one after all. When another computer wrote that the bottle was drunk after it was taken back, the queue asks.
- **A day that is remembered later** is added with `log_tasting` and the status the bottle has.
- **A faulty bottle** is gone like one that was drunk: `corked`, `flawed_premox` (oxidised) or `flawed_other`, with the person's
  words in the note. What it was like says nothing about the wine, so neither the palate nor a likeness takes it (`is_faulty`), and
  a remark on it is no dislike. What was said of it on an earlier day, before anybody found a fault, still counts
  (`int_faulty_bottles`): the wine was good on the first evening, and only the rest turned. "I drank it", and later "it was corked":
  the entry of that bottle is changed (`log_tasting` with `instead`), with the day it has, and no other one is touched.
- **A drink that is not wine** gets no wine record and no bottle. What its label says stays with the photo.
- **A seed file** is checked as a whole before a line is written. An entry's ids follow from its key, so a run that was cut off is
  completed by the next.

## What the person says about wine

`taste/`. Nobody is asked for a score. The person talks about wine, and what they say is kept in two parts:

- **The remark** is their own words, what they were about, and on what occasion. A wine that is on no record keeps the name they
  gave it. Words that hold no feeling about wine are not kept, and what they own, buy or leave in the glass is no opinion.
- **The reading** is made by the assistant they talk to, with the instructions in `config/taste_prompt.md`. It has one line per
  aspect: an axis, a tasting word, a grape, a place, a style, an occasion, a dish or the wine as a whole; the feeling about it;
  and the words it rests on. A comparison ("not as crisp as the other one") names the other wine. What the ontology has no term
  for is kept as `other`, and counts for nothing. So does, for now, a kind of wine that takes several of these together, "whites from
  Tuscany": it is one liking in their words, and says nothing about white wine or about Tuscany.

A reading is checked before anything is written; what fails is refused with the reason, and the assistant sends it again. Its quote
has to stand in the words, and so does what they called a dish, an occasion or another wine: of a name the reader filled in, only
their part is kept. A tasting word or a style that is not in the quote is marked `likely`. Where they speak of a corked bottle, what
they disliked is refused until the reader says that the cork was not why.

A grape or a place counts when its name stands in the words, or a short form from the list in `ontology/taste_words.yaml` ("cab"). A
transcript mishears names, and some ordinary words are as close to a name as a misheard one, so one that is only like the words
(`taste/names.py`) needs settling. A plain slip, "shardonay", the assistant settles itself (`understood`). Where the word could mean
something else, the name is kept as `to_confirm` and counts for nothing: the assistant asks "Did you mean Barolo?" and sends the same
words again with what they answered (`confirmed`).

The check can't tell whether a feeling was read rightly, and now and then one is read in that nobody had. So the person gets one
line that says all that was noted: about which wine, whose taste, a wish or an opinion, how strong. They can take it back. How often
readings and names come out right is measured in `evals/taste`.

A remark and its reading are checked together and then written, and a call that is sent again adds what is missing. A correction is a
new line with a time after the line it corrects, also when that came from a computer whose clock was ahead. What
they said last counts, whichever computer noted it: of all that goes back to the same first words one remark counts, the latest, and
taken back is also what another computer had noted in the same words before. Somebody else's words never count instead of the
person's own.

A tasting word keeps its own term. What it says about the seven axes is this project's estimate (`ontology/taste_words.yaml` and
the taxonomy), so "crisp" is not kept as "high acidity".

A later remark can give another reason for the same wine without taking the earlier one back (`corrects`): both stand, and for that
wine the later reason counts, also when one of the two is put in other words afterwards. When the person passes on what somebody else wrote of their taste, another assistant say, each
statement is a remark with `said_by`. It is theirs only after their yes (`vouch`), and it never replaces or corrects their own words.
Every line repeats the whole remark, with the days it was said, confirmed and taken back, so that a history can be told from it.

`fct_taste_aspects` has the aspects of all remarks that stand, one row each, with the words, the wines and wineries they are about,
and whose words they are. A new conversation starts from it. It weighs nothing. What was said of a faulty bottle is marked
(`is_faulty`): it is kept, and counts for nothing.

Two tools of the server do this. `note_taste` is called twice: the first call has the words and brings back how to read them and
which wines on record may be meant, the second has the reading and is saved at once. The `taste.note_without_asking` of an older
`profile.yaml` is left out when the settings are read. `what_they_said` reads the remarks back. When they changed their mind
or put something otherwise (`replaces`), only the later words count, and what they said first is still told with its day
(`said_before`). Taking one back is `take_back` with its `remark_id`.

A sentence is one record. `log_tasting_event` is for what happened to a bottle, so its note leaves out a sentence that a remark on that
wine has word for word and from the same day, and a remark that is taken back takes that sentence out of the notes as well. Where an
older note and a remark say the same, `what_they_said` shows the remark. Only whole sentences are compared, and when in doubt both stay:
"Great." is not in "Not great, sorry".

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

## What the assistant reads on the web

A server cannot search the web, only ask for it. The assistant searches with its own tools and brings back what it read
(`save_web_pages`, `ingest/web.py`), and this code opens no page itself. They are saved at once, and the answer names each page.

- **A page is kept for one wine**: by its `wine_id` when it is on record, else by its name, so that a wine to buy can have one.
- **Only a page that was read counts**, and only when it speaks of this wine and year, also after the year was put right. The extract
  of a search result and an AI's summary are kept apart and settle nothing. Each line has the address, the day, the year the page
  speaks of and the few words it rests on. Who could not open the page, a PDF for example, has no such words, and is told to say so.
- **A page read again adds to what was read there before.** Every reading is a line of its own, and the table picks the words: the last
  ones from the page itself, whatever came after them. A page that turns out to be about something else is brought again with that,
  and `take_back` undoes the last call as it does any other change.
- **A page counts only as long as it speaks of this producer's wine.** When the owner or a label names another one later, nothing of
  the page is used any more, and `mart_review_queue` says so. While nobody has named one, two pages that name two producers cannot
  both be right, and neither counts. Two names are taken for one producer when they share a word that isn't common to many.
  The same goes for a page that gives another place or another colour than the owner or the label (`int_page_fit`): a house can have a
  red and a white of one name. A place inside the one on record, or around it, is no other place.
- **How a wine tastes** is kept in the page's exact words (`taste_words`), never summed up and never a comparison with another wine.
  `mart_wine_descriptions` has them with the page and its publisher, so that a wine that is described as crisp can go before one
  nobody described. `ontology.text_axes` reads the words, without counting a bare mention of the acidity: on a page, saying
  nothing is better than a guess. In the stored reviews such a mention is mostly praise, and counts. A seller praises what he
  sells, so the answer names who says it.
- **A page gives no price**, and no year to a bottle: a shop often shows another vintage.
- **A drinking window** that somebody published goes before the one computed here, and after the owner's years (below).
- **Producer, place, colour, grapes with their shares, and alcohol** are taken from pages where neither the owner nor the label gives them.
  The producer's own page goes before all others, and pages that contradict each other give nothing: the queue names them. It
  also names a page that contradicts the owner or the label, whose word stands.
- **Grapes change with the year.** So a page of the wine's own year goes before one that names none, whoever wrote it, and alcohol and
  shares count only from a page of that year, or for a wine that has no year. Shares go to the grapes of their own page: to those of
  another page only when it names the same ones, and to those on record only when the largest is among them. They add no grape.
- **`facts_from_the_web`** names the page of each such fact in the list of bottles, the drink-now queue, the choice for a dish and the
  explanation of a bottle.
- **What is still missing** is asked of the assistant: `look_up_wine` and `explain_bottle` name the facts a page may have
  (`looked_up` in `config/web_facts.yaml`), with the words to search for. These are the wine's name and year alone.
- **The other facts** (region, sweetness, serving temperature) are kept in the same lines. No table uses them yet.

## From a label to a drinking window

1. **Statements are merged.** For each field the strongest source wins (owner, seed file, label, order, Open Food Facts), then the latest.
   What none of them but Open Food Facts states is taken from a page that was read, if one gives it (`int_wine_facts`).
2. **The appellation is resolved** by exact match on a normalised name, including the vineyard. There is no fuzzy matching: a name
   the ontology does not know goes to `mart_review_queue`, and the bottle stays visible in the cellar.
3. **The colour** is what was stated, else what the label says in words, else the only colour the appellation makes, else that on a page,
   else that of the grapes, when they share one and the appellation makes such a wine. `colour_basis` says which. Whether a wine is
   sparkling is read the same way, but never from the grape. A wine whose colour stays unknown gets no style and no window, and the queue asks for the colour.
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
   - **Of several stated grapes** the largest gives the years and the structure. A share counts when it is more than any grape
     without one can have; else the grapes stay in the order of the statement that counts, also when a label adds shares to what
     the owner said. `window_note` says whose years they are where that isn't plain: the grape is less than half of the wine
     (`main_grape_from` in `ontology/grapes.yaml`), wasn't named first, or has its equal, or the main grape isn't known or has
     no years on file.
   - **A stated grape the ontology does not know** is never replaced by those of the place.
   - What is asked about a wine is worked out once, in `int_wine_gaps`: the grape only where it would help, and before the curve or
     the peak year it may bring. The bottle stays in every list, and is served at the usual temperature of its colour
     (`serve_temp_basis`).
5. **The window** is what critics, shops or the producer published for this wine and vintage, on pages that were read. Several are
   put side by side, never averaged: from the earliest first year to the latest last one, with the years they share as the peak,
   and each is named with its page. When two share no year, none is used and `mart_review_queue` names them. Without any it is the
   vintage plus the curve, moved by the vintage chart, which may also have a note that moves nothing. An owner's peak years
   override both, with the computed ones kept beside them.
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
  it. A "not" counts wherever it stands ("I wouldn't want a red", "red is out"); `recs/refusals.py` tells for every engine whether a wish
  is wanted, refused or left open, and when the words don't say it for sure, the answer is a question and no wine. Two dishes get one wine that does for both, or one for each. What the person says they like, and whether a bottle is at its peak,
  decides between bottles that suit about equally. One whose window has ended is not counted on. One whose taste is not on record, as when
  its grape is not known, is judged by the average of the outside wines of its colour and place (`recs/likely.py`), and the answer says so.
  A close spelling is read as the food it is near, and said; a word that stays unknown is asked about when nothing else named could be
  what the dish is about, so that no wine is picked for the garlic. Whose dish it is, or where it comes from, is no ingredient.
  The tool is `pair_with_food` (`recs/to_open.py`): at most three bottles. They are ordered one step after the other
  (`recs/steps.py`): what suits the food, in the words of the answer, then their taste, then what is running out; a wine that is not all
  they ask of it now comes after those that are, with a dish after those that suit it as well. Their taste is
  what they said (`recs/said.py`, from `fct_taste_aspects`); a wine they didn't like is not offered, but
  what they ask for now goes before an older dislike of that colour, grape or place, which is then a doubt. An opened bottle is
  offered, here and by `get_drink_now_queue`, for the days its kind keeps (`open_bottle` in `config/recommendations.yaml`), and not
  at all when nobody said since when; both say which bottles that left out.
- **What to drink now** (`recs/reminders.py`) has three groups: the best right now, those that might be over already, and those of
  which nobody knows. Each bottle comes with how long to chill or warm it, an estimate; with none when a temperature is not known.
- **Similar wines** (`recs/similar.py`) adds two likenesses, half each: the seven structure axes, and the embedding of tasting text,
  which is the wine's review and the words typical of its place and grape. The scan is exact; an approximate index would save nothing
  at this size. A list keeps to the colour of the wine asked about, to still or sparkling and to dry or sweet, unless told otherwise,
  and repeats every limit. A wine whose name says another colour than the outside data is not listed under a colour, nor is one under
  "dry" that is made sweet as well and doesn't say which. A place or a grape in the words is where the search starts, and the region of that place is where it looks.
  Kinds of wine that the ontology describes alike come beside it; they are no bottles. Only a taste put in words needs the text model;
  without it, the words are looked for as they are, and the answer says so.
- **Search** (`search.py`) finds a wine by the words a person types or a label shows, among the outside wines and all that were
  ever in the cellar. `mart_wine_names` holds each outside wine once, with the years and sources of all its rows, and
  `mart_wine_words` says which wines have a word. A word is worth more the fewer houses use it. A wine is given as found only when
  no word that names something is left over and neither the colour nor the grape contradicts it. Each says how sure it is: the
  same wine and year, the same wine in other years, or only alike, with what to ask the person first. "Bin 7" is not "Bin 9",
  "Grenache" no "Grenache Blanc", and the house alone names no wine: such answers are only alike. The nearest other wines are
  named as what they are, with the reason, and without their facts. It reads the finished tables through the connection it is
  given, and nothing else; on a computer that has built none, the first search fetches about 46 MB from the dataset. The tool is
  `look_up_wine`. `scripts/measure_search.py` measures it, on questions made up by `scripts/search_questions.py`.
- **Shelf** (`recs/shelf.py`) takes readings of photos or a typed list. What the person says they like (`recs/liking.py`: makers, places,
  grapes, taste, a colour, a highest price, and what they liked less) decides which wines to take; a wine from a place they named goes
  before one that only tastes like it. When they want no red, or only white, a wine that may be of another colour, since nobody knows
  it, gets no verdict, unless something else speaks against it: it stands apart, with the advice to look at the label. A tag is only
  compared with prices of the
  same wine, or of its maker's other wines of the same
  place, level and colour, and only when there are several that are about the same. Otherwise there is no fair price: it says so, and what
  wines of the place mostly cost, which decides nothing, since the maker may be why this one is dearer. The answer has the best few, the ones that are at home already, the ones to skip, and a count of the rest. When nothing is known of their
  taste, it has the one question to ask first.
- **Shops near a place** (`recs/shops.py`) finds a town with its state, or a ZIP code, among the addresses of the shops in
  `dim_wine_shops`; one that is unknown or could be two is asked about. It knows shops, not their stock, which is always `unknown`. The
  assistant looks that up on the web, with search words from here: the shop, its town and the kind of wine, by the ontology's names of
  colours, places and grapes. A year, a price or anything else the person said stays out of them, and so does a maker, but for the place in
  a maker's name. Whether they bought there before goes by the shop's name in their records: only the same name that no other shop in the
  country can have is a yes, and one that is like it can be asked about (`evals/shops`). A shop they name comes first: the one of that
  name in the town they said is taken for it, a like name, another town or several of a chain are asked about by their streets, and when
  none fits the answer has no shops, so that no other is put in its place. Where nobody states that a shop is open
  (`is_open_stated`), the answer says to call first. While no listing is stored there are no shops in the answer, but the search words
  are. The tool is `find_wine_shops`. "Near me" is no place: neither the server nor the assistant takes one from the request, the
  account or an earlier purchase. The person is asked.
- **Palate** (`mart_palate`) is the weighted mean of the wines scored well, or of everything bought. No engine uses it.

## Online

`online.py` serves the same tools over HTTP, for any app that speaks MCP. `space/` is its image, [ONLINE.md](ONLINE.md) says what
the owner clicks.

- **One person.** The owner signs in with Hugging Face. The account's fixed id is compared then, and with the connection of an app
  at every request. Hugging Face's token answers that one question and is not kept.
- **Any app, by one click of the owner** (`sign_in.py`). An app needs nothing but the address: it names itself by a document that it
  publishes, or registers itself, as the MCP specification says. Neither gives it anything. The owner sees a page with the name of the
  app, the whole address that the access goes to, a warning when that is new, and the choice between reading and saving. No answer
  sends the browser on to an app without that click. An answer goes to an https address, to the owner's own device, or by a link that
  belongs to one app (a name with a dot, or one in `config/online.yaml`): any other link could open an address that the page does
  not show.
- **Nothing for strangers.** Before the owner has signed in, the server keeps nothing for a caller and looks nothing up: a registration
  is signed and handed back, and a sign-in that is under way is a signed cookie. So a stranger can neither fill its disk nor make it
  fetch an address.
- **Tokens** (`connections.py`) are random and good for an hour, their renewals are used once, except by an app that has a secret.
  Only their hashes are kept, in one small file for each app. The owner can make one by hand for a script, with an end date.
- **What an app may do** is looked up at every request, so a change on the owner's page counts at once. `config/online.yaml` names
  the tools that are online. None takes the path of a file.
- **No key leaves.** The key of the dataset is a secret of the Space. No other process can read the server's memory or environment,
  also of the same user, and the programs it starts get no key.
- **Nothing lives there.** The disk is empty at every start. Questions read the finished tables of the dataset, and a change is
  `recorded` once the dataset has it; until then the answer says that it is not saved. Tables that a stopped server left behind the
  lines are worked out after the next start. Only the connections outlast a restart, in a storage bucket, without which the server
  does not start.
- **No sessions.** Every request stands alone, so a chat goes on after a restart. The price: an app of the protocol before 2026-07-28
  gets no question from the server. What limits how much is saved in a short time (Safety, below) is in memory, and so begins anew
  with the server.
- **Limits** (`config/online.yaml`) on the size of a request, on how long a stranger's may take, and on open connections. One photo is
  opened at a time, and its number of pixels is read before it is opened.

## Safety

- A tool that writes saves in one call. Lines are only added, `take_back` undoes what one call saved, or several, and is an
  entry itself. The answer names what was saved, so that a wrong save does not stay unseen. The writing tools stay marked as not
  read-only, so that an app can go on asking before it calls one.
- The server cannot tell who the words came from: `came_from` is the assistant's word, and a call without it counts as the
  person's. What was read on a label or found is recorded as `extraction`, only states what nobody has and never goes before
  the owner's word. `update_bottle` takes no place, price, merchant or day from it (`ingest/quiet.py`); `add_bottle` and the
  photo tool take those four as the person's own word, and their descriptions say that they come only from the person. Order
  fields have no place for an address or payment, and photos of papers are refused. Free text is not searched for them.
- One program saves only so much in a short time, over all writing tools together (`saving` in `config/extraction.yaml`),
  counting what was written; taking back is counted by itself. A call that may be the same one sent again saves nothing twice:
  by what is on record (a tasting note also after a restart), or, for web pages, a bill, `take_back` and a `one_more` of an
  older list of tools, by the call itself while nothing else was saved in between. That and the limit are held in memory.
- A `take_back` without an id never brings back what was taken back: that takes its `change_id`. A confirmation of somebody
  else's remark is taken back to unconfirmed; a remark that was taken back is noted again, not brought back.
- A tool's description and its answers carry the rules that matter, since some apps do not pass the server's instructions on.
- SQL that someone typed never runs in the server. `query_cellar`'s condition goes the way of a typed SELECT
  (`upstream.select`, above), over a copy of the cellar table and nothing else.
- A photo is kept byte for byte, and so with the place where it was taken, if the camera wrote that into it. A sync sends it like
  that to the owner's private dataset, and nowhere else.
- The copy given to whoever reads a photo is made anew from the pixels: smaller, and without location or any other metadata. It
  goes to the assistant in the chat, and to the Anthropic API only with `--read-with-api`. The API may keep it for up to 30 days,
  which the configured model requires, and longer when it is flagged as a breach of the usage policy.
- A barcode read from a label is looked up at Open Food Facts. Only the number is sent.
- Text read from labels, sites and reviews is passed on as data, with a note that says so.
