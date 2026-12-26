"""Restart the Space and watch until it answers again. It restarts at once: there is no dry run."""

import time

import requests
from huggingface_hub import HfApi

a = HfApi()
s = a.whoami()["name"] + "/wine-registry-online"
address = a.space_info(s).host
t = time.time()
print("restart ->", a.restart_space(s).stage)
seen = None
down = False
while time.time() - t < 100:
    st = a.get_space_runtime(s).stage
    try:
        code = requests.get(address + "/.well-known/oauth-protected-resource/mcp", timeout=5).status_code
    except Exception as e:
        code = type(e).__name__
    if (st, code) != seen:
        print(round(time.time() - t), "s", st, code)
        seen = (st, code)
    down |= st != "RUNNING"
    if down and st == "RUNNING" and code == 200:
        break
    time.sleep(3)
