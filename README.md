# wine-registry

[![CI](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml/badge.svg)](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/jtouley/wine-registry/badge)](https://scorecard.dev/viewer/?uri=github.com/jtouley/wine-registry)

A wine cellar you can ask questions: photograph a label, and it knows what the bottle is, where it sits, when to
drink it, what to eat with it and what to buy next. It runs on your computer as an [MCP](https://modelcontextprotocol.io)
server, so you talk to it through Claude or any other MCP client.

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
uv run wine-registry init      # a lake in ./lake, on this computer only
uv run wine-registry fetch model                             # the small model that compares tasting notes
uv run wine-registry refresh winemag xwines eambrosia_pdo    # outside wines and place names, stored once in your lake
uv run wine-registry seed --check seeds/mine.yaml    # optional: bottles you have, in a file like seeds/example.yaml
uv run wine-registry seed seeds/mine.yaml            # the same, recorded
uv run wine-registry build
uv run wine-registry drink-now
```

`seed --check` shows the bottles as they would be recorded, and what to look at. Once they are recorded, a change in the file
changes nothing: `wine-registry correct <bottle_id> vintage=2022` does, with any field of the file. It shows old and new and
asks first, and adds a line that counts from then on: what was recorded before stays on record.

Labels are read by the assistant you talk to, with the subscription you have. No API key is needed. Give it the path of a photo
and the photo is stored with the bottle; the assistant gets a smaller copy, without location or other metadata. Many chat apps do
not pass a picture dropped into the chat on to a server like this one. The bottle is then recorded from what the assistant read,
without a photo, and you can add the file later. A barcode read from a label is looked up at Open Food Facts, which gets the
number only.

`wine-registry ingest` stores a photo, for good since nothing is ever deleted, and does no more until you say what the wine is to
you: with `--purpose cellar` the bottles it shows are added, and `drinking`, `elsewhere` and `past` are for wine you drank. A
reading you have goes with one photo, with `--reading reading.json`. To read many photos without an assistant, `--read-with-api`
asks the Claude API, which is paid for separately and never used unless you add that flag. It needs `ant auth login`
([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)) or `ANTHROPIC_API_KEY`. The API may keep the
copy it is sent for up to 30 days, and longer if it is flagged as a breach of the usage policy.

To keep a private copy on Hugging Face (`uv run hf auth login` first). It refuses a dataset that is not private. Photos go there as they
were taken, with the location if your camera stores one:

```sh
uv run wine-registry init --remote <you>/wine-registry-data --create
uv run wine-registry sync
```

With the open datasets the first sync is about 290 MB, without them under 1 MB.

Another computer, or a cloud session that starts empty, can ask at once: it fetches the finished tables it needs, and builds
nothing. Get the rest too **before you add anything** there:

```sh
uv run wine-registry init --remote <you>/wine-registry-data
uv run wine-registry drink-now     # enough for a question
uv run wine-registry sync --pull   # before you add anything
```

A computer that lacks files of the dataset can still send its own. It replaces neither the tables nor the settings there, and
says so.

To update, run `git pull && make setup`, on every computer that shares the lake before any of them uses something new. An older
version cannot build a lake with, say, a bottle in a kind of storage unit it does not know. Its tables then stay as they were, and
nothing is lost.

### Connect it to Claude

*The server and its tools are not in the repository yet: they come with the next changes, and this is how they will be used.*

```sh
claude mcp add wine-registry -- uv run --directory "$PWD" wine-registry-mcp
```

For Claude Desktop, add the same command to `claude_desktop_config.json`:

```json
{"mcpServers": {"wine-registry": {"command": "uv", "args": ["run", "--directory", "/path/to/wine-registry", "wine-registry-mcp"]}}}
```

Tools that change something ask you first, showing every field. If your client can't ask, they refuse, unless you start
the server with `WINE_REGISTRY_MCP_WRITES=1`.

## Tools

| Tool | What it does |
|---|---|
| `ingest_bottle_photo` | Takes what the assistant read on a photo, and records what you say it is: a bottle to keep, one you are drinking, one you had once, one you drank elsewhere |
| `update_bottle` | Places a bottle; corrects or fills in a detail |
| `log_tasting_event` | Opened, drunk, given away or faulty, with your score and note |
| `query_cellar` | Finds bottles by region, grape, fridge, drinking status or your own SQL condition |
| `get_drink_now_queue` | What to open first, and how to serve it |
| `pair_with_food` | Three bottles for a dish, with the reasons |
| `recommend_similar_wines` | Wines like one you own, or like a taste in words |
| `scan_wine_shelf` | Judges a shop shelf: BUY, PASS, OVERPRICED or UNSURE |
| `audit_cellar_health` | What is where, what is late, what is missing |

## How far to trust it

- **Drinking windows and structure** (acidity, tannin and so on) are typical values for the appellation or grape unless the
  answer says they were stated for the wine: beside each year of a window stands whether it `is_estimate`, and
  `structure_basis` is then `stated`. The curves in `ontology/` are estimates to adjust, except where marked `# spec`.
- **Recommendations** search review corpora whose prices are years old. They say what is alike, not what is in stock.
- **Label reading** is your assistant's reading. It is told to leave out what it can't see, and you can correct it.
- **Counting bottles**: a label that may be of a bottle you have adds nothing until you say whether it is that one or another. Two
  labels in one group photo are two bottles.

Settings for your own taste (oak and alcohol limits, thresholds, room temperature) go in `lake/profile.yaml`, which overrides
`config/recommendations.yaml` and stays private.

## Develop

Keep your own bottles out of commits: git ignores `lake/` and every file in `seeds/` but the example, and nothing else. A list
of your cellar saved elsewhere, or written into `seeds/example.yaml`, would become public with a push.

`make hooks` once per clone installs the pre-commit hooks (the copy-paste check needs Node). `make help` lists the
commands, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the design,
[docs/DATA_SOURCES.md](docs/DATA_SOURCES.md) the outside data and its licences. The code is MIT; the datasets it downloads
have their own terms, some of them non-commercial.

Found a security problem? [SECURITY.md](SECURITY.md) says how to report it privately.
