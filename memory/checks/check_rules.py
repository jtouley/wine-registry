"""The sentence that the notes conclude from a rule against what taste.buying says of the same lines, on random statements."""

import random
import sys
import uuid
from datetime import date

import duckdb
import jinja2
import yaml

from wine_registry import contracts, ontology, settings
from wine_registry.taste import buying

HERE = settings.ROOT
P = HERE / "memory"
rnd = random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 1)
N = int(sys.argv[1])
con = duckdb.connect()


def make(n, cols):
    return con.execute(
        f"CREATE TABLE {n} ({', '.join(f'{chr(34)}{k}{chr(34)} {v}' for k, v in cols.items())})"
    )


def prop(f):
    return {p["name"]: p["physicalType"] for p in yaml.safe_load(f.read_text())["schema"][0]["properties"]}


for n in ("dim_storage_unit_history", "dim_preference_history"):
    make(n, prop(P / f"contracts/{n}.odcs.yaml"))
for n in ("fct_buying_habits", "fct_cellar_inventory"):
    make(n, contracts.load(n).columns)
grapes = ["riesling", "chardonnay", "merlot"]
places = ["fr", "fr-champagne", "de"]
con.execute("CREATE TABLE ontology_grapes (grape_id VARCHAR, name VARCHAR)")
con.executemany("INSERT INTO ontology_grapes VALUES (?,?)", [(g, ontology.name("grape", g)) for g in grapes])
rows = {}
day = date(2026, 3, 3)
for _i in range(N):
    sid = str(uuid.UUID(int=rnd.getrandbits(128)))
    lines = []
    pos = 0
    for part in range(1, rnd.randint(1, 3) + 1):
        roles = rnd.choice(
            [
                ["only"],
                ["never"],
                ["within", "only"],
                ["within", "never"],
                ["never", "except"],
                ["within", "never", "except"],
                ["only", "never"],
                ["usually"],
                ["within", "only", "never", "except"],
                ["seldom", "stays"],
            ]
        )
        for role in roles:
            for _ in range(rnd.choice([1, 1, 2, 3])):
                pos += 1
                unknown = rnd.random() < 0.2
                line = dict(
                    place=rnd.choice([None, *places]),
                    grape=rnd.choice([None, *grapes]),
                    colour=rnd.choice([None, "red", "white", "rose"]),
                    is_sparkling=rnd.choice([None, None, True, False]),
                    not_known=None,
                )
                if not any(v is not None for v in line.values()):
                    line["colour"] = "red"
                if unknown:
                    line = dict(place=None, grape=None, colour=None, is_sparkling=None, not_known="Zlatka")
                lines.append(
                    dict(
                        habit_id=str(uuid.uuid4()),
                        statement_id=sid,
                        said_on=day,
                        words="w",
                        part=part,
                        position=pos,
                        habit=role,
                        **line,
                    )
                )
    rows[sid] = lines
    for line in lines:
        r = line | {"place_name": ontology.name("place", line["place"]) if line["place"] else None}
        con.execute(
            f"INSERT INTO fct_buying_habits ({','.join(r)}) VALUES ({','.join('?' * len(r))})",
            list(r.values()),
        )
    con.execute(
        "INSERT INTO dim_preference_history (preference_id,statement_id,valid_from,is_current,kind,words,said_on) VALUES (?,?,?,true,'buying','w',?)",
        [sid, sid, day, day],
    )
macros = (HERE / "dbt/macros/text.sql").read_text() + (P / "dbt/macros/notes.sql").read_text()
sql = (
    jinja2.Environment()
    .from_string(macros + (P / "dbt/int_notes_on_buying.sql").read_text())
    .render(ref=str, staged=str, var={"time_zone": "UTC", "as_of": "2026-06-01"}.get)
)
got = {m[0].split("/")[1]: b for m, b in con.execute(f"SELECT made_from, body FROM ({sql})").fetchall()}
wrong = 0
some = 0
for sid, lines in rows.items():
    said = [r.said for r in buying.rules_of(lines)]
    some += bool(said)
    want = " ".join(
        (s[0].upper() + s[1:])
        .replace("you buy", "they buy")
        .replace("you never", "they never")
        .replace("You ", "They ")
        + "."
        for s in said
    )
    con_ = next((line for line in got[sid].split("\n") if line.startswith("Concluded")), "")
    mine = (
        con_.removeprefix("Concluded from it: ").split(" That limits what is suggested")[0]
        if "That limits" in con_
        else ""
    )
    if mine != want:
        wrong += 1
        if wrong < 4:
            print("mine", mine, "\nwant", want, "\n")
print(N, "statements,", some, "with a rule,", wrong, "told otherwise")
