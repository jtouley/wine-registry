"""int_preference_changes on statements drawn at random, against a plain replay day by day."""

import random
import sys
from datetime import date, datetime, timedelta

import duckdb
import jinja2

from wine_registry import contracts, settings

HERE = settings.ROOT
P = HERE / "memory"
spec = {n: contracts.load(n).columns for n in ("raw_buying_habits", "raw_taste_remarks")}
macros = (HERE / "dbt/macros/text.sql").read_text()
sql = (
    jinja2.Environment()
    .from_string(macros + (P / "dbt/int_preference_changes.sql").read_text())
    .render(ref=str, var={"time_zone": "UTC"}.get)
)
versions = (
    jinja2.Environment()
    .from_string(macros + (P / "dbt/int_remark_versions.sql").read_text())
    .render(ref=str, var={"time_zone": "UTC", "name_steps": []}.get)
)
D0 = date(2026, 1, 1)
SAME = ("kind", "words", "said_on", "by")  # what makes two opinions one


def drawn(ch, i, said):
    """One statement: a rule for buying or an opinion, which can take the place of earlier ones."""
    kind = ch.choice(["buying", "buying", "opinion"])
    is_buying = kind == "buying"
    day = D0 + timedelta(days=ch.randint(0, 12 if is_buying else 1))
    noted = datetime(2026, 1, 20) + timedelta(hours=i)
    same = [s["id"] for s in said if s["kind"] == kind]
    s = dict.fromkeys(("by", "yes", "until", "back")) | {
        "id": f"s{i}",
        "kind": kind,
        "said_on": day if is_buying or ch.random() > 0.2 else None,
        "noted": noted,
        "rec": noted,
        "ask": False,
        "replaces": ch.sample(same, k=min(len(same), ch.choice([0, 1, 1, 2] if is_buying else [0, 1]))),
        "words": f"b{i}" if is_buying else f"w{ch.randint(0, 1)}",
    }
    if ch.random() < 0.25:
        s |= {"by": "another assistant", "ask": True}
        if ch.random() < 0.6:
            s |= {"yes": day + timedelta(days=ch.randint(0, 5)), "ask": False}
    if is_buying and ch.random() < 0.25:
        s["until"] = day + timedelta(days=ch.randint(0, 9))
    if ch.random() < 0.3:
        s |= {"back": day + timedelta(days=ch.randint(0, 12)), "rec": noted + timedelta(days=1)}
    return s


def draw(ch):
    said = []
    for i in range(ch.randint(1, 7)):
        said.append(drawn(ch, i, said))
    return said


class Replay:
    """The rules once more, in the plainest way: what stands at the end of every day."""

    def __init__(self, said):
        self.said = {s["id"]: s for s in said}
        self.st = {i: s for i, s in self.said.items() if not s["ask"]}

    def began(self, i):
        s = self.st[i]
        return s["yes"] or s["said_on"] or s["noted"].date()

    def back(self, i):
        """The day it was taken back: by its own line, or by a later one on the same words."""
        s = self.st[i]
        if s["back"] or s["kind"] == "buying":
            return s["back"]
        same = [t for t in self.said.values() if t["back"] and all(t[k] == s[k] for k in SAME)]
        later = [t for t in same if t["rec"] >= s["rec"]]
        return max(later, key=lambda t: t["rec"])["back"] if later else None

    def alive(self, day):
        def is_gone(i):
            return self.back(i) and max(self.back(i), self.began(i)) <= day

        return [i for i in self.st if self.began(i) <= day and not is_gone(i)]

    def first_words(self, i):
        """What an opinion goes back to, whoever said it and whatever became of it."""
        while self.said[i]["replaces"]:
            i = self.said[i]["replaces"][0]
        return tuple(self.said[i][k] for k in SAME)

    def families(self, alive, links):
        family = {i: i if self.st[i]["kind"] == "buying" else self.first_words(i) for i in alive}
        for a, b in links:
            if self.st[a]["kind"] == "buying":
                one, other = family[a], family[b]
                family = {i: one if f == other else f for i, f in family.items()}
        return family

    def standing(self, day):
        alive = self.alive(day)
        links = {(i, e) for i in alive for e in self.st[i]["replaces"] if e in alive}
        family, ended = self.families(alive, links), {e for _, e in links}
        by_time = sorted(set(alive) - ended, key=lambda i: (self.st[i]["rec"], i))
        latest = {family[i]: i for i in by_time}.values()
        return {i for i in latest if not (self.st[i]["until"] and self.st[i]["until"] < day)}


def replay(said):
    """The days on which each statement stood, without a break."""
    rules, seen, out = Replay(said), {}, []
    for day in (D0 + timedelta(days=n) for n in range(60)):
        now = rules.standing(day)
        out += [(i, seen.pop(i), day) for i in set(seen) - now]
        seen |= {i: day for i in now - set(seen)}
    return sorted(out + [(i, d, None) for i, d in seen.items()], key=str)


bad = 0
seen = {}
for seed in range(int(sys.argv[1])):
    ch = random.Random(seed)
    said = draw(ch)
    con = duckdb.connect()
    for n, c in spec.items():
        con.execute(f"CREATE TABLE {n} ({', '.join(f'{chr(34)}{k}{chr(34)} {v}' for k, v in c.items())})")
    for s in said:
        row = dict(
            recorded_at=s["rec"],
            noted_at=s["noted"],
            said_on=s["said_on"],
            words=s["words"],
            said_by=s["by"],
            confirmed_on=s["yes"],
            taken_back=s["back"] is not None,
            taken_back_on=s["back"],
        )
        if s["kind"] == "buying":
            for part in range(ch.randint(1, 2)):
                r = row | dict(
                    habit_id=f"{s['id']}-{part}",
                    statement_id=s["id"],
                    until=s["until"],
                    to_confirm="?" if s["ask"] else None,
                    replaces=s["replaces"],
                )
                con.execute(
                    f"INSERT INTO raw_buying_habits ({','.join(r)}) VALUES ({','.join('?' * len(r))})",
                    list(r.values()),
                )
        else:
            r = row | dict(
                remark_id=s["id"],
                kind="opinion",
                meant_for="themselves",
                replaces=(s["replaces"] or [None])[0],
            )
            con.execute(
                f"INSERT INTO raw_taste_remarks ({','.join(r)}) VALUES ({','.join('?' * len(r))})",
                list(r.values()),
            )
    con.execute(
        "CREATE TABLE int_wine_enriched (wine_id VARCHAR, producer VARCHAR, cuvee VARCHAR, appellation_id VARCHAR, appellation_label VARCHAR, colour VARCHAR); CREATE TABLE raw_bottle_events (bottle_id VARCHAR, wine_id VARCHAR, recorded_at TIMESTAMP); CREATE TABLE int_bottle_states (bottle_id VARCHAR, wine_id VARCHAR, is_current BOOLEAN)"
    )
    con.execute(f"CREATE TABLE int_remark_versions AS {versions}")
    con.execute(f"CREATE TABLE c AS {sql}")
    got = sorted(con.execute("SELECT statement_id, valid_from, holds_until FROM c").fetchall(), key=str)
    want = replay(said)
    for (k,) in con.execute("SELECT ended_because FROM c").fetchall():
        seen[k] = seen.get(k, 0) + 1
    over = con.execute(
        "SELECT count(*) FROM c a JOIN c b ON a.preference_id=b.preference_id AND a.place<b.place AND coalesce(a.holds_until,DATE '9999-01-01')>b.valid_from"
    ).fetchone()[0]
    odd = con.execute(
        "SELECT count(*) FROM c WHERE (holds_until IS NULL)<>(ended_because IS NULL) OR (ended_because IS NOT DISTINCT FROM 'replaced')<>(replaced_by IS NOT NULL)"
    ).fetchone()[0]
    if got != want or over or odd:
        bad += 1
        if bad < 4:
            print(seed, "over", over, "odd", odd)
            [print("  ", s) for s in said]
            print("  got", got)
            print("  want", want)
            print(
                con.execute(
                    "select statement_id,preference_id,place,ended_because,replaced_by from c order by 2,3"
                ).fetchall()
            )
print("bad", bad, seen)
