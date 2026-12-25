"""int_taste_remarks as it is in #58 against the one made from int_remark_versions, row by row, on random remarks about wines."""

import random
import sys
from datetime import date, datetime, timedelta

import duckdb
import jinja2

from wine_registry import contracts, settings

HERE = settings.ROOT
P = HERE / "memory"
env = jinja2.Environment()
macros = (HERE / "dbt/macros/text.sql").read_text()
v = {"time_zone": "UTC", "name_steps": []}


def ren(f, **r):
    return env.from_string(macros + f.read_text()).render(ref=lambda n: r.get(n, n), var=v.get)


theirs = ren(HERE / "dbt/models/intermediate/int_taste_remarks.sql")
ver = ren(P / "dbt/int_remark_versions.sql")
mine = ren(P / "dbt/int_taste_remarks.sql")
cols = contracts.load("raw_taste_remarks").columns
D = date(2026, 1, 1)
T = datetime(2026, 1, 1)
bad = 0
corr = 0
for seed in range(int(sys.argv[1])):
    ch = random.Random(seed)
    con = duckdb.connect()
    out = {}
    con.execute(
        f"CREATE TABLE raw_taste_remarks ({', '.join(f'{chr(34)}{k}{chr(34)} {t}' for k, t in cols.items())})"
    )
    con.execute(
        "CREATE TABLE int_wine_enriched AS SELECT * FROM (VALUES ('w1','A','x','p','P','red'),('w2','A','x','p','P','red'),('w3','B','y','p','P','red')) t(wine_id,producer,cuvee,appellation_id,appellation_label,colour)"
    )
    con.execute(
        "CREATE TABLE raw_bottle_events AS SELECT * FROM (VALUES ('b1','w1',TIMESTAMP '2026-01-01'),('b2','w3',TIMESTAMP '2026-01-01')) t(bottle_id,wine_id,recorded_at); CREATE TABLE int_bottle_states AS SELECT 'b1' bottle_id, 'w2' wine_id, true is_current"
    )
    for i in range(ch.randint(2, 8)):
        by = ch.choice([None, None, None, "another_person"])
        rep = None
        if out and ch.random() < 0.5:
            e = ch.choice(list(out))
            if not (by and out[e]["said_by"] is None):
                rep = e
        kind, about, name, anyv = ch.choice(
            [
                ("wine", ["w1"], None, ch.choice([None, True])),
                ("wine", ["w2"], None, None),
                ("wine", ["w3", "w1"], None, None),
                ("bottle", [ch.choice(["b1", "b2"])], None, None),
                ("winery", ["A"], None, None),
                (None, None, "some name", None),
                (None, None, None, None),
            ]
        )
        t = T + timedelta(hours=ch.randint(0, 40))
        line = dict.fromkeys(cols) | dict(
            remark_id=f"r{i}",
            recorded_at=t + timedelta(hours=ch.choice([0, 0, 5])),
            noted_at=t,
            said_on=D,
            kind="opinion",
            words=f"w{ch.randint(0, 1)}",
            meant_for="themselves",
            said_by=by,
            replaces=rep,
            taken_back=ch.random() < 0.12,
            about_kind=kind,
            about=about,
            about_name=name,
            any_vintage=anyv,
            corrects=ch.sample(list(out), k=1) if out and not by and ch.random() < 0.5 else None,
        )
        out[f"r{i}"] = line
        con.execute(
            f"INSERT INTO raw_taste_remarks ({','.join(line)}) VALUES ({','.join('?' * len(line))})",
            list(line.values()),
        )
    con.execute(f"CREATE TABLE a AS {theirs}")
    con.execute(f"CREATE TABLE int_remark_versions AS {ver}")
    con.execute(f"CREATE TABLE b AS {mine}")
    n = (
        con.execute(
            "SELECT count(*) FROM ((SELECT * FROM a EXCEPT ALL BY NAME SELECT * FROM b) UNION ALL BY NAME (SELECT * FROM b EXCEPT ALL BY NAME SELECT * FROM a))"
        ).fetchone()[0]
        if False
        else None
    )
    ca = [r[0] for r in con.execute("DESCRIBE a").fetchall()]
    cb = [r[0] for r in con.execute("DESCRIBE b").fetchall()]
    ra = sorted(map(repr, con.execute(f"SELECT {','.join(ca)} FROM a").fetchall()))
    rb = sorted(map(repr, con.execute(f"SELECT {','.join(ca)} FROM b").fetchall()))
    corr += con.execute("SELECT count(corrected_by) FROM a").fetchone()[0]
    if ra != rb or set(ca) != set(cb):
        bad += 1
        print(seed, set(ca) ^ set(cb)) if bad < 4 else None
print("different", bad, "of", sys.argv[1], "with", corr, "corrected remarks")
