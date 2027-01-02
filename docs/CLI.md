# The command line

Everything here is optional: you can do the daily things [in a chat](../README.md#what-you-can-ask). Run the commands in the
checkout, after the [setup on a computer](../README.md#on-a-computer). `uv run wine-registry <command> --help` says what each
takes.

The cellar (the lake) is `./lake`, or the folder `WINE_REGISTRY_LAKE` names. It holds all you ever recorded, so keep a copy:
the private dataset below, or a backup of the folder. Nothing can bring it back.

## Start from a file of bottles

```sh
uv run wine-registry refresh winemag xwines eambrosia_pdo   # outside wines and place names, large, stored once
cp seeds/example.yaml seeds/mine.yaml                       # write your own bottles in it; git ignores this file
uv run wine-registry seed --check seeds/mine.yaml           # shows what would be recorded
uv run wine-registry seed seeds/mine.yaml                   # records it
uv run wine-registry build                                  # rebuilds the tables
uv run wine-registry drink-now
```

`drink-now` answers in JSON: what to open first (`queue`), what may be over (`past_their_window`), and the bottles whose window
nobody knows (`without_a_window`). `uv run wine-registry reminders` lists the bottles without a vintage, and what to photograph.

`find_wine_shops` needs a shop listing, a file you make yourself once: [DATA_SOURCES.md](DATA_SOURCES.md#wine-shops) says how, and
what each source is and under which licence.

When the new tables look wrong, `uv run wine-registry build --back` uses the ones of the build before again, until the next
build: any new entry, a new day or an update of the program starts one.

## Correct a mistake

`uv run wine-registry correct <bottle_id> vintage=2022` changes any field of the seed file, and shows old and new before it
asks. `seed` prints each `bottle_id`, and so does `drink-now`. A change in the seed file itself does nothing once the bottles
are recorded. The correction is a new line that counts from then on; what was recorded before stays on record.

## Add photos

`ingest` stores a photo, for good since nothing is ever deleted. `--role` says what it shows and `--purpose` what the wine is to
you: `cellar` adds the bottles; `drinking`, `elsewhere` and `past` are for wine you drank; `ordered` is for wine not here yet.
Without `--purpose` the photo is only stored.

```sh
uv run wine-registry ingest label.jpg --role front_label --purpose cellar --reading reading.json
```

`reading.json` is what an assistant or you read on the label, for one photo. It follows the schema that the `read_photo` tool
gives: written by hand, it needs `legibility` on each label and `unread_bottles`. It is easier in a chat: the assistant reads the
label with the subscription you have, and no API key is needed. To read many photos without an assistant, `--read-with-api` asks
the Claude API, which is paid for separately and never used unless you add that flag. It needs `ant auth login`
([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)) or `ANTHROPIC_API_KEY`. The API gets a
smaller copy without location or other metadata. It may keep that copy for up to 30 days, and longer if it is flagged as a
breach of the usage policy.

## Your settings

Your own taste (oak and alcohol limits, thresholds, room temperature) goes in `profile.yaml` in the lake. It lies over
[`config/recommendations.yaml`](../config/recommendations.yaml) and stays private.

## A private copy, or another computer

`init --remote` and `sync` keep a private dataset on Hugging Face (`uv run hf auth login` first). They refuse to send to one
that is public; `sync --pull` warns you of it. Photos go there as they were taken, with the location if your camera stores one.

```sh
uv run wine-registry init --remote <you>/wine-registry-data --create
uv run wine-registry sync
```

With the open datasets the first sync is about 290 MB, without them under 1 MB.

Once your [online server](ONLINE.md) runs, it alone makes and sends the tables: don't run `sync` from a computer any more
([why](ONLINE.md#another-version-of-the-server)).

Another computer, or a cloud session that starts empty, can ask at once: it fetches the finished tables it needs, and builds
nothing. Get the rest too **before you add anything** there:

```sh
uv run wine-registry init --remote <you>/wine-registry-data
uv run wine-registry drink-now     # enough for a question
uv run wine-registry sync --pull   # before you add anything
```

A computer that lacks files of the dataset can still send its own. It replaces neither the tables nor the settings there, and
says so.

## Update

Run `git pull && make setup`, on every computer that shares the lake before any of them uses something new. An older version
cannot build a lake with, say, a bottle in a kind of storage unit it does not know. Its tables then stay as they were, and
nothing is lost. For the online server see [ONLINE.md](ONLINE.md#another-version-of-the-server).
