"""int_remark_versions, int_taste_remarks and fct_taste_remarks on random remarks against taste.remarks.standing."""

import random
import sys
from datetime import date, datetime, timedelta

import duckdb
import jinja2
import yaml

from wine_registry import contracts, settings
from wine_registry.taste import remarks

HERE = settings.ROOT
P = HERE / "memory"
old = len(sys.argv) > 2


def standing(lines):
    """taste.remarks.standing, with one per first content."""
    remarks.wines = type(
        "W",
        (),
        {
            "latest": staticmethod(
                lambda lake, table: {
                    k: line | {"recorded_at": line["recorded_at"].isoformat()} for k, line in lines.items()
                }
            )
        },
    )
    return remarks.standing(None)


D = date(2026, 1, 1)
T = datetime(2026, 1, 1)
env = jinja2.Environment()
macros = (HERE / "dbt/macros/text.sql").read_text()
vars = {"time_zone": "UTC", "name_steps": []}
sql = {
    n: env.from_string(macros + (P / f"dbt/{n}.sql").read_text()).render(ref=str, var=vars.get)
    for n in ("int_remark_versions", "int_taste_remarks", "fct_taste_remarks")
}
cols = contracts.load("raw_taste_remarks").columns


def draw(ch):
    out = {}
    for i in range(ch.randint(1, 7)):
        by = ch.choice([None, None, "another_person"])
        rep = None
        if out and ch.random() < 0.55:
            e = ch.choice(list(out))
            own = out[e]["said_by"] is None or out[e]["confirmed_on"]
            if not (by and own):
                rep = e
        line = dict.fromkeys(cols) | dict(
            remark_id=f"r{i}",
            recorded_at=T + timedelta(hours=ch.randint(0, 40)),
            said_on=D,
            kind="opinion",
            words=f"w{ch.randint(0, 1)}",
            meant_for="themselves",
            said_by=by,
            replaces=rep,
            taken_back=ch.random() < 0.2,
        )
        if by and ch.random() < 0.4:
            line["confirmed_on"] = D
        line["noted_at"] = line["recorded_at"]
        out[line["remark_id"]] = line
    return out


bad = 0
seen = {}
for seed in range(int(sys.argv[1])):
    lines = draw(random.Random(seed))
    con = duckdb.connect()
    con.execute(
        f"CREATE TABLE raw_taste_remarks ({', '.join(f'{chr(34)}{k}{chr(34)} {v}' for k, v in cols.items())})"
    )
    con.execute(
        "CREATE TABLE int_wine_enriched (wine_id VARCHAR, producer VARCHAR, cuvee VARCHAR, appellation_id VARCHAR, appellation_label VARCHAR, colour VARCHAR); CREATE TABLE raw_bottle_events (bottle_id VARCHAR, wine_id VARCHAR, recorded_at TIMESTAMP); CREATE TABLE int_bottle_states (bottle_id VARCHAR, wine_id VARCHAR, is_current BOOLEAN)"
    )
    for line in lines.values():
        con.execute(
            f"INSERT INTO raw_taste_remarks ({','.join(line)}) VALUES ({','.join('?' * len(line))})",
            list(line.values()),
        )
    for n, s in sql.items():
        con.execute(f"CREATE TABLE {n} AS {s}")
    want = set(standing(lines))
    got = {r for (r,) in con.execute("SELECT remark_id FROM int_taste_remarks").fetchall()}
    fct = {
        r: (s, b)
        for r, s, b in con.execute("SELECT remark_id,status,replaced_by FROM fct_taste_remarks").fetchall()
    }

    def gone(r):
        return r not in remarks._not_taken_back(None)

    wrong = got != want or set(fct) != set(lines)
    for r, (s, b) in fct.items():
        seen[s] = seen.get(s, 0) + 1
        line = lines[r]
        own = bool(remarks._is_own(line))
        ok = {
            "stands": r in want and own and b is None,
            "waits": r in want and not own and b is None,
            "taken_back": gone(r) and b is None,
            "replaced": not gone(r) and r not in want and b in want,
            "noted_twice": not gone(r)
            and r not in want
            and b in want
            and (
                lines[b]["words"] == line["words"]
                and line["replaces"] is None
                or line["replaces"] == lines[b]["replaces"] is not None
            ),
        }[s]
        wrong |= not ok
    for q in yaml.safe_load((P / "contracts/fct_taste_remarks.odcs.yaml").read_text())["schema"][0][
        "quality"
    ]:
        wrong |= con.execute(q["query"].replace("{object}", "fct_taste_remarks")).fetchone()[0] > 0
    if wrong:
        bad += 1
        if bad < 3:
            print(seed)
            [
                print(
                    "  ",
                    {
                        k: v
                        for k, v in line.items()
                        if v is not None and k not in ("kind", "meant_for", "said_on", "noted_at")
                    },
                )
                for line in lines.values()
            ]
            print("  got", got, "want", want, fct)
print("bad", bad, seen)
want = {
    p["name"]: p["physicalType"]
    for p in yaml.safe_load((P / "contracts/fct_taste_remarks.odcs.yaml").read_text())["schema"][0][
        "properties"
    ]
}
have = {r[0]: r[1] for r in con.execute("DESCRIBE fct_taste_remarks").fetchall()}
print(
    "columns as in the contract:",
    want == have,
    {k for k in want.keys() | have.keys() if want.get(k) != have.get(k)},
)
