"""Does it work at all?  make smoke

A lake of its own with one invented bottle, the tables built from it, and one question: what to drink now. Through the
command line, without the network or a key.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SECONDS = 120
CELLAR = """
bottles:
  - key: smoke
    wine: {producer: Domaine Imaginaire, vintage: 2020, appellation_label: Rioja, grapes: [Tempranillo], colour: red}
    bottle: {storage_unit: walk_in_cellar}
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        lake, cellar = Path(folder) / "lake", Path(folder) / "cellar.yaml"
        cellar.write_text(CELLAR, encoding="utf-8")
        keys = ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "ANTHROPIC_API_KEY", "FIRECRAWL_API_KEY")
        env = {k: v for k, v in os.environ.items() if k not in keys}
        env |= {"WINE_REGISTRY_LAKE": str(lake), "HF_HUB_OFFLINE": "1", "HF_HOME": str(Path(folder) / "hf")}

        def run(*args: str) -> str:
            command = [sys.executable, "-m", "wine_registry.cli", *args]
            done = subprocess.run(command, env=env, stdout=subprocess.PIPE, text=True, timeout=SECONDS)  # noqa: S603 - fixed commands
            if done.returncode:
                sys.exit(
                    f"smoke: `wine-registry {' '.join(args)}` ended with {done.returncode}\n{done.stdout}"
                )
            return done.stdout

        run("init")
        run("seed", str(cellar))
        run("build")
        queue = json.loads(run("drink-now"))["queue"]
    if ["Domaine Imaginaire" in bottle["display_name"] for bottle in queue] != [True]:
        sys.exit(f"smoke: the one bottle is not what there is to drink: {queue}")
    print("smoke: one bottle in, tables built, and it is the one to drink")
    return 0


if __name__ == "__main__":
    sys.exit(main())
