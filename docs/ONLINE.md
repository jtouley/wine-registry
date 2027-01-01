# The cellar online: what you click

One address, for any app that speaks [MCP](https://modelcontextprotocol.io), on the phone and elsewhere. Nobody gets in but
your Hugging Face account, and no app gets in without a click of yours. Your Hugging Face key is given to no app. Buttons are
named as the companies' pages gave them on 25 December 2026. `<you>` is the name of your account.

It runs as a [Space](https://huggingface.co/docs/hub/spaces-overview) on Hugging Face. **You need a PRO account there:** a
Space of this kind can't be made without one. Beyond that it costs nothing, since the small machine (CPU Basic) has no hourly
price. A Space on it goes to sleep after 48 hours without a question. The next one wakes it and takes longer: the server needs
about 15 seconds to start and 3 more for its first answer, measured on a busy computer, plus the time that Hugging Face takes
to load it, which has not been measured yet.

## Making the server

There is no tap-by-tap guide for this yet. What is needed:

1. A private dataset with your cellar: [docs/CLI.md](CLI.md#a-private-copy-or-another-computer), from a computer.
2. A Docker [Space](https://huggingface.co/docs/hub/spaces-overview) named `wine-registry-online` on your account, holding the
   files of [`space/`](../space). In its `Dockerfile`, write the full 40-character id of a commit of `main` after `ARG COMMIT=`; a build without it stops.
3. The secrets, the storage bucket and the visibility listed under [What the server is given](#what-the-server-is-given).

## Once: a key for the server (7 taps)

Only you can do this: Hugging Face makes a key in your own browser and nowhere else. It opens this one dataset and nothing
more, so what gets hold of it can reach neither your other work nor the server's own code.

1. Open `https://huggingface.co/settings/tokens/new?tokenType=fineGrained&displayName=wine-registry-online&repos=dataset:<you>/wine-registry-data&repoPermissions=repo.write`.
   The form is filled in.
2. Check that it names this one dataset, and tap Create token.
3. Tap Copy.
4. Open `https://huggingface.co/spaces/<you>/wine-registry-online/settings`.
5. Under Repository variables and secrets, tap New secret. Not New variable: Hugging Face shows variables to everyone.
6. Name: `HF_TOKEN`. Paste the key as the value.
7. Tap Save. The server starts again by itself, which takes about a minute.

## Claude, in the app on your phone and on the web (6 taps)

Do this in the browser of your phone, not in the Claude app. The app has it afterwards.

1. Open `https://<you>-wine-registry-online.hf.space` and tap Sign in with Hugging Face.
2. The first time Hugging Face asks whether this server may see who you are. Tap Authorize.
3. Tap Add to Claude. Claude's window Add custom connector opens, filled in.
4. Check the address, tap Continue if there is one, and then Add. If Connect is there afterwards, tap it.
5. Your server asks: Connect a tool? Check that the address begins with `https://claude.ai/`, and tap Read and save.
6. In the Claude app, send a photo of a bottle and say "Add this one".

## Any other app

Give it the address `https://<you>-wine-registry-online.hf.space/mcp`. Your browser opens, and your server asks you.

| App | What to do | Tried |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/mcp) | `claude mcp add --transport http wine-registry <address>`, then `claude mcp login wine-registry` | yes |
| [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) | the address, with a token (below) | yes |
| [Claude](https://claude.com/docs/connectors/custom/add-unlisted) | as above | adding it: its tools are listed in a Claude session |
| [ChatGPT](https://developers.openai.com/api/docs/guides/custom-mcp-server) | in the phone's browser: chatgpt.com/plugins, Add, Add custom MCP server; your plan has to allow it. [Steps](../README.md#chatgpt) | adding it, from a phone's browser |
| [Gemini](https://support.google.com/gemini/answer/17209137) | in the phone's browser: gemini.google.com/apps, Connectors, Add a custom app. Google asks for 18 or over, the US, English, and History on. [Steps](../README.md#gemini) | adding it, from a phone's browser |
| [VS Code](https://code.visualstudio.com/docs/agent-customization/mcp-servers) | MCP: Add Server, HTTP | no |
| [Cursor](https://cursor.com/docs/context/mcp) | `{"mcpServers": {"wine-registry": {"url": "<address>"}}}` in `mcp.json` | no |
| a script | the address, and a token as `Authorization: Bearer <token>` | yes |

If an app asks for a client id and a secret, or can only send a header, open your server's page. At the bottom it makes either,
and shows it once. The same helps when your server says that an app wants its answer by a kind of link that could lead
anywhere: such links open whatever they name, so it takes only the kinds that belong to one app.

## On your server's page

- **What is connected**, since when, and when it was last used.
- **Let it only read**, or **Let it save too:** it counts from the next question on. A tool that may save saves at once, and
  says what it saved. Whether it asks you before that is a setting of the app, where the app has one. An app that may only
  read sees what you said and notes nothing.
- **Disconnect:** it is out at once.

Did a page or a message bring you to "Connect a tool?", and not an app that you were just setting up? Then tap Don't connect,
also when you know the app and have it connected. Somebody may have sent you the link to get in with their own account there.

## Later

- **The first answer after two quiet days is slow**, since the server was asleep. A chat goes on where it was.
- **"The wine server was updated":** for a minute or two after a new version it works its tables out again. What you add then
  is saved.
- **An answer says "not saved yet":** the dataset could not be reached. The server tries again every few minutes, but it is the
  only one that has the change, and a restart would lose it. Ask again later whether the bottle is there.
- **An answer says "not saved":** the server had just started and could not reach your dataset. Nothing was kept. Send it again.
- **Stop everything now:** pause the Space in its settings.
- **A new version is worse than the last one:** go back to it, as below.
- **The key leaked:** delete it at <https://huggingface.co/settings/tokens>, and make a new one as above.
- **An app asks you to connect again:** normal when it was not used for 90 days.

## Another version of the server

From the day it is online, only the running server makes and sends the tables: no `wine-registry sync` from another computer.

The scripts in `scripts/online/` do the steps. Run them in a clone of this repository, on a computer whose Hugging Face key
may change the Space. `NEW` is the new version's commit, on `main`, all 40 characters. `ZONE` is your time zone, such as
`Europe/Paris`. `BEFORE` is a file outside the clone: it lists the dataset's files, so it does not belong in git.

1. Try the new version on a copy of the lake, and compare its tables with those in the dataset. Send nothing.
2. Check the new version out, and do a dry run. It changes nothing online. "build and send them first" is expected for a
   newer version: its server makes the tables itself.

   ```bash
   git fetch origin && git checkout --detach NEW && uv sync --frozen
   .venv/bin/python scripts/online/go_online.py --commit NEW --time-zone ZONE
   ```

3. Ask the running server one question, and read its log: `.venv/bin/python scripts/online/logs.py`. If either says that
   something is not in the dataset yet, wait.
4. Pause the Space in its settings. A server that is only told to stop finishes its tables first, and could send old ones
   over the new. `.venv/bin/python scripts/online/stage.py` has to say `PAUSED`.
5. Write down what the dataset holds: `.venv/bin/python scripts/online/count.py save BEFORE`.
6. Put it online. The server fetches everything, makes its tables from every line and sends them once. Until then it
   answers from the old ones, or says that it needs a minute or two.

   ```bash
   .venv/bin/python scripts/online/go_online.py --commit NEW --time-zone ZONE --another-version --go
   ```

7. Once `stage.py` says `RUNNING`, compare. The log has to show the tables sent and no `Traceback`, every line of the look
   from outside has to be `ok`, and no earlier line or photo may be gone. Compare once more ten minutes later.

   ```bash
   .venv/bin/python scripts/online/logs.py
   .venv/bin/python scripts/online/look_from_outside.py <the Space's address>
   .venv/bin/python scripts/online/count.py check BEFORE
   ```

`scripts/online/restart.py` restarts the Space and watches until it answers. It has no dry run.

**The way back** is to the version before, when the Space ends in an error, the look from outside is not all `ok`, no new
tables arrive, the log has a `Traceback`, or counts differ though nobody added anything. `OLD` is that version's commit.

1. Run `.venv/bin/python scripts/online/count.py check BEFORE`. If the newer version recorded something of a kind that the older one doesn't know and can't
   build with, don't go back: fix forward. The script counts the lines that commit `16e4651` and older cannot read.
2. Pause the Space.
3. Run `git checkout --detach OLD && uv sync --frozen`. A version from before `scripts/online/` doesn't have the scripts.
   Put them beside it, where git overlooks them, and remove the folder before you check out another version:

   ```bash
   git restore --source=origin/main --worktree scripts/online
   echo scripts/online/ >> .git/info/exclude
   ```

4. Run `.venv/bin/python scripts/online/go_online.py --commit OLD --time-zone ZONE --another-version --go`. It sets the secret
   `WINE_REGISTRY_OWNS_TABLES` to `yes`: without it the older version leaves the tables of the newer one. With it, it
   replaces them and says so in its log. The next newer version put online this way takes the secret away again.
5. Once it says `RUNNING`, run the check of step 1 again.

Nothing recorded is lost either way, and connected apps stay connected.

## What a stranger can do

The address is open, or no app could reach it. A stranger sees that this is one person's wine cellar, how an app would sign in,
and a button to sign in, behind which any account but yours is turned away. An app can register itself: that gives it nothing,
and nothing of it is kept. A stranger can send so many requests that the server is slow or stops for a while. That costs you
nothing, and loses nothing that was recorded: that is in the dataset. Pause the Space until it is over.

## What the server is given

Set once, when it goes online. It does not start without them, and its log then names what is missing. All are **secrets**,
also those that are no key: Hugging Face shows a Space's variables to everyone, and the server cannot tell from inside which
kind one is.

| In the Space's settings | What it is |
|---|---|
| secret `HF_TOKEN` | the key above, the owner's part |
| secret `WINE_REGISTRY_DATASET` | `<you>/wine-registry-data`, which has to be private |
| secret `WINE_REGISTRY_OWNER_ID` | the fixed id of the one account that gets in, 24 characters: `_id` in `https://huggingface.co/api/users/<you>/overview`. A name could change hands |
| secret `WINE_REGISTRY_TIME_ZONE` | such as `Europe/Paris`, so that "last night" gets the right date. It starts without |
| secret `WINE_REGISTRY_OWNS_TABLES` | only to go back to an older version of the server: `yes`. It starts without |
| a private storage bucket at `/data` | where the connected apps are kept. Everything else on a Space's disk is gone after a restart |
| visibility: protected | the address is open to apps, the files of the Space are not. This too needs PRO |

Hugging Face adds the rest by itself: the address, a secret to sign with, and the sign-in that `hf_oauth` in `space/README.md`
asks for. The code comes from `COMMIT` in `space/Dockerfile`, which names one commit of this repository.
