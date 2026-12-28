"""The command line: `wine-registry <command>`. `wine-registry <command> --help` says what each takes."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import yaml

from . import contracts, settings
from .lake import Lake, LakeError

DEFAULT_REMOTE = "jtouley/wine-registry-data"


def _print(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _init(args: argparse.Namespace) -> int:
    if args.create and not args.remote:
        raise ValueError("--create makes a dataset: name it with --remote <owner>/<dataset>")
    lake = Lake()
    lake.root.mkdir(parents=True, exist_ok=True)
    if args.remote:
        before = None
        with suppress(LakeError):  # a damaged setting, which this command repairs
            before = lake.remote
        missing = lake.connect_remote(args.remote, create=args.create)
        if before not in (None, args.remote):
            print(f"until now it synced with {before}")
        if missing:
            print(
                f"{missing} files there are not here yet: `wine-registry sync --pull`, before you add anything"
            )
    print(f"{lake.root} {f'syncs with {lake.remote}' if lake.remote else 'is ready, on this computer only'}")
    return 0


def _seed(args: argparse.Namespace) -> int:
    from .ingest import cellar

    _print(cellar.seed(Lake(), args.file, check=args.check))
    if args.check:
        print("nothing was written", file=sys.stderr)
    return 0


def _correct(args: argparse.Namespace) -> int:
    """Nothing on record is changed: a line is added that counts from now on. What it changes is shown first."""
    from .ingest import cellar, fields, wines

    lake = Lake()
    stated: dict[str, Any] = dict(args.fields)
    seen = cellar.update_bottle(lake, args.bottle_id, check=True, **stated)
    bottle = cellar.bottles(lake)[args.bottle_id]
    before = wines.on_record(lake).get(bottle["wine_id"], {}) | bottle
    for name, value in stated.items():
        print(f"{name}: {before.get(fields.ALSO_CALLED.get(name, name))} -> {value}")
    for message in seen["messages"]:
        print(message)
    if not args.yes and input("Record this? [y/N] ").strip().lower() not in ("y", "yes"):
        print("nothing was written", file=sys.stderr)
        return 1
    _print(cellar.update_bottle(lake, args.bottle_id, **stated))
    return 0


def _ingest(args: argparse.Namespace) -> int:
    """Each photo by itself: one bad file does not stop the others. Without a purpose they are only stored, since nobody
    said what the wine is to them."""
    from .ingest import api_reader, cellar

    said = {
        "storage_unit": args.storage_unit,
        "price": args.price,
        "merchant": args.merchant,
        "purchase_date": args.purchase_date,
        "bottle_id": args.bottle_id,
        "producer": args.producer,
        "answers": _answers(args),
        "reading": _reading(args),
        "prompt_version": args.prompt_version,
        "extractor": api_reader.ApiReader() if args.read_with_api else None,
    }
    if args.purpose is None and any(value is not None for value in said.values()):
        raise ValueError("Say with --purpose what the wine is to you. Without it a photo is only stored.")
    lake = Lake()
    refused = unread = 0
    for path in args.photos:
        try:
            if args.purpose:
                result = cellar.ingest_photo(lake, path, args.role, purpose=args.purpose, **said)
            else:
                result = cellar.store_photo(lake, path, args.role)
        except (ValueError, OSError) as e:
            refused += 1
            print(f"{path}: {e}", file=sys.stderr)
            continue
        _print({"photo": str(path)} | result)
        if args.read_with_api and result["extraction_status"] in ("failed", "skipped"):
            unread += 1
            print(f"{path}: {' '.join(result['messages'])}", file=sys.stderr)
    if refused < len(args.photos):
        _build(args)
    return 1 if refused or unread else 0


def _answers(args: argparse.Namespace) -> dict[int, str] | None:
    answers = dict(args.answer)
    if (answers or args.reading) and len(args.photos) > 1:
        raise ValueError("--answer and --reading are about the labels of one photo: give that photo alone.")
    if len(answers) < len(args.answer):
        raise ValueError("--answer names one label twice: give one answer for each.")
    return answers or None


def _reading(args: argparse.Namespace) -> dict[str, Any] | None:
    """What somebody read on the photo, from a file. Its fields are checked where it is taken in."""
    if args.reading is None:
        if args.prompt_version:
            raise ValueError("--prompt-version is of a --reading: give both.")
        return None
    try:
        reading = json.loads(args.reading.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"{args.reading} is not a JSON file: {e}") from e
    if not isinstance(reading, dict):
        raise ValueError(f"{args.reading} holds no reading, which is an object with the labels of the photo.")
    return reading


def _build(args: argparse.Namespace) -> int:
    """Then what blocks something or looks wrong is named. A price or shop nobody noted is not: `audit` has it all."""
    from . import queries, warehouse

    lake = Lake()
    print(f"built: {warehouse.build(lake)}")
    with warehouse.connect(lake) as con:
        for item in queries.to_review(con):
            if item["severity"] != "missing_detail":
                lines = [f"to look at, {item['kind']}:", *item["first_details"]]
                if more := item["items"] - len(item["first_details"]):
                    lines.append(f"and {more} more")
                print("\n  - ".join(lines))
    return 0


def _build_or_back(args: argparse.Namespace) -> int:
    from . import warehouse

    if not args.back:
        return _build(args)
    print(f"in use again: the tables built at {warehouse.go_back(Lake())}")
    return 0


def _sync(args: argparse.Namespace) -> int:
    lake = Lake()
    if args.pull:
        pulled = lake.pull()
        print(f"{pulled.new_raw_files} new raw files")
        for note in pulled.notes:
            print(note, file=sys.stderr)
        return _build(args)
    return _send(
        lake, args.message, replace_settings=args.replace_settings, replace_tables=args.replace_tables
    )


def _send(lake: Lake, message: str, *, replace_settings: bool = False, replace_tables: bool = False) -> int:
    from . import warehouse

    if lake.remote:
        # The new files go all the same: they are the cellar, and the tables can wait.
        try:
            warehouse.ensure_fresh(lake)
        except (ValueError, OSError, warehouse.WarehouseError, duckdb.Error) as e:
            print(f"the tables could not be rebuilt: {e}", file=sys.stderr)
    sync = lake.push(message, replace_settings=replace_settings, replace_tables=replace_tables)
    print(f"{sync.commit_url}: {sync.detail}" if sync.commit_url else sync.detail)
    return 0 if sync.complete else 1


def _fetch(args: argparse.Namespace) -> int:
    """The text model comes last: without it the datasets are here all the same."""
    from .enrichment import embeddings, outside

    complete = True
    if args.what in ("data", "all"):
        for source, here in outside.fetch(Lake()).items():
            print(f"{source}: {'here' if here else f'not stored yet: `wine-registry refresh {source}`'}")
            complete = complete and here
    if args.what in ("model", "all"):
        print(f"text model: {embeddings.fetch()}")
    return 0 if complete else 1


def _refresh(args: argparse.Namespace) -> int:
    """The one command that asks a publisher. What it stores goes to the dataset at once, so that nobody asks again."""
    from .enrichment import outside

    outside.check(args.sources)  # all of them, before the first is asked for
    lake = Lake()
    for source in args.sources:
        try:
            for name, done in outside.refresh(lake, source, args.folder).items():
                print(f"{source}, {name}: {done}")
        finally:  # what came before a failure is stored as well
            if lake.remote:
                sent = lake.push(f"Outside data: {source}", tables=False)
                print(f"{source}: {sent.commit_url or 'no commit'}, {sent.detail}")
    if not lake.remote:
        print("on this computer only: no dataset is set")
        return 0
    return _send(lake, f"Outside data: {', '.join(args.sources)}")


def _vivino(args: argparse.Namespace) -> int:
    from .enrichment import vivino

    _print(vivino.fill(Lake(), max_credits=args.max_credits))
    return 0


def _codegen(args: argparse.Namespace) -> int:
    from . import codegen

    if args.write:
        print(f"{codegen.write()} files changed")
        return 0
    drift = codegen.drift()
    print("\n".join(["out of date (wine-registry codegen --write):", *drift]) if drift else "up to date")
    return 1 if drift else 0


def _validate(args: argparse.Namespace) -> int:
    """The contract files, the ontology, the generated dbt files, and the lake's tables when they have been built."""
    from . import codegen, ontology, warehouse
    from .enrichment import outside

    problems = contracts.file_problems() + ontology.problems()
    problems += [problem for source in outside.sources() for problem in outside.problems(source)]
    problems += [f"{path} is out of date: wine-registry codegen --write" for path in codegen.drift()]
    problems += [
        f"{path} is from before covenant: delete it, then run uv run covenant generate --adopt"
        for path in codegen.left_by_the_old_generator()
    ]
    lake = Lake()
    if (lake.root / "manifest.json").exists():
        with warehouse.connect(lake) as con, tempfile.TemporaryDirectory() as folder:
            raw = contracts.names("raw")
            staged = {name: Path(folder) / f"{name}.parquet" for name in raw}
            for name, path in staged.items():
                lake.stage(name, path)
            for name, kept in codegen.kept_rows(staged):  # the rules of a mart may compare it with these
                con.execute(f"CREATE TABLE {name} AS {kept}")
            problems += contracts.broken_rules(con, [*raw, *contracts.names("mart")])
        checked = "contracts, ontology, dbt files and the lake's tables"
    else:
        checked = "contracts, ontology and dbt files (no tables built yet)"
    print("\n".join(problems) if problems else f"ok: {checked}")
    return 1 if problems else 0


def _asked[Answer](ask: Callable[[duckdb.DuckDBPyConnection], Answer]) -> Answer:
    """What the finished tables answer, so also on a computer that has only the address of the dataset. What to know about
    them goes to stderr."""
    from . import finished

    with finished.tables(Lake()) as reading:
        found = ask(reading.con)
    for said in [
        *reading.notes,
        *(f"left out: {warning}" for warning in reading.manifest.get("warnings", [])),
    ]:
        print(said, file=sys.stderr)
    return found


def _drink_now(args: argparse.Namespace) -> int:
    from .recs import reminders

    found = _asked(lambda con: reminders.with_queue(con, limit=args.limit, style=args.style))
    _print(found)
    if not any(found[group] for group in ("queue", "past_their_window", "without_a_window")):
        print(
            f"no bottle here goes by {args.style!r}" if args.style else "no bottle here yet", file=sys.stderr
        )
    return 0


def _reminders(args: argparse.Namespace) -> int:
    from .recs import reminders

    _print(_asked(reminders.missing_vintages))
    return 0


def _answer(text: str) -> tuple[int, str]:
    label, _, bottle = text.partition("=")
    if not (label.strip().isdecimal() and bottle.strip()):
        raise argparse.ArgumentTypeError(f"{text!r} is not LABEL=BOTTLE, such as 1=new")
    return int(label), bottle.strip()


def _field(text: str) -> tuple[str, Any]:
    """A field with its value as a cellar file would hold it: 2022 is a number, 2026-01-15 a day, [Merlot] a list."""
    name, equals, value = text.partition("=")
    try:
        if not (name.strip() and equals):
            raise ValueError
        return name.strip(), yaml.load(value, Loader=settings.YAML_LOADER)
    except (ValueError, yaml.YAMLError) as e:
        raise argparse.ArgumentTypeError(f"{text!r} is not FIELD=VALUE, such as vintage=2022") from e


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"{text!r} is not a day written YYYY-MM-DD") from e


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wine-registry", description="A personal wine cellar.")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, run: Callable[[argparse.Namespace], int], text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run)
        return sub

    p = command("init", _init, "Create the lake folder and, with --remote, tie it to a private dataset.")
    p.add_argument("--remote", nargs="?", const=DEFAULT_REMOTE, help=f"dataset (default {DEFAULT_REMOTE})")
    p.add_argument("--create", action="store_true", help="create the dataset, private, if it does not exist")
    p = command("seed", _seed, "Add the bottles of a file like seeds/example.yaml; again adds nothing.")
    p.add_argument("file", type=Path)
    p.add_argument(
        "--check", action="store_true", help="show the bottles as they would be recorded; write nothing"
    )
    p = command(
        "correct", _correct, "Correct a bottle or its wine, or place the bottle: what is given changes."
    )
    p.add_argument("bottle_id")
    p.add_argument(
        "fields", nargs="+", type=_field, metavar="FIELD=VALUE", help="as in a cellar file: vintage=2022"
    )
    p.add_argument("--yes", action="store_true", help="record it without asking")
    p = command("ingest", _ingest, "Store photos and, with --purpose, record the bottles or wines they show.")
    p.add_argument("photos", nargs="+", type=Path)
    p.add_argument("--role", required=True, choices=contracts.enum("raw_bottle_photos", "photo_role"))
    purposes = [p for p in settings.config("extraction")["purpose"]["choices"] if p != "looking"]
    p.add_argument(
        "--purpose",
        choices=purposes,
        help="what the wine is to you; without it a photo is only stored, for good: the lake never deletes",
    )
    p.add_argument("--producer", help="who made the wine, for labels that do not say it")
    p.add_argument("--storage-unit", choices=contracts.enum("raw_bottle_events", "storage_unit"))
    p.add_argument("--price", type=float, help="price paid per bottle, US dollars")
    p.add_argument("--merchant")
    p.add_argument("--purchase-date", type=_day, metavar="YYYY-MM-DD")
    p.add_argument("--bottle-id", help="the bottle the photo is of, when it is already in the cellar")
    p.add_argument(
        "--answer",
        type=_answer,
        action="append",
        default=[],
        metavar="LABEL=BOTTLE",
        help="for a label listed under open_labels: its number, and the bottle_id it is or `new` for one more bottle",
    )
    p.add_argument(
        "--read-with-api",
        action="store_true",
        help="send the photos to the Anthropic API to be read, on your own key",
    )
    p.add_argument(
        "--reading",
        type=Path,
        metavar="FILE",
        help="JSON of what was read on the photo; nobody else is asked to read it",
    )
    p.add_argument(
        "--prompt-version", help="the version of the prompt that the reading answers, if one was used"
    )
    p = command(
        "build", _build_or_back, "Rebuild the tables with dbt, and use them when every contract holds."
    )
    p.add_argument(
        "--back", action="store_true", help="use the tables of the build before again; the next build goes on"
    )
    p = command("sync", _sync, "Send new files to the private dataset, or fetch them with --pull.")
    p.add_argument("--pull", action="store_true")
    p.add_argument("--message", default="Sync")
    p.add_argument(
        "--replace-settings", action="store_true", help="send profile.yaml although the dataset holds another"
    )
    p.add_argument(
        "--replace-tables",
        action="store_true",
        help="send the tables although the dataset's were made with more, or by a newer version",
    )
    p = command("fetch", _fetch, "Bring the outside data from your dataset, and the public text model.")
    p.add_argument("what", nargs="?", default="all", choices=("all", "data", "model"))
    p = command(
        "refresh", _refresh, "Store the files of a source in catalog/, once, from its publisher or a folder."
    )
    p.add_argument("sources", nargs="+", metavar="source", help="its id: the name of its file in catalog/")
    p.add_argument(
        "--from",
        dest="folder",
        type=Path,
        metavar="FOLDER",
        help="a folder that has the files as sent; asks nobody",
    )
    p = command(
        "vivino-fill", _vivino, "Load Vivino pages into the lake through Firecrawl, within a credit budget."
    )
    p.add_argument(
        "--max-credits", type=int, required=True, help="most Firecrawl credits to spend in this run"
    )
    p = command("codegen", _codegen, "Generate the dbt files that follow from the contracts, or check them.")
    p.add_argument("--write", action="store_true")
    command("validate", _validate, "Check contracts, ontology, generated files and the lake's tables.")
    p = command(
        "drink-now",
        _drink_now,
        "What to drink first, what may be over, and the bottles of which nobody knows.",
    )
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--style")
    command(
        "reminders", _reminders, "The cellar check for vintages: bottles without one, and what to photograph."
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from .warehouse import WarehouseError

    try:
        return args.run(args)
    except (ValueError, LakeError, WarehouseError, OSError, duckdb.Error) as e:
        print(f"wine-registry {args.command}: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):  # EOFError: a question, and nobody there to answer it
        print(f"wine-registry {args.command}: stopped", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
