"""`dbt build`, run in a process of its own: an MCP server talks over stdout, where dbt would print."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from . import contracts, settings

DBT_SECONDS = 600.0
KEEPS = "_keeps_its_contract"  # the end of the name of every test codegen.py writes


class DbtFailed(RuntimeError):
    """dbt did not finish, or a rule broke. The message names the rules, with the rows that break them."""


@dataclass(frozen=True)
class Dbt:
    """What every run of one build has in common."""

    folder: Path  # where dbt runs, and looks for the staged files
    variables: Mapping[str, Any]  # described in dbt/dbt_project.yml
    lock: int  # of the build. dbt holds it too: when this process is stopped dbt goes on, and the next build has to wait

    def build(
        self,
        database: Path,
        *selection: str,
        target: str = "tables",
        env: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Build and test the selected models in `database`; returns what dbt says of each model and test."""
        results = self.folder / target / "run_results.json"
        results.unlink(missing_ok=True)
        command = [sys.executable, "-P", "-m", "dbt.cli.main", "build"]
        command += ["--no-use-colors", "--log-level-file", "warn", "--target", target]
        command += ["--project-dir", str(settings.DBT), "--profiles-dir", str(settings.DBT)]
        command += ["--target-path", str(results.parent), "--log-path", str(self.folder / "logs")]
        command += ["--vars", json.dumps(self.variables), *selection]
        try:
            done = subprocess.run(
                command,
                cwd=self.folder,
                env=os.environ | {"WINE_REGISTRY_DB": str(database), "DO_NOT_TRACK": "1"} | dict(env or {}),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=DBT_SECONDS,
                pass_fds=(self.lock,),
            )
        except subprocess.TimeoutExpired as e:
            raise DbtFailed(f"dbt did not finish in {DBT_SECONDS:.0f} seconds") from e
        if done.returncode:
            unknown = f"dbt ended with code {done.returncode} and gave no reason; its log is .build/logs/dbt.log in the lake"
            reasons = self._reasons(results, database, done.stdout) or [unknown]
            raise DbtFailed("\n".join(["the build failed:", *reasons]))
        return json.loads(results.read_text(encoding="utf-8"))["results"]

    def _reasons(self, results: Path, database: Path, output: str) -> list[str]:
        """What broke: the contract rules by name with their row counts, and dbt's own words for anything else."""
        if not results.exists():
            return output.strip().splitlines()[-15:]
        bad = [
            r
            for r in json.loads(results.read_text(encoding="utf-8"))["results"]
            if r["status"] in ("fail", "error")
        ]
        tables, reasons = [], []
        for result in bad:
            name = result["unique_id"].split(".")[2]
            if result["status"] == "fail" and name.endswith(KEEPS):
                tables.append(name.removesuffix(KEEPS))
            else:
                reasons.append(f"{name}: {result['message']}")
        if tables:
            with duckdb.connect(str(database), read_only=True) as con:
                # Where the views find the staged files, as dbt did.
                con.execute("SET file_search_path = ?", [str(self.folder)])
                if newer := _unknown_values(con, tables):
                    return [f"{contracts.NEWER} ({', '.join(newer)})"]
                reasons += contracts.broken_rules(con, sorted(tables))
        return reasons


def _unknown_values(con: duckdb.DuckDBPyConnection, tables: Iterable[str]) -> list[str]:
    """The columns in which a line of the lake has a value that this version does not know (contracts.unknown_values)."""
    checks = [c for t in tables if t in contracts.names("raw") for c in contracts.checks(t)]
    told = [c for c in checks if c.id.endswith("_allowed_values")]
    return [
        f"{c.table}: {c.id.removesuffix('_allowed_values')}"
        for c in told
        if con.execute(c.sql).fetchall() != [(0,)]
    ]
