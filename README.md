# wine-registry

[![CI](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml/badge.svg)](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/jtouley/wine-registry/badge)](https://scorecard.dev/viewer/?uri=github.com/jtouley/wine-registry)

Keeps your wine cellar on your own computer: what each bottle is, where it sits and when to drink it, worked out from what
you typed or from a photo of the label.

**Status:** a command line today, for one person. It records bottles, corrects them, reads labels and says what to drink
now. The [MCP](https://modelcontextprotocol.io) server that lets you ask through Claude, with food pairing, similar wines and
shop shelves, is [planned](#planned-ask-it-through-claude): the code for those answers is here, the server is not.

- **Your data stays yours.** Photos, prices and notes are plain files (JSONL, Parquet, images) on your computer and,
  if you want, in a private Hugging Face dataset. This repository holds only code, contracts and wine knowledge.
- **Nothing is overwritten.** Every photo, reading, event and note is added once and kept. The tables are rebuilt from
  them, so a fact read from a stored photo traces back to that photo and to the version of the prompt it was read with. Of a
  reading without a photo only the facts are kept.
- **It says what it doesn't know.** An unreadable vintage or an unknown appellation lands in a review list, not in a
  guess.

## Start

Needs [uv](https://docs.astral.sh/uv/), which fetches Python 3.13 itself when it is missing. On a Mac: macOS 15 or newer.

```sh
git clone https://github.com/jtouley/wine-registry && cd wine-registry
make setup
uv run wine-registry init                  # a lake in ./lake, on this computer only
uv run wine-registry fetch                 # open datasets, and the small model that compares tasting notes
cp seeds/example.yaml seeds/mine.yaml      # then write your own bottles in it; git ignores this file
uv run wine-registry seed --check seeds/mine.yaml    # shows what would be recorded, and what to look at
uv run wine-registry seed seeds/mine.yaml            # records it
uv run wine-registry build
uv run wine-registry drink-now
```

`drink-now` answers in JSON: what to open first (`queue`), what may be over (`past_their_window`), and the bottles whose
window nobody knows (`without_a_window`). `uv run wine-registry reminders` lists the bottles without a vintage, and what to
photograph.

The lake is `./lake`, or the folder `WINE_REGISTRY_LAKE` names. It holds all you ever recorded, so keep a copy: the private
dataset below, or a backup of the folder. Nothing here can bring it back.

### Correct a mistake

`uv run wine-registry correct <bottle_id> vintage=2022` changes any field of the seed file, and shows old and new before it
asks. `seed` prints each `bottle_id`, and so does `drink-now`. A change in the seed file itself does nothing once the bottles
are recorded. The correction is a new line that counts from then on; what was recorded before stays on record.

### Add photos

`ingest` stores a photo, for good since nothing is ever deleted. `--role` says what it shows and `--purpose` what the wine is
to you: `cellar` adds the bottles, and `drinking`, `elsewhere` and `past` are for wine you drank.

```sh
uv run wine-registry ingest label.jpg --role front_label --purpose cellar --reading reading.json
```

`reading.json` is what an assistant or you read on the label, for one photo. To have photos read instead, `--read-with-api`
asks the Claude API, which is paid for separately and never used unless you add that flag. It needs `ant auth login`
([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)) or `ANTHROPIC_API_KEY`. The API gets a
smaller copy without location or other metadata. It may keep that copy for up to 30 days, and longer if it is flagged as a
breach of the usage policy. A barcode read from a label is looked up at Open Food Facts, which gets the number only.

### Keep a private copy, or use another computer

`init --remote` and `sync` keep a private dataset on Hugging Face (`uv run hf auth login` first). They refuse to send to one
that is public; `sync --pull` warns you of it. Photos go there as they were taken, with the location if your camera stores one.

```sh
uv run wine-registry init --remote <you>/wine-registry-data --create
uv run wine-registry sync
```

After `fetch` the first sync is about 240 MB, since the open datasets go along; without them it is under 1 MB.

Another computer, or a cloud session that starts empty, can ask at once: it fetches the finished tables it needs, and builds
nothing. Get the rest too **before you add anything** there:

```sh
uv run wine-registry init --remote <you>/wine-registry-data
uv run wine-registry drink-now     # enough for a question
uv run wine-registry sync --pull   # before you add anything
```

A computer that lacks files of the dataset can still send its own. It replaces neither the tables nor the settings there, and
says so.

### Update

Run `git pull && make setup`, on every computer that shares the lake before any of them uses something new. An older
version cannot build a lake with, say, a bottle in a kind of storage unit it does not know. Its tables then stay as they were, and
nothing is lost.

## How far to trust it

- **Drinking windows and structure** (acidity, tannin and so on) are typical values for the appellation or grape unless the
  answer says they were stated for the wine: beside each year of a window stands whether it `is_estimate`, and
  `structure_basis` is then `stated`. The curves in `ontology/` are estimates to adjust, except where marked `# spec`.
- **Recommendations** search review corpora whose prices are years old. They say what is alike, not what is in stock.
- **Label reading** is an assistant's reading. It is told to leave out what it can't see, and you can correct it.
- **Counting bottles**: a label that may be of a bottle you have adds nothing until you say whether it is that one or another. Two
  labels in one group photo are two bottles.

Settings for your own taste (oak and alcohol limits, thresholds, room temperature) go in `lake/profile.yaml`, which overrides
`config/recommendations.yaml` and stays private.

## Planned: ask it through Claude

*None of this works yet. It is how the server will be used once it is in the repository.*

The assistant you talk to will read labels itself, with the subscription you have and no API key. You give it the path of a
photo: many chat apps do not pass a picture dropped into the chat on to a server like this one.

```sh
claude mcp add wine-registry -- uv run --directory "$PWD" wine-registry-mcp
```

For Claude Desktop, add the same command to `claude_desktop_config.json`:

```json
{"mcpServers": {"wine-registry": {"command": "uv", "args": ["run", "--directory", "/path/to/wine-registry", "wine-registry-mcp"]}}}
```

Tools that change something ask you first, showing every field. If your client can't ask, they refuse, unless you start
the server with `WINE_REGISTRY_MCP_WRITES=1`.

| Tool | What it does |
|---|---|
| `ingest_bottle_photo` | Takes what the assistant read on a photo, and records what you say it is: a bottle to keep, one you are drinking, one you had once, one you drank elsewhere |
| `update_bottle` | Places a bottle; corrects or fills in a detail |
| `log_tasting` | Opened, drunk, given away or faulty, with your score and note |
| `query_cellar` | Finds bottles by region, grape, fridge, drinking status or your own SQL condition |
| `get_drink_now_queue` | What to open first, and how to serve it |
| `pair_with_food` | Three bottles for a dish, with the reasons |
| `recommend_similar_wines` | Wines like one you own, or like a taste in words |
| `scan_wine_shelf` | Judges a shop shelf: BUY, PASS, OVERPRICED or UNSURE |
| `audit_cellar_health` | What is where, what is late, what is missing |

## Develop

Keep your own bottles out of commits: of your own files git ignores `lake/`, `data/`, every file in `seeds/` but the example,
and databases and Parquet files wherever they are. A list of your cellar saved elsewhere, or written into
`seeds/example.yaml`, would become public with a push.

`make hooks` once per clone installs the pre-commit hooks (the copy-paste check needs Node 18 or later). `make help` lists the
commands, and `uv run covenant lint` runs the code gates. [covenant](https://github.com/jtouley/covenant), the library the
owner's data projects share, writes the dbt files from `contracts/` and chooses the versions of dbt, DuckDB and the tools;
what it should do and does not is an issue there.

[CLAUDE.md](CLAUDE.md) has the rules a change is held to, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) the design, and
[docs/DATA_SOURCES.md](docs/DATA_SOURCES.md) the outside data and its licences.

Something wrong? Open an [issue](https://github.com/jtouley/wine-registry/issues), without your own bottles in it. For a
security problem, [SECURITY.md](SECURITY.md) says how to report it privately.

The code is [MIT](LICENSE). The datasets it downloads have their own terms, some of them non-commercial.
