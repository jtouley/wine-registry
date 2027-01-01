"""What anybody sees of the online server, without a sign-in. Changes nothing and prints no name.

python look_from_outside.py https://<address of the Space>      or http://127.0.0.1:<port> for a trial
"""

import sys
import time

import httpx

url = sys.argv[1].rstrip("/")
# Without the machine's own Hugging Face key: this is a stranger.
http = httpx.Client(timeout=120, trust_env=not url.startswith("http://127."))
bad = []


def look(what, right, seen):
    print("ok  " if right else "BAD ", what, "" if right else f": {seen}")
    if not right:
        bad.append(what)


began = time.monotonic()
r = http.get(url + "/healthz")
look(f"it answers, after {time.monotonic() - began:.1f} s", r.status_code == 200, r.status_code)
hello = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
accept = {"Accept": "application/json, text/event-stream"}
for token in (None, "invented"):
    r = http.post(
        url + "/mcp", json=hello, headers=accept | ({"Authorization": f"Bearer {token}"} if token else {})
    )
    look(
        f"tools {'with an invented token' if token else 'without a token'}: refused",
        r.status_code == 401 and "resource_metadata=" in r.headers.get("www-authenticate", ""),
        r.status_code,
    )
where = r.headers["www-authenticate"].split('resource_metadata="')[1].split('"')[0]
look("it names its own address", where.startswith(url + "/"), "another one")
about = http.get(where).json()
look("resource", about["resource"] == url + "/mcp", about["resource"])
meta = http.get(url + "/.well-known/oauth-authorization-server").json()
look(
    "sign-in with PKCE, by document and by registration",
    meta["code_challenge_methods_supported"] == ["S256"]
    and meta.get("client_id_metadata_document_supported")
    and meta.get("registration_endpoint", "").startswith(url),
    meta,
)
page = http.get(url + "/")
look(
    "the first page asks to sign in and shows nothing",
    page.status_code == 200 and "Sign in with Hugging Face" in page.text and "Disconnect" not in page.text,
    page.status_code,
)
r = http.get(url + "/?sign-in")
to = r.headers.get("location", "")
look(
    "the sign-in goes to Hugging Face and comes back here",
    ("huggingface.co/oauth/authorize" in to or "127.0.0.1" in url) and "auth%2Fcallback" in to,
    r.status_code,
)
r = http.get(url + "/auth/callback", params={"state": "x", "code": "x"})
look("an invented sign-in: refused", r.status_code == 400, r.status_code)
odd = {"client_name": "Test", "redirect_uris": ["googlechromes://evil.example/x"]}
r = http.post(url + "/register", json=odd)
look("an odd kind of link: refused", r.status_code == 400, r.status_code)
r = http.post(url + "/register", content=b"x" * 3_300_000)
look("3.3 MB without a sign-in: refused", r.status_code == 413, r.status_code)
for path in ("/docs", "/openapi.json", "/.env", "/data/", "/mcp/../.written"):
    look(
        f"nothing at {path}",
        http.get(url + path).status_code in (401, 404, 405, 307),
        http.get(url + path).status_code,
    )
print("\nAll as it should be." if not bad else f"\n{len(bad)} not as they should be.")
sys.exit(bool(bad))
