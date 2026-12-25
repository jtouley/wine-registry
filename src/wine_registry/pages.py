"""The pages that the owner sees of the online server: plain HTML, readable on a phone, without a script.

Names come from strangers: a tool says itself what it is called. Everything is escaped, and a page can load nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from html import escape
from typing import Any
from urllib.parse import quote

from starlette.responses import HTMLResponse

from wine_registry import settings
from wine_registry.connections import Connection

SAVE, READ = "Read and save", "Only read"
_HEADERS = {
    # No form-action: a browser would then stop on the way back to the tool, which may send it on once more.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer",  # the address of this page can have a one-time code in it
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}
_STYLE = """
body{font:17px/1.5 system-ui,sans-serif;max-width:34rem;margin:2rem auto;padding:0 1rem;color:#222;background:#fff}
h1{font-size:1.4rem} h2{font-size:1.1rem;margin-top:2rem}
.card{border:1px solid #ccc;border-radius:.6rem;padding:1rem;margin:1rem 0} .warn{border-color:#b45309;background:#fff7ed}
button,.button{font:inherit;padding:.6rem 1rem;margin:.3rem .3rem .3rem 0;border:1px solid #888;border-radius:.5rem;
background:#f5f5f5;color:#222;text-decoration:none;display:inline-block;cursor:pointer}
input,select{font:inherit;padding:.5rem;width:100%;box-sizing:border-box;margin:.2rem 0 .6rem} form.in{display:inline}
code{word-break:break-all} small{color:#555}
@media(prefers-color-scheme:dark){body{background:#181818;color:#eee}.warn{background:#3b2508}
button,.button{background:#333;color:#eee}input,select{background:#222;color:#eee;border:1px solid #666}small{color:#bbb}}
"""


def _html(title: str, body: str, status: int = 200) -> HTMLResponse:
    head = '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
    return HTMLResponse(
        f"{head}<title>{escape(title)}</title><style>{_STYLE}</style><h1>{escape(title)}</h1>{body}",
        status,
        _HEADERS,
    )


def _hidden(fields: Mapping[str, str]) -> str:
    return "".join(f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">' for k, v in fields.items())


def _button(text: str, value: str, name: str = "choice") -> str:
    return f'<button name="{name}" value="{value}">{escape(text)}</button>'


def message(text: str, status: int) -> HTMLResponse:
    back = '<p><a class="button" href="/">To the first page</a></p>'
    return _html("wine-registry", f"<p>{escape(text)}</p>{back}", status)


def sign_in() -> HTMLResponse:
    """All that a stranger sees."""
    text = "<p>The wine cellar of one person. Only their account gets in.</p>"
    return _html("wine-registry", f'{text}<a class="button" href="/?sign-in">Sign in with Hugging Face</a>')


def let_in(
    tool: Connection,
    fields: Mapping[str, str],
    *,
    vouched_by: str,
    before: Connection | None,
    server: str | None,
) -> HTMLResponse:
    """The question to the owner. `before` is a connection of the same tool or to the same address; `server` is this one's
    address, when the tool did not say that it wants to come here."""
    name = escape(tool.name)
    if vouched_by:
        source = f"The name comes from a page of <b>{escape(vouched_by)}</b>."
    else:
        source = (
            "The tool gave itself this name, and anyone can use any name: go by the address, not by the name."
        )
    doubts = ["You have not connected this before."]
    if before:
        doubts = [
            f"You have connected this already, on {before.made}. This adds one more, and that one could be somebody else's:"
            " their own account there looks just the same."
        ]
    if server:
        doubts.append(
            "The tool does not say which server it is for. Go on only if you gave it this address:"
            f" <code>{escape(server)}</code>"
        )
    return _html(
        "Connect a tool?",
        f'<div class="card"><p><b>{name}</b> wants to use your wine cellar.</p>'
        f"<p>The access goes to: <b>{escape(tool.where)}</b></p><p>The whole address:"
        f" <code>{escape(tool.address)}</code></p><p><small>Read it to its end: on some sites anyone can have a page."
        f" {source}</small></p></div>"
        f'<div class="card warn">{"".join(f"<p>{doubt}</p>" for doubt in doubts)}'
        f"<p><b>Did you start this yourself, just now, in {name}?</b> If not, or if a message or a page sent you here:"
        " don't connect.</p></div>"
        f'<form method="post" action="/authorize">{_hidden(fields)}'
        f"{_button(SAVE, 'save')}{_button(READ, 'read')}{_button("Don't connect", 'no')}</form>"
        "<p><small>You can change this or disconnect it at any time, on the first page of this server.</small></p>",
    )


def overview(
    connected: Iterable[Connection], proof: str, address: str, config: Mapping[str, Any]
) -> HTMLResponse:
    """The owner's page: what is connected, and how to connect more."""
    tools = "".join(_card(tool, proof) for tool in connected) or "<p>Nothing is connected yet.</p>"
    links = "".join(
        f'<a class="button" href="{escape(link.format(address=quote(address, safe="")))}">Add to {escape(app)}</a>'
        for app, link in config["add_links"].items()
    )
    days = "".join(f'<option value="{n}">{n} days</option>' for n in config["sign_in"]["token_days"])
    form = f'<form method="post" action="/">{_hidden({"proof": proof})}'
    return _html(
        "Your wine cellar",
        f"<h2>Connect a tool</h2><p>{links}</p><p>Any other tool that speaks MCP: give it this address.</p>"
        f'<input readonly value="{escape(address)}" aria-label="Address"><h2>Connected</h2>{tools}'
        "<h2>For scripts, and for tools that ask for more</h2>"
        f"<details><summary>Make a token, for what can only send a header</summary>{form}"
        '<label>What is it for? <input name="name" maxlength="60" required></label>'
        f'<label>Good for <select name="days">{days}</select></label>'
        f'<label>It may <select name="choice"><option value="read">{READ.lower()}</option>'
        f'<option value="save">{SAVE.lower()}</option></select></label>'
        f"{_button('Make a token', 'token', 'do')}</form></details>"
        f"<details><summary>Make an id and a secret, for an app that asks for them</summary>{form}"
        '<label>Which app? <input name="name" maxlength="60" required></label>'
        f"{_button('Make them', 'pair', 'do')}</form>"
        "<p><small>They let nothing in by themselves: when the app connects, this server asks you.</small></p></details>",
    )


def _card(tool: Connection, proof: str) -> str:
    ends = settings.day_of(datetime.fromtimestamp(tool.ends, UTC))
    where = escape(tool.where) if tool.where else f"a token, good until {ends}"
    address = f"<small><code>{escape(tool.address)}</code></small><br>" if tool.address else ""
    used = f"last used {tool.used}" if tool.used else "not used yet"
    other = ("Let it only read", "read") if tool.saves else ("Let it save too", "save")
    fields = {"proof": proof, "id": tool.id}
    form = '<form class="in" method="post" action="/">'
    return (
        f'<div class="card"><b>{escape(tool.name)}</b><br>{where}<br>{address}<small>Since {tool.made}, {used}. '
        f"{'It may read and save.' if tool.saves else 'It may only read.'}</small><br>"
        f"{form}{_hidden(fields | {'do': 'change'})}{_button(*other)}</form>"
        f"{form}{_hidden(fields)}{_button('Disconnect', 'disconnect', 'do')}</form></div>"
    )


def shown_once(name: str, values: Mapping[str, str]) -> HTMLResponse:
    """What is not shown again, because this server does not keep it."""
    shown = "".join(
        f"<p>{escape(what)}</p><p><code>{escape(value)}</code></p>" for what, value in values.items()
    )
    return _html(
        f"For {name}",
        f'<div class="card warn"><p>Copy this now: it is not shown again.</p>{shown}</div>'
        '<a class="button" href="/">Done</a>',
    )
