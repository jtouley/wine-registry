"""Put the online server on your own Hugging Face account. Without --go it only says what it would do.

    .venv/bin/python scripts/online/go_online.py --commit <40 characters, on main> --time-zone <yours, as Europe/Paris> [--go]

Without --go it reads the dataset's tables once, into a folder that it deletes, to see whether that commit can answer from
them. It changes nothing there.

Made: one private bucket, one protected Space (its page is open, its files are not), its settings, its Dockerfile. Not made
here: the key of the dataset (only the owner can make it; docs/ONLINE.md), and nothing public, nothing on another account.
With --another-version it puts another commit online, newer or older, in a Space that is paused. It prints no key.
"""

import argparse
import re
import subprocess
import tempfile
from pathlib import Path

from huggingface_hub import HfApi, Volume

from wine_registry import contracts, finished
from wine_registry import settings as program
from wine_registry.lake import Lake

CLONE = Path(__file__).resolve().parents[2]  # the repository this script lies in
NAME = "wine-registry-online"

ask = argparse.ArgumentParser()
ask.add_argument("--commit", required=True)
ask.add_argument("--dataset", default="wine-registry-data")
ask.add_argument("--time-zone", required=True)
ask.add_argument("--go", action="store_true")
ask.add_argument(
    "--another-version",
    action="store_true",
    help="for a Space that is there and paused: its server makes the tables anew at its start",
)
given = ask.parse_args()

assert re.fullmatch("[0-9a-f]{40}", given.commit), "the whole commit, 40 characters"
on_main = ["git", "-C", str(CLONE), "merge-base", "--is-ancestor", given.commit, "origin/main"]
assert subprocess.run(on_main).returncode == 0, "that commit is not on main"
# The tables are looked at with the code of that commit, so it has to be the one that lies in the clone.
in_the_clone = subprocess.check_output(["git", "-C", str(CLONE), "rev-parse", "HEAD"], text=True).strip()
assert in_the_clone == given.commit, "check that commit out in the clone first"
assert not subprocess.check_output(["git", "-C", str(CLONE), "status", "--porcelain"]), (
    "the clone has changes"
)
assert program.ROOT == CLONE, "this has to run in the environment of the clone"


def tables_that_do_not_fit(dataset: str) -> list[str]:
    """Of the finished tables in the dataset, those that this commit cannot answer from. Only reads."""
    wrong = []
    with tempfile.TemporaryDirectory() as folder:
        lake = Lake(Path(folder))
        lake.connect_remote(dataset)
        with finished.tables(lake, build=False) as reading:
            for name in contracts.names("mart"):
                try:
                    reading.con.sql(f"SELECT 1 FROM {name} LIMIT 1").fetchall()
                except finished.AnotherVersion:
                    wrong.append(name)
            behind = any(finished.BEHIND in note for note in reading.notes)
    return [*wrong, *(["lines that are in no table yet"] if behind else [])]


def on_main_there(name: str) -> str:
    """A file of space/ as it is in that commit, whatever lies in the clone now."""
    return subprocess.check_output(
        ["git", "-C", str(CLONE), "show", f"{given.commit}:space/{name}"], text=True
    )


dockerfile = on_main_there("Dockerfile")
assert dockerfile.count("\nARG COMMIT=\n") == 1
dockerfile = dockerfile.replace("\nARG COMMIT=\n", f"\nARG COMMIT={given.commit}\n")

print(f"bucket {NAME}: private, at /data of the Space")
print(f"Space {NAME}: docker, protected, cpu-basic (free with PRO), code at {given.commit[:12]}")
print(
    "secrets, since variables are public: WINE_REGISTRY_DATASET, WINE_REGISTRY_OWNER_ID (from the account), WINE_REGISTRY_TIME_ZONE"
)
print("left for the owner: the secret HF_TOKEN")

if not given.go:  # not even by a mistake of this script or of the program

    def refused(*args, **about):
        raise SystemExit("stopped: the dry run wanted to change something")

    only_read = {
        "whoami",
        "repo_info",
        "dataset_info",
        "list_repo_tree",
        "hf_hub_download",
        "snapshot_download",
    }
    for name in {n for n in dir(HfApi) if not n.startswith("_") and callable(getattr(HfApi, n))} - only_read:
        setattr(HfApi, name, refused)

api = HfApi()
me = api.whoami()
you, owner_id = me["name"], me["id"]
assert me["type"] == "user" and me["isPro"] and re.fullmatch("[0-9a-f]{24}", owner_id)
assert api.repo_info(f"{you}/{given.dataset}", repo_type="dataset").private, "the dataset is not private"
unfit = tables_that_do_not_fit(f"{you}/{given.dataset}")
print(
    "the dataset's tables:",
    f"build and send them first ({', '.join(unfit)})" if unfit else "this commit can read them",
)
if not given.go:
    raise SystemExit("Nothing was done. With --go it is.")
repo = f"{you}/{NAME}"
if given.another_version:
    stage = str(api.get_space_runtime(repo).stage)
    assert stage == "PAUSED", (
        f"stopped: pause the Space first, or the old server may send old tables over the new. It is {stage}"
    )
    there = Path(api.hf_hub_download(repo, "Dockerfile", repo_type="space")).read_text()
    [online_now] = re.findall(r"^ARG COMMIT=([0-9a-f]{40})$", there, re.M)
    goes_back = (
        online_now != given.commit
        and not subprocess.run(
            ["git", "-C", str(CLONE), "merge-base", "--is-ancestor", given.commit, online_now]
        ).returncode
    )
    print(f"online now: {online_now[:12]}; this one is", "older" if goes_back else "not older")
else:
    assert not unfit, "stopped: the first answer online would be 'working its tables out again'"
    assert not api.repo_exists(repo, repo_type="space"), (
        "stopped: the Space is there already. See --another-version"
    )
api.create_bucket(repo, private=True, exist_ok=True)
assert api.bucket_info(repo).private, "the bucket is not private"
settings = {
    "WINE_REGISTRY_DATASET": f"{you}/{given.dataset}",
    "WINE_REGISTRY_OWNER_ID": owner_id,
    "WINE_REGISTRY_TIME_ZONE": given.time_zone,
}
if not api.repo_exists(repo, repo_type="space"):
    api.create_repo(
        repo,
        repo_type="space",
        space_sdk="docker",
        visibility="protected",
        space_secrets=[{"key": k, "value": v} for k, v in settings.items()],
        space_volumes=[Volume(type="bucket", source=repo, mount_path="/data")],
    )
visibility = api.space_info(repo).visibility
print("visibility:", visibility)
assert visibility == "protected", "stopped before the code was sent: this Space is not protected"
with tempfile.TemporaryDirectory() as folder:
    for name in ("README.md", "text-model.sha256"):
        (Path(folder) / name).write_text(on_main_there(name))
    (Path(folder) / "Dockerfile").write_text(dockerfile)
    api.upload_folder(
        repo_id=repo,
        repo_type="space",
        folder_path=folder,
        commit_message=f"wine-registry {given.commit[:12]}",
    )
if given.another_version:
    # Only now, since a changed secret may start the Space: it has to be the new commit that starts. An older version replaces
    # the tables of a newer one only with this setting; a newer one must not have it.
    owns = "WINE_REGISTRY_OWNS_TABLES"
    if goes_back:
        api.add_space_secret(repo, owns, "yes")
    elif owns in api.get_space_secrets(repo):
        api.delete_space_secret(repo, owns)
    api.restart_space(repo)
    print(
        "built and started now. For a minute or two it makes its tables; the old ones answer meanwhile where they can."
    )
else:
    print("built now. It starts once the owner has added HF_TOKEN.")
