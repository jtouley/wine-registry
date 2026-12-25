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
    open[Open datasets, stored Vivino answers] --> raw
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
| `raw/bottle_events/` | Acquired, moved, corrected, opened, consumed, gifted, faulty |
| `raw/tasting_notes/` | Scores and notes |
| `raw/storage_units/` | What the owner calls each place where bottles are kept, and how cold it is there |
| `raw/taste_remarks/` | What the person said about wine, word for word |
| `raw/taste_readings/` | How a remark was read: the aspects of wine it speaks of, and the feeling about each |
| `raw/bottle_origins/` | How bottles came: subscription, gift, to try, chosen, bought again |
| `raw/vivino/` | Vivino answers, as received |
| `raw/external_snapshots/` | Pinned open datasets |
| `warehouse/`, `manifest.json` | The tables, rebuilt from the above, and their checksums |

Two processes can write at once, because each write is a new file. Changes to the cellar and paid Vivino calls take turns all the
same, since what they write follows from what they found: on one computer, with a lock file in `.build/`.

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
here. What counts as another version is what a build is made with, not the code that only asks (`warehouse.definitions`). Tables
that lack a column of this version's contracts are refused, not half read. Which bottles to drink now is worked out
for a year, when the tables are built; read in a later year, the answer says that too.

### After a change

A chat app gives up on a call after a while, and a call it gave up on reads as "not recorded". So a change is not kept waiting
for a build: its lines are appended and sent in one commit, the answer says `recorded`, and the tables follow in a thread of their
own (`renewal.py`). When the lines could not be sent the answer says `not_in_the_dataset_yet` instead, and they go along with the
next try, a few minutes later.

- Several changes in a row lead to one build. The tables go to the dataset only on top of the lines they were made of; when
  another computer sent lines meanwhile, they are fetched and the tables worked out again.
- The first question asked in between waits up to five seconds. It and the ones after it are answered from the last whole tables,
  and begin with a note that names the change they lack.
- If the server ends in between, the lines are safe and the tables are older than they are. The next question, on any computer
  that has the outside data, finishes the job.
- The same call twice within a quarter of an hour adds one bottle: `add_bottle` finds the first by its wine and details, says so,
  and adds another when the person says that there are two.

## Contracts

`contracts/*.odcs.yaml` (Open Data Contract Standard 3.2.0), one per table, define columns, types, allowed values, limits, keys
and quality rules. They are used three ways, so nothing can drift:

1. `Lake.append` checks each line before it is written, and runs the table's own quality rules on it.
2. `codegen` writes the dbt base models, the column types dbt enforces, and one test per table that runs every rule. CI fails
   when a generated file is out of date.
3. Whoever reads a label answers in a schema built from `raw_bottle_photos.extracted_json`.

A build exports its tables only when every rule holds. When one breaks, the previous tables stay and the error names the rule
and the first rows that break it.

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
  done. The same call sent twice, as a client may do when no answer came, asks instead of adding the bottle again.
- **A dry run** gives the same answer with nothing written and nothing looked up, for the question before the change.

## Which wine, which bottle

- **One wine** has one producer, cuvée, appellation, classification and vintage, but for spelling, and no colour, sweetness,
  sparkling or grapes that two statements give differently. What only one of them states is no difference. Its `wine_id` is made
  of the names and the vintage, and where that is taken, of what sets the wine apart.
- **A label of a bottle that may be here** adds nothing. The answer lists it in `open_labels` with those bottles, and the person
  says which it is, or that it is another one (`answers`, by the number of the label). To ask costs an answer; not to ask, a
  bottle that does not exist. So a missing vintage or appellation, or a name spelled a little otherwise, is asked about too.
- **A photo fills in** what the record lacks. Where the two differ the record stays, and the answer says so.
- **Place, price, shop and date** said with a photo hold for the bottles it adds. For a label that is asked about they are kept
  with the photo (`bottle_details`) until it is answered. What they would change of a bottle that is here comes back in
  `changes_to_confirm`, and is written only by `update_bottle`.
- **A drink that is not wine** gets no wine record and no bottle. What its label says stays with the photo.
- **A seed file** is checked as a whole before a line is written. An entry's ids follow from its key, so a run that was cut off is
  completed by the next.

## What the person says about wine

`taste/`. Nobody is asked for a score. The person talks about wine, and what they say is kept in two parts:

- **The remark** is their own words, what they were about, and on what occasion. A wine that is on no record keeps the name they
  gave it. Words that hold no feeling about wine are not kept.
- **The reading** is made by the assistant they talk to, with the instructions in `config/taste_prompt.md`. It has one line per
  aspect: an axis, a tasting word, a grape, a place, a style, an occasion, a dish or the wine as a whole; the feeling about it;
  and the words it rests on. A comparison ("not as crisp as the other one") names the other wine. What the ontology has no term
  for is kept as `other`, and counts for nothing.

A reading is checked before anything is written; what fails is refused with the reason, and the assistant sends it again. Its quote
has to stand in the words, and so does what they called a dish, an occasion or another wine: of a name the reader filled in, only
their part is kept. A tasting word or a style that is not in the quote is marked `likely`. Where they speak of a corked bottle, what
they disliked is refused until the reader says that the cork was not why.

A grape or a place counts when its name stands in the words, or a short form from the list in `ontology/taste_words.yaml` ("cab"). A
transcript mishears names, and some ordinary words are as close to a name as a misheard one, so one that is only like the words
(`taste/names.py`) is kept as `to_confirm` and counts for nothing: the answer asks "Did you mean Barolo?", and `confirm` takes what
they say.

The check can't tell whether a feeling was read rightly, and now and then one is read in that nobody had. So the person gets one
line that says all that was noted: about which wine, whose taste, a wish or an opinion, how strong. They can take it back. How often
readings and names come out right is measured in `evals/taste`.

A remark and its reading are checked together and then written, and a call that is sent again adds what is missing. A correction is a
new line with a time after the line it corrects, also when that came from a computer whose clock was ahead. When two computers noted
the same remark, or replaced the same one, the later line counts, once.

A tasting word keeps its own term. What it says about the seven axes is this project's estimate (`ontology/taste_words.yaml` and
the taxonomy), so "crisp" is not kept as "high acidity".

How a bottle came is kept as said, for a bottle, a wine or a winery, can be taken back, and is never worked out from the number of
bottles. None of this changes the cellar.

## From a label to a drinking window

1. **Statements are merged.** For each field the strongest source wins (owner, seed file, label, Open Food Facts), then the latest.
2. **The appellation is resolved** by exact match on a normalised name, including the vineyard. There is no fuzzy matching: a name
   the ontology does not know goes to `mart_review_queue`, and the bottle stays visible in the cellar.
3. **The colour** is what was stated, else what the label says in words, else the only colour the appellation makes, else that of the
   grapes, when they share one and the appellation makes such a wine. `colour_basis` says which. Whether a wine is sparkling is read the same way,
   but never from the grape. A wine whose colour stays unknown gets no style and no window, and the queue asks for the colour.
4. **Traits are filled in** where nobody stated them: soil and usual grapes from the appellation; structure, serving and ageing
   curve from the appellation's style, else the grape's. `structure_basis`, `grapes_basis` and `window_source` say which. A style is
   for one colour, and still or sparkling: a sparkling wine never gets a still wine's.
5. **The window** is the vintage plus the curve, moved by the vintage chart. An owner's peak years override it, with the computed
   ones kept beside them.
6. **Status** is worked out for a day: HOLD, EARLY_WINDOW, PEAK, DRINK_SOON, PAST_PEAK. A bottle that stood on a warm shop shelf is
   DRINK_SOON, unless its window has ended: then it is PAST_PEAK like any other.

The tables are rebuilt when a line was added, a setting changed or the day is new.

## Engines

- **Pairing** (`recs/pairing.py`) reads a dish with the word list in `ontology/food_pairing_rules.yaml` and scores every bottle with the
  rules beside it. No model is involved, so the same question gets the same answer, with its reasons.
- **Similar wines** (`recs/similar.py`) adds two cosines, half each: the seven structure axes, and the embedding of tasting text.
  The scan is exact; an approximate index would save nothing at this size.
- **Shelf** (`recs/shelf.py`) reads the labels, compares each with the palate profile, and its price with what the wine or its
  appellation usually costs.
- **Palate** (`mart_palate`) is the weighted mean of the wines scored well. Until there is one, it is the mean of everything bought,
  and answers say so.

## Online

`online.py` serves the same tools over HTTP, for any app that speaks MCP. `space/` is its image, [ONLINE.md](ONLINE.md) says what
the owner clicks.

- **One person.** The owner signs in with Hugging Face. The account's fixed id is compared then, and with the connection of an app
  at every request. Hugging Face's token answers that one question and is not kept.
- **Any app, by one click of the owner** (`sign_in.py`). An app needs nothing but the address: it names itself by a document that it
  publishes, or registers itself, as the MCP specification says. Neither gives it anything. The owner sees a page with the name of the
  app and the host that the access goes to, a warning when that is new, and the choice between reading and saving. No answer sends the
  browser on to an app without that click.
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
  `recorded` once the dataset has it. Only the connections outlast a restart, in a storage bucket.

## Safety

- A change is shown to the person first, with every field, and waits for a yes. An app that can show a question of the server
  gets one. For any other app the first call saves nothing: it returns what it would save and a value that is good for that alone,
  for 15 minutes, and a second call with the value saves. The server cannot check that the assistant asked in between.
- A tool's description and its answers carry the rules that matter, since some apps do not pass the server's instructions on.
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
