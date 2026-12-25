# The cellar online: what you click

One address, for any app that speaks [MCP](https://modelcontextprotocol.io), on the phone and elsewhere. Nobody gets in but your
Hugging Face account, and no app gets in without a click of yours. Your Hugging Face key is given to no app. Buttons are named as the
companies' pages gave them on 25 December 2026. `<you>` is the name of your account.

## Once: a key for the server (7 taps)

Only you can do this: Hugging Face makes a key in your own browser and nowhere else. It opens this one dataset and nothing more, so
what gets hold of it can reach neither your other work nor the server's own code.

1. Open `https://huggingface.co/settings/tokens/new?tokenType=fineGrained&displayName=wine-registry-online&repos=dataset:<you>/wine-registry-data&repoPermissions=repo.write`.
   The form is filled in.
2. Check that it names this one dataset, and tap Create token.
3. Tap Copy.
4. Open `https://huggingface.co/spaces/<you>/wine-registry-online/settings`.
5. Under Variables and secrets, tap New secret.
6. Name: `HF_TOKEN`. Paste the key as the value.
7. Tap Save. The server starts again by itself, which takes about a minute.

## Claude, in the app on your phone and on the web (6 taps)

Do this in the browser of your phone, not in the Claude app. The app has it afterwards.

1. Open `https://<you>-wine-registry-online.hf.space` and tap Sign in with Hugging Face.
2. The first time Hugging Face asks whether this server may see who you are. Tap Authorize.
3. Tap Add to Claude. Claude's form opens, filled in.
4. Check the address and tap Add. If Claude shows another step, tap Continue or Connect.
5. Your server asks: Connect a tool? Check that it says **claude.ai**, and tap Read and save.
6. In the Claude app, send a photo of a bottle and say "Add this one".

## Any other app

Give it the address `https://<you>-wine-registry-online.hf.space/mcp`. Your browser opens, and your server asks you.

| App | What to do | Tried |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/mcp) | `claude mcp add --transport http wine-registry <address>`, then `claude mcp login wine-registry` | yes |
| [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) | the address, with a token (below) | yes |
| [Claude](https://claude.com/docs/connectors/custom/add-unlisted) | as above | no |
| [ChatGPT](https://developers.openai.com/plugins/deploy/connect-chatgpt) | chatgpt.com/plugins, plus, Add custom MCP server; your plan has to allow it | no |
| [Gemini](https://support.google.com/gemini/answer/17209137) | on a computer: Settings, Connected Apps, Custom apps. Google asks for 18 or over, the US, English, and History on. Then also in its phone app | no |
| [VS Code](https://code.visualstudio.com/docs/agent-customization/mcp-servers) | MCP: Add Server, HTTP | no |
| [Cursor](https://docs.grok.com/build/agents-window/mcp) | `{"mcpServers": {"wine-registry": {"url": "<address>"}}}` in `mcp.json` | no |
| a script | the address, and a token as `Authorization: Bearer <token>` | yes |

If an app asks for a client id and a secret, or can only send a header, open your server's page. At the bottom it makes either, and
shows it once.

## On your server's page

- **What is connected**, since when, and when it was last used.
- **Let it only read**, or **Let it save too:** it counts from the next question on. A tool that may save still shows you what
  it would save, but whether it waits for your yes is up to the app where that app can't show the server's own question.
- **Disconnect:** it is out at once.

Did a page or a message bring you to "Connect a tool?", and not an app that you were just setting up? Then tap Don't connect. Somebody
may have sent you the link to get in themselves.

## Later

- **The first answer after a quiet time is slow.** After 48 hours without a question the server sleeps, and wakes with the next one.
- **Stop everything now:** pause the Space in its settings.
- **The key leaked:** delete it at <https://huggingface.co/settings/tokens>, and make a new one as above.
- **An app asks you to connect again:** normal when it was not used for 90 days.

## What a stranger can do

The address is open, or no app could reach it. A stranger sees that this is one person's wine cellar, how an app would sign in, and a
button to sign in, behind which any account but yours is turned away. An app can register itself: that gives it nothing, and nothing
of it is kept. A stranger can send so many requests that the server is slow or stops for a while. That costs you nothing, and loses
nothing that was recorded: that is in the dataset. Pause the Space until it is over.
