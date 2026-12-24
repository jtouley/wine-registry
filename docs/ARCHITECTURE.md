# Architecture

```mermaid
flowchart TD
    photo[Photo] --> ingest[ingest: hash, store, read the label]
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
| `raw/extractions/dt=<day>/` | One line per photo: hashes, role, what the model read, model and prompt version |
| `raw/wine_records/` | Statements about wines, and who made them |
| `raw/bottle_events/` | Acquired, moved, corrected, opened, consumed, gifted, faulty |
| `raw/tasting_notes/` | Scores and notes |
| `raw/vivino/` | Vivino answers, as received |
| `raw/external_snapshots/` | Pinned open datasets |
| `warehouse/`, `manifest.json` | The tables, rebuilt from the above |

Two processes can write at once, because each write is a new file. A sync only ever adds raw files to the dataset.

## Contracts

`contracts/*.odcs.yaml` (Open Data Contract Standard 3.2.0), one per table, define columns, types, allowed values, limits, keys
and quality rules. They are used three ways, so nothing can drift:

1. `contracts.complete_row` checks each line before it is written, as strictly as the build does afterwards: a line that gets
   in cannot be taken out again.
2. `codegen` writes the dbt base models, the column types dbt enforces, and one test per table that runs every rule. CI fails
   when a generated file is out of date.
3. The model that reads labels answers in a schema built from `raw_bottle_photos.extracted_json`.

A build exports its tables only when every rule holds. When one breaks, the previous tables stay and the error names the rule.

## From a label to a drinking window

1. **Statements are merged.** For each field the strongest source wins (owner, seed file, label, Open Food Facts), then the latest.
2. **The appellation is resolved** by exact match on a normalised name, including the vineyard. There is no fuzzy matching: a name
   the ontology does not know goes to `mart_review_queue`, and the bottle stays visible in the cellar.
3. **Traits are filled in** where nobody stated them: soil and authorised grapes from the appellation; structure, serving and ageing
   curve from the appellation's style, else the grape's. `structure_basis`, `grapes_basis` and `window_source` say which.
4. **The window** is the vintage plus the curve, moved by the vintage chart. An owner's peak years override it, with the computed
   ones kept beside them.
5. **Status** is worked out for a day: HOLD, EARLY_WINDOW, PEAK, DRINK_SOON, PAST_PEAK. A bottle that stood on a warm shop shelf is
   DRINK_SOON whatever its window says.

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

- Write tools ask the person first, in the client, with every field that will be written. A value too long to show whole is
  refused, and a yes counts only for the change that was shown. Once a change is recorded, a build or a sync that fails is a
  warning in the answer, not an error: an error would invite a second try, and a second record.
- Read tools change no record and send nothing, except `scan_wine_shelf`, which sends the photo to be read. After a change the
  first of them rebuilds the tables on this computer.
- `query_cellar`'s SQL condition runs in a separate in-memory database that holds one copy of the cellar table, with files, network
  and extensions switched off, and a time limit.
- Photos sent to the model are re-encoded without EXIF, so no location leaves the computer. The original stays in the lake.
- Text read from labels, sites and reviews is passed on as data, with a note that says so.
