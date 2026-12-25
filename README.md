# wine-registry

[![CI](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml/badge.svg)](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/jtouley/wine-registry/badge)](https://scorecard.dev/viewer/?uri=github.com/jtouley/wine-registry)

A wine cellar you can ask questions: photograph a label, and it knows what the bottle is, where it sits, when to
drink it, what to eat with it and what to buy next. It is an [MCP](https://modelcontextprotocol.io) server, so you talk to it
through the assistant you already use.

**Status:** for one person. The command line and the server answer and record today, on your computer or
[online for you alone](docs/ONLINE.md). Food pairings, similar wines and shop shelves in the chat come with later changes.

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
uv run wine-registry fetch model           # the small model that compares tasting notes
uv run wine-registry refresh winemag xwines eambrosia_pdo    # outside wines and place names, stored once in your lake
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

`reading.json` is what an assistant or you read on the label, for one photo. The easier way is to [talk to it](#talk-to-it):
the assistant reads the label with the subscription you have, and no API key is needed. To read many photos without an
assistant, `--read-with-api` asks the Claude API, which is paid for separately and never used unless you add that flag. It
needs `ant auth login` ([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)) or
`ANTHROPIC_API_KEY`. The API gets a smaller copy without location or other metadata. It may keep that copy for up to 30 days,
and longer if it is flagged as a breach of the usage policy. A barcode read from a label is looked up at Open Food Facts,
which gets the number only.

### Keep a private copy, or use another computer

`init --remote` and `sync` keep a private dataset on Hugging Face (`uv run hf auth login` first). They refuse to send to one
that is public; `sync --pull` warns you of it. Photos go there as they were taken, with the location if your camera stores one.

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

### Update

Run `git pull && make setup`, on every computer that shares the lake before any of them uses something new. An older
version cannot build a lake with, say, a bottle in a kind of storage unit it does not know. Its tables then stay as they were, and
nothing is lost.

## Talk to it

It is meant for the assistant you already use, on your phone or in the browser, through an online version for you alone:
[docs/ONLINE.md](docs/ONLINE.md) says what to click. It relies on nothing that only one app can do. On a computer you can also
connect it without that:
`claude mcp add wine-registry -- uv run --directory "$PWD" wine-registry-mcp`.

Then send a photo of a bottle and say "add this one", or ask in your own words: "what should I open next, a white and a red,
going by the date alone?", "where is that Chablis, and what do you know about it?", "we drank it yesterday", "no wait, that was
the other one", "I ordered twelve of these", "they came, one was broken".

The assistant reads the label itself. Give it the path of a photo and the photo is stored with the bottle; the assistant gets a
smaller copy, without location or other metadata. Many chat apps do not pass a picture dropped into the chat on to a server like
this one. The bottle is then recorded from what the assistant read, without a photo, and you can add the file later.

Tools that change your cellar show you every field first and wait for your yes: in a question of their own where your app can show
one, else in the chat. When you say what you think of a wine, the assistant asks in passing whether to remember it. If you'd rather not
be asked, put `taste: {note_without_asking: true}` into `lake/profile.yaml`: it is then noted at once, and you are told what was
noted. A change counts as recorded once it is in your dataset, or on this computer if you set none. The tables
follow within a minute or so, and an answer given before that names what it lacks. Whatever was saved can be taken back in one
sentence.

"Today" is the day on the computer that runs the server. Where that is not your day, set `WINE_REGISTRY_TIME_ZONE`, for example to
`Europe/Paris`.

### Tools

| Tool | What it does |
|---|---|
| `query_cellar` | Finds your bottles by words, region, grape, place or drinking status; the whole cellar as a short list |
| `get_drink_now_queue` | What to open first, and how to serve it; or by the last year to drink it alone |
| `look_up_wine` | Says which wine a label means, or each label of a photo: among yours, also past ones, and in the outside data |
| `find_wine_shops` | Wine shops near a town or ZIP code, or the one they name, with what to search for and to ask there |
| `explain_bottle` | Where each fact about a bottle comes from |
| `get_orders` | What you bought that is not here yet, and when it is to come |
| `read_photo` | Tells the assistant how to read a label |
| `add_bottle` | Adds one bottle or several of the same wine, from the label or from what you say |
| `ingest_bottle_photo` | Adds the bottles of one photo; on a computer it keeps the photo too |
| `state_producer` | Notes who made a wine whose label doesn't say so, when you know it later; no new photo needed |
| `update_bottle` | Places a bottle, or a whole case at once; corrects or fills in a detail |
| `log_tasting_event` | Opened, drunk, given away or faulty |
| `add_order` | Notes an order, from what you say or from a picture of it; no order number, address or payment |
| `update_order` | All or some of it came, or came broken; it was cancelled; it comes later than they said |
| `note_taste` | Notes what you think of a wine or like in general, in your words, when you say so in passing; no scores |
| `what_they_said` | What you said about wines so far, with the day and the wine, and what you had said before you changed your mind |
| `save_web_pages` | Keeps what the assistant read about a wine on the web, with the page and its words |
| `take_back` | Undoes a change as a whole, or takes back something you said: the last one, or an earlier one of the same chat |

Suggestions that go by what you said, food pairings, similar wines and a judgement of a shop shelf come with the next changes.

## How far to trust it

- **Drinking windows and structure** (acidity, tannin and so on) are typical values for the appellation or grape unless the
  answer says they were stated for the wine: beside each year of a window stands whether it `is_estimate`, and `stated_axes`
  names what somebody stated of the structure. The curves in `ontology/` are estimates to adjust, except where marked `# spec`.
- **Recommendations** search review corpora whose prices are years old. They say what is alike, not what is in stock.
- **Label reading** is your assistant's reading. It is told to leave out what it can't see, and you can correct it.
- **Counting bottles**: a label that may be of a bottle you have adds nothing until you say whether it is that one or another. Two
  labels in one group photo are two bottles.

Settings for your own taste (oak and alcohol limits, thresholds, room temperature) go in `lake/profile.yaml`, which overrides
`config/recommendations.yaml` and stays private.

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
