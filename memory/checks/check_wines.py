"""int_wine_changes against today's int_wine_claims, run once for each statement on the lines there were by then."""

import pathlib
import random
import sys
from datetime import datetime, timedelta

import duckdb
import jinja2

from wine_registry import contracts, settings

HERE = settings.ROOT
NEW = HERE / "memory/dbt"
VARS = {
    "name_steps": settings.ontology("name_normalisation")["steps"],
    "sources": list(contracts.enum("raw_wine_records", "source")),
}
macros = (HERE / "dbt/macros/text.sql").read_text()


def render(p):
    return jinja2.Environment().from_string(macros + p.read_text()).render(ref=str, var=VARS.get, staged=str)


OLD = render(HERE / "dbt/models/intermediate/int_wine_claims.sql")
CH = render(NEW / "int_wine_changes.sql")
CL = render(NEW / "int_wine_claims.sql")
cols = contracts.load("raw_wine_records").columns


def fresh():
    con = duckdb.connect()
    for t in ("raw_wine_records", "raw_bottle_events", "raw_tasting_notes"):
        con.execute(
            f"CREATE TABLE {t} ({', '.join(f'{chr(34)}{k}{chr(34)} {v}' for k, v in contracts.load(t).columns.items())})"
        )
    con.execute("CREATE TABLE ontology_grape_names (name_norm VARCHAR, grape_id VARCHAR)")
    con.execute(
        "INSERT INTO ontology_grape_names VALUES ('one','g1'),('uno','g1'),('two','g2'),('three','g3')"
    )
    con.execute("CREATE TABLE int_bottle_events AS SELECT * FROM raw_bottle_events")
    return con


def compare(con, label):
    """(1) the claims are the same; (2) each statement's row is what the old model says of the lines up to it."""
    con.execute(f"CREATE OR REPLACE TABLE int_wine_changes AS {CH}")
    con.execute(f"CREATE OR REPLACE TABLE new_claims AS {CL}")
    con.execute(f"CREATE OR REPLACE TABLE old_claims AS {OLD}")
    names = [r[0] for r in con.execute("DESCRIBE old_claims").fetchall()]
    assert set(names) == set(r[0] for r in con.execute("DESCRIBE new_claims").fetchall())
    c = ", ".join(names)
    bad = 0
    d = con.execute(
        f"SELECT count(*) FROM ((SELECT {c} FROM old_claims EXCEPT ALL SELECT {c} FROM new_claims) UNION ALL (SELECT {c} FROM new_claims EXCEPT ALL SELECT {c} FROM old_claims))"
    ).fetchone()[0]
    bad += d
    con.execute("CREATE OR REPLACE TABLE every AS FROM raw_wine_records")
    moments = con.execute(
        "SELECT record_id, wine_id, recorded_at FROM int_wine_changes ORDER BY ALL"
    ).fetchall()
    for rid, w, at in moments:
        con.execute(
            "CREATE OR REPLACE TABLE raw_wine_records AS SELECT * FROM every WHERE wine_id=? AND (recorded_at,record_id)<=(?,?)",
            [w, at, rid],
        )
        x = con.execute(
            f"SELECT count(*) FROM ((SELECT {c} FROM ({OLD}) WHERE wine_id=? EXCEPT ALL SELECT {c} FROM int_wine_changes WHERE record_id=?) UNION ALL (SELECT {c} FROM int_wine_changes WHERE record_id=? EXCEPT ALL SELECT {c} FROM ({OLD}) WHERE wine_id=?))",
            [w, rid, rid, w],
        ).fetchone()[0]
        bad += x
    con.execute("CREATE OR REPLACE TABLE raw_wine_records AS FROM every")
    n = con.execute("SELECT count(*) FROM raw_wine_records").fetchone()[0]
    print(
        label,
        "lines",
        n,
        "rows",
        len(moments),
        "claims",
        con.execute("SELECT count(*) FROM new_claims").fetchone()[0],
        "different",
        bad,
        flush=True,
    )
    return bad


def draw(seed):
    ch = random.Random(seed)
    con = fresh()
    k = 0

    def maybe(f, p=0.5):
        return f() if ch.random() < p else None

    for w in range(12):
        for _ in range(ch.randint(1, 6)):
            k += 1
            grapes = maybe(lambda: ch.sample(["One", "uno", "Two", "Three", "Nobody's"], ch.randint(1, 3)))
            row = dict(
                record_id=f"r{ch.randint(0, 9999):04}-{k}",
                wine_id=f"w{w}",
                recorded_at=datetime(2026, 1, 1) + timedelta(hours=ch.randint(0, 5)),
                source=ch.choice(VARS["sources"]),
                producer=maybe(lambda: ch.choice(["A", "B\u200b", " "])),
                cuvee=maybe(lambda: ch.choice("CD")),
                colour=maybe(lambda: ch.choice(["red", "white"])),
                is_sparkling=maybe(lambda: ch.random() < 0.5),
                vintage=maybe(lambda: ch.randint(2015, 2022)),
                is_nv=maybe(lambda: ch.random() < 0.5, 0.3),
                no_year_on_label=maybe(lambda: ch.random() < 0.5, 0.3),
                peak_start=maybe(lambda: ch.randint(2012, 2030)),
                peak_end=maybe(lambda: ch.randint(2012, 2030)),
                abv=maybe(lambda: 13.0),
                window_override_reason=maybe(lambda: ch.choice("xy")),
                grapes=grapes,
                grape_shares=[ch.choice([50.0, 30.0, None]) for _ in grapes]
                if grapes and ch.random() < 0.5
                else None,
            )
            con.execute(
                f"INSERT INTO raw_wine_records ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                list(row.values()),
            )
    # w0 only from a bottle entered by mistake; w99 only in the event log
    con.execute("INSERT INTO raw_bottle_events (bottle_id, wine_id) VALUES ('b0','w0'),('b99','w99')")
    con.execute("INSERT INTO int_bottle_events (bottle_id, wine_id) VALUES ('b99','w99')")
    return compare(con, f"drawn {seed}")


if __name__ == "__main__":
    bad = sum(draw(s) for s in range(int(sys.argv[1])))
    if len(sys.argv) > 2:
        con = fresh()
        r = pathlib.Path(sys.argv[2])
        for t in ("raw_wine_records", "raw_bottle_events", "raw_tasting_notes"):
            c = contracts.load(t)
            types = "{" + ", ".join(f"'{n}': '{v}'" for n, v in c.columns.items()) + "}"
            path = r / c.custom("lakePath").removeprefix("raw/")
            if any(path.rglob("*.jsonl")):
                con.execute(
                    f"INSERT INTO {t} BY NAME SELECT * EXCLUDE (n) FROM (SELECT *, row_number() OVER (PARTITION BY {', '.join(c.primary_key)} ORDER BY {c.custom('latestBy')} DESC) AS n FROM read_json('{path}/**/*.jsonl', columns={types}, format='newline_delimited', hive_partitioning=false)) WHERE n=1"
                )
        con.execute("INSERT INTO int_bottle_events SELECT * FROM raw_bottle_events")
        bad += compare(con, "a copy of real lines")
    print("bad", bad)
