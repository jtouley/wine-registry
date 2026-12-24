"""The command line: `wine-registry <command>`. `wine-registry <command> --help` says what each takes."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from . import contracts
from .lake import Lake, LakeError

DEFAULT_REMOTE = "jtouley/wine-registry-data"


def _print(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _init(args: argparse.Namespace) -> int:
    lake = Lake()
    lake.root.mkdir(parents=True, exist_ok=True)
    if args.remote:
        lake.connect_remote(args.remote, create=args.create)
        print(f"{lake.root} syncs with the private dataset {args.remote}")
    else:
        print(f"{lake.root} is ready, on this computer only")
    return 0


def _seed(args: argparse.Namespace) -> int:
    from .ingest import cellar

    _print(cellar.seed(Lake(), args.file))
    return 0


def _ingest(args: argparse.Namespace) -> int:
    """Each photo is stored, and read when asked for, by itself: one bad file does not stop the others."""
    from .ingest import cellar, extract

    if args.answer and len(args.photos) > 1:
        raise ValueError("--answer is about the labels of one photo: give that photo alone.")
    lake, extractor, failed = Lake(), extract.default() if args.read_with_api else None, 0
    for path in args.photos:
        try:
            result = cellar.ingest_photo(
                lake,
                path,
                args.role,
                storage_unit=args.storage_unit,
                price=args.price,
                merchant=args.merchant,
                purchase_date=args.purchase_date,
                bottle_id=args.bottle_id,
                answers=dict(args.answer),
                extractor=extractor,
            )
        except (ValueError, OSError) as e:
            failed += 1
            print(f"{path}: {e}", file=sys.stderr)
        else:
            _print({"photo": str(path)} | result)
    if failed < len(args.photos):
        _build(args)
    return 1 if failed else 0


def _build(args: argparse.Namespace) -> int:
    from . import warehouse

    result = warehouse.build(Lake())
    print(f"built: {result}")
    return 0


def _sync(args: argparse.Namespace) -> int:
    lake = Lake()
    if args.pull:
        print(f"{lake.pull()} new raw files")
        return _build(args)
    sync = lake.push(args.message)
    print(f"{sync.commit_url}: {sync.detail}" if sync.commit_url else sync.detail)
    return 0 if sync.commit_url or sync.detail == "nothing to sync" else 1


def _fetch(args: argparse.Namespace) -> int:
    """The text model comes last: without it the datasets are here all the same."""
    from .enrichment import corpora, embeddings, pdo

    lake = Lake()
    if args.what in ("pdo", "all"):
        print(f"pdo: {pdo.fetch(lake)}")
    if args.what in ("corpora", "all"):
        print(f"corpora: {corpora.fetch(lake)}")
    if args.what in ("model", "all"):
        print(f"text model: {embeddings.fetch()}")
    return 0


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

    problems = contracts.file_problems() + ontology.problems()
    problems += [f"{path} is out of date: wine-registry codegen --write" for path in codegen.drift()]
    lake = Lake()
    if (lake.root / "manifest.json").exists():
        with warehouse.connect(lake) as con, tempfile.TemporaryDirectory() as folder:
            raw = contracts.names("raw")
            for name in raw:  # the rules of a mart may compare it with these
                staged = Path(folder) / f"{name}.parquet"
                lake.stage(name, staged)
                con.read_parquet(str(staged)).create(name)
            problems += contracts.broken_rules(con, [*raw, *contracts.names("mart")])
        checked = "contracts, ontology, dbt files and the lake's tables"
    else:
        checked = "contracts, ontology and dbt files (no tables built yet)"
    print("\n".join(problems) if problems else f"ok: {checked}")
    return 1 if problems else 0


def _drink_now(args: argparse.Namespace) -> int:
    from . import queries, warehouse

    lake = Lake()
    warehouse.ensure_fresh(lake)
    for warning in queries.build_warnings(lake):
        print(f"left out: {warning}", file=sys.stderr)
    _print(queries.drink_now(warehouse.connect(lake), limit=args.limit, style=args.style))
    return 0


def _answer(text: str) -> tuple[int, str]:
    label, _, bottle = text.partition("=")
    if not (label.strip().isdecimal() and bottle.strip()):
        raise argparse.ArgumentTypeError(f"{text!r} is not LABEL=BOTTLE, such as 1=new")
    return int(label), bottle.strip()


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
    p = command("ingest", _ingest, "Store photos and, with --read-with-api, read their labels.")
    p.add_argument("photos", nargs="+", type=Path)
    p.add_argument("--role", required=True, choices=contracts.enum("raw_bottle_photos", "photo_role"))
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
        help="send the photos to the Anthropic API to be read, on your own key; without it they are only stored",
    )
    command("build", _build, "Rebuild the tables with dbt and export them when every contract holds.")
    p = command("sync", _sync, "Send new files to the private dataset, or fetch them with --pull.")
    p.add_argument("--pull", action="store_true")
    p.add_argument("--message", default="Sync")
    p = command("fetch", _fetch, "Download the pinned open datasets into the lake, and the text model.")
    p.add_argument("what", nargs="?", default="all", choices=("all", "pdo", "corpora", "model"))
    p = command(
        "vivino-fill", _vivino, "Load Vivino pages into the lake through Firecrawl, within a credit budget."
    )
    p.add_argument(
        "--max-credits", type=int, required=True, help="most Firecrawl credits to spend in this run"
    )
    p = command("codegen", _codegen, "Generate the dbt files that follow from the contracts, or check them.")
    p.add_argument("--write", action="store_true")
    command("validate", _validate, "Check contracts, ontology, generated files and the lake's tables.")
    p = command("drink-now", _drink_now, "What to drink first.")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--style")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from .warehouse import WarehouseError

    try:
        return args.run(args)
    except (ValueError, LakeError, WarehouseError, OSError, duckdb.Error) as e:
        print(f"wine-registry {args.command}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
