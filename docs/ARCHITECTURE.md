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
| `raw/bottle_events/` | Acquired, moved, corrected, opened, consumed, gifted, faulty, entered by mistake; ordered, cancelled, arrived broken |
| `raw/tasting_notes/` | Scores and notes |
| `raw/vivino/` | Vivino answers, as received |
| `raw/external_snapshots/` | Pinned open datasets |
| `warehouse/`, `manifest.json` | The tables, rebuilt from the above |

Two processes can write at once, because each write is a new file. Changes to the cellar and paid Vivino calls take turns all the
same, since what they write follows from what they found: on one computer, with a lock file in `.build/`. A sync only ever adds
raw files to the dataset, and sends nothing but the files above and the owner's `profile.yaml`; it names what else it found. A
pull stops, with nothing changed, when a file here and the one of that name in the dataset differ.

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

`ingest_photos` takes several photos with one answer, and `add_past_wines` wines without a photo.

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
- **The same said twice** adds nothing: as many bottles, on the same day, are on record already. While more are on order, the
  answer asks whether these are more.
- **An order that is late** is in the review queue, one line for the order, once the day, month or year by which it was said to come
  has passed. Of an order without such a day nobody is reminded.
- **On order is not owned.** Such a bottle is in `mart_on_order` and in no count, drinking queue or palate, and nobody is asked for its
  place, photo, price or year. It cannot be opened, placed or photographed. Recommendations take it for bought, so they do not
  offer it again. A cancelled bottle and one that came broken are only in the history (`fct_cellar_inventory`).
- **A label of a wine that is on order** asks whether it is one of those, instead of adding a bottle.
- **What was wrong** is taken back step by step (`take_back`, after the person confirmed it), by writing the event again as one that
  states nothing. `correct_order` puts right the shop, the day or the costs.
- **Two computers** can disagree. An arrival counts before a cancellation, whatever the dates: somebody had the bottle in hand. The
  other event is left out, and `mart_review_queue` asks whether the bottle came.

## Which wine, which bottle

- **One wine** has one producer, cuvée, appellation, classification and vintage, but for spelling, and no colour, sweetness,
  sparkling or grapes that two statements give differently. What only one of them states is no difference. Its `wine_id` is made
  of the names and the vintage, and where that is taken, of what sets the wine apart.
- **A label of a bottle that may be here** adds nothing. The answer lists it in `open_labels` with those bottles, and the person
  says which it is, or that it is another one (`answers`, by the number of the label). To ask costs an answer; not to ask, a
  bottle that does not exist. So a missing vintage or appellation, or a name spelled a little otherwise, is asked about too.
- **The bottles in a question** come with what tells them apart: the name, the grapes, the colour, the unit and the slot. The
  likeliest is first, by vineyard, then grape, then the rest.
- **A label without a producer**, or with only his picture, adds nothing until the person names him (`producer`, for all labels
  that lack one, or `producer_by_label`). That is a statement of the owner, and the rest stays what the photo says. A label that
  names another producer is asked about.
- **A photo fills in** what the record lacks. Where the two differ the record stays, and the answer says so. When an earlier photo
  said it, the answer lists both in `read_otherwise`. If the new one is right, `correct_from_photo` records it, still as the word
  of a photo, under which what the owner stated stands. The old name goes on leading to the wine.
- **A label that states no year** is said to be one by the owner (`no_year_on_label`; `state_no_year` for several bottles). The
  vintage stays unknown, and nobody asks for it again. A number read there later is asked about, not recorded.
- **Place, price, shop and date** said with a photo hold for the bottles it adds. For a label that is asked about they are kept
  with the photo (`bottle_details`) until it is answered. What they would change of a bottle that is here comes back in
  `changes_to_confirm`, and is written only by `update_bottle`.
- **A bottle entered by mistake** is taken back with a line of its own (`take_back_bottle`, after the person confirmed it), and
  brought back the same way. It leaves every table with its events and tastings, and its wine too if nothing else is known of it. Its
  photo stays stored and leads nowhere, so the same label can be added again.
- **A drink that is not wine** gets no wine record and no bottle. What its label says stays with the photo.
- **A seed file** is checked as a whole before a line is written. An entry's ids follow from its key, so a run that was cut off is
  completed by the next.

## From a label to a drinking window

1. **Statements are merged.** For each field the strongest source wins (owner, seed file, label, order, Open Food Facts), then the latest.
2. **The appellation is resolved** by exact match on a normalised name, including the vineyard. There is no fuzzy matching: a name
   the ontology does not know goes to `mart_review_queue`, and the bottle stays visible in the cellar.
3. **The colour** is what was stated, else what the label says in words, else the only colour the appellation makes, else that of the
   grapes, when they share one and the appellation makes such a wine. `colour_basis` says which. Whether a wine is sparkling is read the same way,
   but never from the grape. A wine whose colour stays unknown gets no style and no window, and the queue asks for the colour.
4. **Traits are filled in** where nobody stated them: soil and authorised grapes from the appellation; structure, serving and ageing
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

## Safety

- Write tools ask the person first, in the client, with every field that will be written.
- `query_cellar`'s SQL condition runs in a separate in-memory database that holds one copy of the cellar table, with files, network
  and extensions switched off, and a time limit.
- A photo is kept byte for byte, and so with the place where it was taken, if the camera wrote that into it. A sync sends it like
  that to the owner's private dataset, and nowhere else.
- The copy given to whoever reads a photo is made anew from the pixels: smaller, and without location or any other metadata. It
  goes to the assistant in the chat, and to the Anthropic API only with `--read-with-api`. The API may keep it for up to 30 days,
  which the configured model requires, and longer when it is flagged as a breach of the usage policy.
- A barcode read from a label is looked up at Open Food Facts. Only the number is sent.
- Text read from labels, sites and reviews is passed on as data, with a note that says so.
