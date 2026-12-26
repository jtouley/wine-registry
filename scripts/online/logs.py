"""The last lines of the running Space's log, with anything that looks like a key hidden."""

import json
import re

import requests
from huggingface_hub import HfApi, get_token

a = HfApi()
space = a.whoami()["name"] + "/wine-registry-online"
with requests.get(
    f"https://huggingface.co/api/spaces/{space}/logs/run",
    headers={"Authorization": "Bearer " + a.token if a.token else "Bearer " + get_token()},
    stream=True,
    timeout=20,
) as r:
    print(r.status_code)
    out = []
    try:
        for line in r.iter_lines():
            if line.startswith(b"data:"):
                out.append(json.loads(line[5:]).get("data", "").rstrip())
    except Exception:
        pass
print(re.sub(r"hf_[A-Za-z0-9]+", "hf_***", "\n".join(out[-40:])))
