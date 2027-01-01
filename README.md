# wine-registry

[![CI](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml/badge.svg)](https://github.com/jtouley/wine-registry/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/jtouley/wine-registry/badge)](https://scorecard.dev/viewer/?uri=github.com/jtouley/wine-registry)

Your wine cellar, in the chat assistant you already use. Send a photo of a label to add the bottle. Later, ask what you
have, where it is and what to drink. The cellar stays yours, in plain files and a private dataset.

An example, with an invented wine. The facts are what the tools answered; an assistant's wording will differ.

> **You:** *(photo of a label)* Add this one.
>
> **Assistant:** Add one bottle to your cellar, unopened? Weingut Erfunden, Beispielberg, 2022, Mosel, Riesling, white.
> Where does it go?
>
> **You:** Yes. I don't know yet.
>
> **Assistant:** Added.
>
> **You:** What should I drink tonight?
>
> **Assistant:** The 2022 Weingut Erfunden Riesling. It is at its peak until about 2034, which is an estimate from the
> grape. Serve it at 8 to 10 °C.

It is for one person. It works [from your phone](#from-your-phone) through a server of your own, or
[on a computer](#on-a-computer). Both talk [MCP](https://modelcontextprotocol.io), a common way to give an assistant tools.

## From your phone

**First, once, make your own server.** It needs a computer and a Hugging Face PRO account.

1. Set up the cellar [on a computer](#on-a-computer), and [give it a private dataset](docs/CLI.md#a-private-copy-or-another-computer).
2. [Make the server](docs/ONLINE.md#making-the-server). There is no tap-by-tap guide for this step yet.
3. [Give the server its key](docs/ONLINE.md#once-a-key-for-the-server-7-taps).

Then add it to your app, in the **phone's browser**, not in the app. `<you>` is your Hugging Face name. Your server asks
before it lets an app in: tap **Don't connect** if you did not just start this yourself, since the address alone does not tell.

### Claude

1. Open `https://<you>-wine-registry-online.hf.space` and tap **Sign in with Hugging Face**. The first time, **Authorize**.
2. Tap **Add to Claude**. Check the address, tap **Continue** if shown, then **Add**, and **Connect** if shown.
3. Your server asks "Connect a tool?". Check that the address begins with `https://claude.ai/`, then tap **Read and save**.
4. In the Claude app, send a photo and say "Add this one".

### ChatGPT

Your plan has to allow it. The names in step 2 are from
[OpenAI's guide](https://developers.openai.com/api/docs/guides/custom-mcp-server).

1. Open <https://chatgpt.com/plugins>, sign in, tap **Add** (the guide's plus button), then **Add custom MCP server**.
2. Enter a name, the address `https://<you>-wine-registry-online.hf.space/mcp` and sign-in **OAuth**. Accept the risk
   warning, choose **Create as a plugin**, and install it.
3. Tap **Continue to** *your name for it*. Your server asks "Connect a tool?". Check that the address begins with
   `https://chatgpt.com/`, then tap **Read and save**.
4. In a new chat, type `@` and pick its name.

### Gemini

[Google asks](https://support.google.com/gemini/answer/17209137) that you are 18 or over and in the US, use a personal
account in English, and have History on.

1. Open <https://gemini.google.com/apps>, then **Connectors** (Google's help page says Settings, Connected Apps), **Add a
   custom app**.
2. Paste the address `https://<you>-wine-registry-online.hf.space/mcp` and tap **Next**.
3. Agree to link the account. Your server asks "Connect a tool?". Check that the address begins with
   `https://oauth-redirect.googleusercontent.com/`, then tap **Read and save**.
4. Give it a name and tap **Connect**. In the Gemini app, type `@` and pick it.

If you ask Gemini in a chat whether it can do this, it says no. That is wrong.

**How far this is tried** (25 December 2026): all three are added, ChatGPT and Gemini from an Android phone's browser; Claude
lists the server's tools. Answers in the phone apps are not confirmed yet, and OpenAI's guide speaks only of the web.
[Other apps, and what your server's page does](docs/ONLINE.md).

## On a computer

Needs [uv](https://docs.astral.sh/uv/), which fetches Python 3.13 when it is missing. On a Mac: macOS 15 or newer.

```sh
git clone https://github.com/jtouley/wine-registry && cd wine-registry
make setup
uv run wine-registry init          # an empty cellar in ./lake, on this computer only
uv run wine-registry fetch model   # a small text model
claude mcp add wine-registry -- uv run --directory "$PWD" wine-registry-mcp   # Claude Code
```

Then chat. Another MCP app runs the same `uv run --directory <this folder> wine-registry-mcp`. Give the path of a photo and
it is stored with the bottle. To load many bottles from a file, fetch outside wine data, correct mistakes, keep a private copy
or update, see [docs/CLI.md](docs/CLI.md).

## What you can ask

"What should I open next?", "What goes with the salmon?", "Where is that Riesling?", "We drank it yesterday", "No, that was the other one", "I ordered
twelve of these", "They came, one was broken".

| For | Tools |
|---|---|
| Finding and choosing | `query_cellar`, `pair_with_food`, `get_drink_now_queue`, `look_up_wine`, `explain_bottle` (where each fact is from) |
| Adding and changing | `read_photo`, `add_bottle`, `ingest_bottle_photo`, `update_bottle`, `log_tasting_event`, `take_back` |
| Orders and shops | `add_order`, `update_order`, `get_orders`, `find_wine_shops` (United States, [needs a listing](docs/DATA_SOURCES.md#wine-shops)) |
| What you think, and the web | `note_taste`, `what_they_said`, `save_web_pages` |

A tool that changes your cellar saves at once, and its answer names what was saved. What one call saved is taken back
with one sentence ("undo that"). A taking back can be taken back too, by naming it, except of a remark, which you say
again. Nothing is saved when it can't be told which bottle you mean, or
when a new bottle may be one you have already: then you are asked. Where a new bottle goes, its year and its price can
follow later. An assistant saves what you say has happened or is yours, not what you ask about or consider. One program
can save only so much in a short time (`config/extraction.yaml`). If your app can ask before a tool that writes, its own
setting does that.

The private dataset may hold a `profile.yaml`, in `lake/` on a computer; for the online server it is at the top of your
dataset (edit it on Hugging Face, then restart the Space). It holds your
[other settings](docs/CLI.md#your-settings).

## What it can't do yet

- **Food pairing goes by rules.** It names at most three of your bottles for a dish or a taste ("something crisp"), by what such
  wines are usually like and by what you said you like. Nobody has tasted your bottle for it, and it is no advice on what to buy.
- **No similar wines, and no advice on what to buy**, a mixed case included.
- **No judging a shop shelf.** It can say which wine each label in a photo is.
- **A photo you drop into the chat is not kept.** The bottle is recorded from what the assistant read. On a computer you can
  add the file later.
- **A wine needs a producer's name.** Without one, the bottle is not added.
- **One person only.** The online server lets in one account. After two quiet days its first answer is slow.

## How far to trust it

- **Drinking windows and structure** (acidity, tannin and so on) are typical values for the appellation or grape, unless the
  answer says they were stated for the wine. Estimated years are marked as such.
- **Outside data** is old: its prices are of the years and source named, and a listed shop may not have the wine.
- **Label reading** is your assistant's. It is told to leave out what it can't see. Correct what is wrong.
- **A label that may be of a bottle you have** adds nothing until you say whether it is that one.
- **Days** are those of the computer that runs the server, unless `WINE_REGISTRY_TIME_ZONE` names yours (`Europe/Paris`).

## Privacy

- Your cellar is on your computer and, if you want, in a **private** Hugging Face dataset. A public one is refused. The
  online server needs that dataset, and holds a copy while it runs.
- What you say, and what the tools answer, passes through the assistant app you chose.
- A photo you send in the chat goes to that app as your phone sends it. A photo stored from a file is kept as it was, with
  its location if the camera wrote one; the assistant then gets a smaller copy without it. `--read-with-api` sends such a
  copy to the Claude API, only when you add that flag.
- An order keeps no order number, address or payment.
- A barcode read from a label is looked up at Open Food Facts, which gets the number only.
- Nothing is deleted. What you add, or take back, stays on record.

## Develop

`make hooks` once per clone installs the pre-commit hooks (the copy-paste check needs Node 18 or later). `make help` lists
the commands. Keep your bottles out of commits: git ignores `lake/`, `data/` and your files in `seeds/`, but not a list saved
elsewhere or typed into `seeds/example.yaml`.

[CLAUDE.md](CLAUDE.md) has the rules a change is held to, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) the design, and
[docs/DATA_SOURCES.md](docs/DATA_SOURCES.md) the outside data and its licences.
[covenant](https://github.com/jtouley/covenant), which the owner's data projects share, writes the dbt files from
`contracts/`.

Something wrong? Open an [issue](https://github.com/jtouley/wine-registry/issues), without your own bottles in it. For a
security problem, see [SECURITY.md](SECURITY.md).

## License

The code is [MIT](LICENSE). The datasets it downloads have their own terms, some of them non-commercial.
