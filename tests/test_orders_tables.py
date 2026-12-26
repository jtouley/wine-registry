"""What the tables show of wine that is on order, after one build: a few invented orders, and a few hundred bottles whose
events are drawn at random, for which Python and SQL must say the same."""

import json
import random
import shutil
import uuid
from datetime import date, datetime, timedelta

import pytest

from wine_registry import contracts, settings, warehouse
from wine_registry.enrichment import embeddings
from wine_registry.ingest import cellar, change, orders, wines
from wine_registry.ingest.fields import BOUGHT, PLACE
from wine_registry.lake import Lake

pytestmark = pytest.mark.dbt
DAY = settings.today() - timedelta(days=30)
RIDGE = {"producer": "Domaine Imaginaire", "appellation_label": "Chablis", "vintage": 2023}
SHORE = {"producer": "Cantina Inesistente", "appellation_label": "Planet of Nobody"}
KINDS = (
    "ordered",
    "acquired",
    "moved",
    "corrected",
    "opened",
    "consumed",
    "gifted",
    "cancelled",
    "arrived_broken",
)
WEIGHTS = (5, 5, 3, 3, 2, 2, 1, 2, 1)
START = datetime(2026, 3, 1, 12)
BOTTLES = 400
# Made from the outside sources alone, of which this lake has none.
OUTSIDE = {
    "dim_reference_wines",
    "mart_review_words",
    "mart_wine_embeddings",
    "mart_wine_names",
    "mart_wine_words",
}


def drawn(chance, recorded):
    """The events of one bottle, in any order and with any dates that a line may have, and some written again."""
    bottle_id, order_id = (str(uuid.UUID(int=chance.getrandbits(128))) for _ in range(2))
    lines = []
    for kind in chance.choices(KINDS, WEIGHTS, k=chance.randint(1, 7)):
        lines.append(one(chance, kind, order_id) | {"bottle_id": bottle_id, "recorded_at": next(recorded)})
    if chance.random() < 0.04:
        lines.append(
            one(chance, change.MISTAKE, None) | {"bottle_id": bottle_id, "recorded_at": next(recorded)}
        )
    if chance.random() < 0.2:
        again = chance.choice(lines)
        kept = {k: again[k] for k in ("event_id", "bottle_id")}
        lines.append(kept | {"event_type": "corrected", "occurred_at": START, "recorded_at": next(recorded)})
    return lines


def one(chance, kind, order_id):
    line = {"event_id": str(uuid.UUID(int=chance.getrandbits(128))), "event_type": kind}
    line["occurred_at"] = START + timedelta(days=chance.randint(0, 4))
    if kind in ("ordered", "acquired") or (kind == "corrected" and chance.random() < 0.4):
        line["wine_id"] = f"drawn-{chance.randint(1, 5)}"
    if kind == "ordered" or (kind == "acquired" and chance.random() < 0.6):
        line["order_id"] = order_id
    dated = kind in ("moved", "corrected", change.MISTAKE) or (kind == "acquired" and "order_id" not in line)
    if not dated and chance.random() < 0.25:
        line["occurred_at"] = None
    stated = {
        "purchase_price_usd": 20.0 + chance.randint(0, 9),
        "shipping_usd": 1.25,
        "duties_usd": 0.5 * chance.randint(0, 3),
        "merchant": chance.choice(("Example Wine Shop", "Invented Cellars")),
        "purchase_date": (START + timedelta(days=chance.randint(0, 2))).date(),
        "expected_arrival": chance.choice(("2027", "2027-04", "2027-04-01")),
    }
    if kind in ("acquired", "moved", "corrected"):
        stated |= {"storage_unit": chance.choice(contracts.enum("raw_bottle_events", "storage_unit"))}
        stated |= {"rack_slot": str(chance.randint(1, 9)), "storage_temp_c": 8.0 + chance.randint(0, 6)}
    return line | {k: v for k, v in stated.items() if chance.random() < 0.3}


def add_drawn(lake, seed):
    chance = random.Random(seed)
    recorded = iter([START + timedelta(days=9, seconds=n) for n in range(BOTTLES * 9)])
    drawn_lines = [line for _ in range(BOTTLES) for line in drawn(chance, recorded)]
    chance.shuffle(drawn_lines)
    seen, first, later = set(), [], []
    for line in sorted(drawn_lines, key=lambda line: line["recorded_at"]):
        (later if line["event_id"] in seen else first).append(line)
        seen.add(line["event_id"])
    lake.append("raw_bottle_events", first)
    lake.append("raw_bottle_events", later)


class Told:
    """The lake, its tables, and the bottles of the invented orders by what became of them."""

    def __init__(self, root):
        self.lake, self.named = Lake(root / "lake"), {}
        self.lake.root.mkdir()
        self._orders(root)
        self._by_hand()
        add_drawn(self.lake, seed=20)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(embeddings, "fetch", self._no_model)
            patch.setattr(embeddings, "_model", self._no_model)
            warehouse.build(self.lake)
        with warehouse.connect(self.lake) as con:
            self.tables = {
                name: con.sql(f"FROM {name}").to_arrow_table().to_pylist()
                for name in contracts.names("mart")
                if name not in OUTSIDE
            }
        self.python, self.left_out = change.replayed(
            wines.latest(self.lake, "raw_bottle_events").values(), {}
        )

    @staticmethod
    def _no_model():
        raise embeddings.ModelMissing("no model in a test")

    def _orders(self, root):
        lake = self.lake
        self.named["own"] = cellar.add_bottle(lake, **RIDGE, price=21)["bottle_id"]
        stated = (RIDGE | {"bottles": 7, "price": 20}, SHORE | {"bottles": 2, "price_for_all": 33.33})
        said = {
            "merchant": "Example Wine Shop",
            "expected_arrival": "2099-03",
            "shipping": 25,
            "duties": 4.99,
        }
        done = orders.add_order(lake, stated, ordered_on=DAY, **said)
        ridge, shore = done["wines"]
        self.shore = shore["bottle_ids"]
        meant = {"order_id": done["order_id"], "wine_id": ridge["wine_id"], "bottles": 1}

        def one_of_them(step, **said):
            """One more, also when some are on record for that day."""
            known = step(lake, **meant, **said, dry_run=True).get("on_record")
            [bottle_id] = step(lake, **meant, **said, besides=known)["bottles"]
            return bottle_id

        came, today = orders.record_arrival, {"arrived_on": settings.today()}
        cellar.update_bottle(lake, min(ridge["bottle_ids"]), price=19)
        self.named["corrected"] = one_of_them(came, **today)
        self.named["came"] = one_of_them(came, **today, storage_unit="walk_in_cellar")
        self.named["came_as_another"] = one_of_them(came, instead={"vintage": 2022})
        self.named["broken"] = one_of_them(came, broken=1, arrived_on=DAY)
        self.named["cancelled"] = one_of_them(orders.cancel_order)
        self.named["moved"], self.named["waiting"] = {*ridge["bottle_ids"]} - {*self.named.values()}
        called_off = {"producer": "Weingut Erfunden", "appellation_label": "Planet of Nowhere", "bottles": 1}
        off = orders.add_order(lake, [called_off], ordered_on=DAY)["order_id"]
        orders.cancel_order(lake, order_id=off)
        self._two_computers(root)
        # When it is to arrive was said of each of these, and has passed for two of them.
        for name, day, expected in (
            ("late", DAY, (DAY + timedelta(days=2)).isoformat()),
            ("years_late", date(2020, 2, 1), "2020"),
            ("this_month", DAY, f"{settings.today():%Y-%m}"),
        ):
            wine = {"producer": f"Bodega {name}", "appellation_label": "Rioja", "bottles": 2}
            answer = orders.add_order(lake, [wine], ordered_on=day, expected_arrival=expected)
            self.named[name] = answer["order_id"]

    def _two_computers(self, root):
        """Two bottles arrived on this one, and were cancelled on the other."""
        done = orders.add_order(self.lake, [RIDGE | {"bottles": 2}], ordered_on=DAY - timedelta(days=1))
        other = Lake(root / "other")
        shutil.copytree(self.lake.root, other.root)
        arrived = orders.record_arrival(
            self.lake, order_id=done["order_id"], arrived_on=DAY + timedelta(days=9)
        )
        orders.cancel_order(other, order_id=done["order_id"], cancelled_on=DAY + timedelta(days=3))
        shutil.copytree(other.root / "raw", self.lake.root / "raw", dirs_exist_ok=True)
        self.named["disputed"], self.named["settled"] = arrived["bottles"]
        orders.take_back(self.lake, [self.named["settled"]], "cancelled", confirmed=True)

    def _by_hand(self):
        """Lines that no function here writes: a bottle moved while on order, days that cross, and a line of before."""
        self._lines("moved", moved=9, opened=9)
        self._lines("crossed", ordered=2, acquired=1)
        self._lines("undated", ordered=1, cancelled=2, acquired=None)
        self._lines("patient", ordered=1, corrected=2, acquired=4)
        self._lines("early", ordered=1, acquired=4, opened=3)
        self.named["old"] = str(uuid.uuid4())
        old = {"event_id": str(uuid.uuid4()), "bottle_id": self.named["old"], "event_type": "acquired"}
        old |= {"wine_id": "old", "occurred_at": START.isoformat(), "recorded_at": START.isoformat()}
        path = self.lake.files("raw_bottle_events")[0]
        (path.parent / "000000000000-0000000a.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")

    def _lines(self, name, **days):
        """One event of each kind, so many days after START, or on a day nobody named."""
        bottle_id = self.named.setdefault(name, str(uuid.uuid4()))
        for kind, day in days.items():
            line = {
                "event_id": str(uuid.uuid4()),
                "bottle_id": bottle_id,
                "event_type": kind,
                "recorded_at": START,
            }
            line |= {"occurred_at": None if day is None else START + timedelta(days=day)}
            line |= {"wine_id": name, "order_id": bottle_id} if kind in ("ordered", "acquired") else {}
            self.lake.append("raw_bottle_events", [line])

    def rows(self, table, **where):
        return [r for r in self.tables[table] if all(r[k] == v for k, v in where.items())]

    def asked(self, name):
        """The kinds of item in the queue about one bottle, and the words about its events."""
        items = self.rows("mart_review_queue", bottle_id=self.named[name])
        return {i["kind"]: i["detail"] for i in items}


@pytest.fixture(scope="module")
def told(tmp_path_factory):
    return Told(tmp_path_factory.mktemp("orders"))


def test_python_and_the_tables_say_the_same_of_every_bottle(told):
    columns = ("status", "wine_id", "order_id", "expected_arrival", "storage_temp_basis", *PLACE, *BOUGHT)
    current = {r["bottle_id"]: r for r in told.rows("fct_cellar_inventory", is_current=True)}
    kept = {i: {c: change.as_kept(row[c]) for c in columns} for i, row in current.items()}
    assert kept == {i: {c: bottle[c] for c in columns} for i, bottle in told.python.items()}
    said = {bottle["status"] for bottle in told.python.values()}
    assert {"on_order", "in_cellar", "opened", "consumed", "cancelled", "arrived_broken"} <= said, (
        "all were drawn"
    )


def test_python_and_the_tables_leave_out_the_same_events_and_ask_about_each(told):
    events = wines.latest(told.lake, "raw_bottle_events").values()
    taken_back = {e["bottle_id"] for e in events if e["event_type"] == change.MISTAKE}
    assert taken_back
    counted = {r["event_id"] for r in told.tables["fct_cellar_inventory"]}
    left_out = {e["event_id"] for e in events if e["bottle_id"] not in taken_back} - counted
    assert left_out == told.left_out and len(left_out) > 50
    asked = " ".join(r["detail"] for r in told.rows("mart_review_queue", kind="contradictory_event"))
    assert not [event_id for event_id in left_out if event_id not in asked]


def test_a_bottle_is_counted_in_the_cellar_once_it_arrived_and_on_order_until_then(told):
    here = {i for i, b in told.python.items() if b["status"] in change.HERE}
    awaited = {i for i, b in told.python.items() if b["status"] == "on_order"}
    assert here and awaited
    for table in ("mart_cellar_current", "mart_drink_now"):
        assert {r["bottle_id"] for r in told.tables[table]} == here
    assert {r["bottle_id"] for r in told.tables["mart_on_order"]} == awaited
    came = {b["wine_id"] for b in told.python.values() if b["status"] not in change.NEVER_HERE}
    [palate] = told.tables["mart_palate"]
    assert (palate["basis"], palate["wines_used"]) == ("cold_start", len(came)), (
        "only what was here says what they like"
    )


def test_what_is_on_order_is_listed_with_its_wine_and_since_when(told):
    [row] = told.rows("mart_on_order", bottle_id=told.named["waiting"])
    assert (row["display_name"], row["appellation"], row["country"]) == (
        "2023 Domaine Imaginaire Chablis", "Chablis", "France",
    )  # fmt: skip
    assert (row["ordered_on"], row["expected_arrival"], row["merchant"]) == (
        DAY,
        "2099-03",
        "Example Wine Shop",
    )
    assert row["purchase_price_usd"] == 20
    assert row["shipping_usd"] in (2.77, 2.78) and row["duties_usd"] in (0.55, 0.56)
    whole = [
        r
        for r in told.tables["fct_cellar_inventory"]
        if r["event_type"] == "ordered" and r["order_id"] == row["order_id"]
    ]
    assert (
        round(sum(r["shipping_usd"] for r in whole), 2) == 25
        and round(sum(r["duties_usd"] for r in whole), 2) == 4.99
    )
    assert sorted(r["purchase_price_usd"] for r in whole)[-2:] == [20, 20]
    [listed] = [o for o in orders.on_order(told.lake)["orders"] if o["order_id"] == row["order_id"]]
    assert {b for wine in listed["wines"] for b in wine["bottle_ids"]} == {
        told.named["waiting"],
        told.named["moved"],
        *told.shore,
    }


def test_nobody_is_asked_for_the_place_photo_price_or_year_of_what_is_on_order(told):
    awaited = {r["bottle_id"]: r["wine_id"] for r in told.tables["mart_on_order"]}
    about = {r["kind"] for r in told.tables["mart_review_queue"] if r["bottle_id"] in awaited}
    assert about == {"contradictory_event"}
    [shore] = {awaited[bottle_id] for bottle_id in told.shore}
    assert [r["kind"] for r in told.rows("mart_review_queue", wine_id=shore)] == ["unmatched_appellation"]
    asked = " ".join(r["detail"] for r in told.tables["mart_review_queue"])
    assert "Planet of Nowhere" not in asked, "nor for the place of a wine whose order was cancelled"
    assert told.asked("came").keys() == {"no_photo"}, "once it is here, it is asked about like any other"
    assert told.asked("corrected").keys() == {"no_photo", "unplaced_bottle"}
    assert told.asked("cancelled") == told.asked("broken") == {}


def test_the_history_of_a_bottle_shows_the_order_and_what_came(told):
    def history(name):
        found = told.rows("fct_cellar_inventory", bottle_id=told.named[name])
        return [(r["event_type"], r["status"]) for r in sorted(found, key=lambda r: r["event_seq"])]

    ordered, acquired = ("ordered", "on_order"), ("acquired", "in_cellar")
    assert history("came") == [ordered, acquired]
    assert history("came_as_another") == [ordered, acquired, ("corrected", "in_cellar")]
    assert history("broken") == [ordered, ("arrived_broken", "arrived_broken")]
    assert history("cancelled") == [ordered, ("cancelled", "cancelled")]
    assert history("settled") == [ordered, acquired, ("corrected", "in_cellar")]
    assert history("moved") == [ordered]
    [came] = told.rows("mart_cellar_current", bottle_id=told.named["came_as_another"])
    assert came["vintage"] == 2022 and came["purchase_price_usd"] == 20 and came["shipping_usd"] > 0
    [when] = told.rows("fct_cellar_inventory", bottle_id=told.named["came_as_another"], event_type="acquired")
    assert when["occurred_at"] is None, "nobody said when"


def test_an_arrival_here_and_a_cancellation_there_are_asked_about(told):
    assert told.python[told.named["disputed"]]["status"] == "in_cellar"
    said = told.asked("disputed")["contradictory_event"]
    assert "2023 Domaine Imaginaire Chablis" in said and "is recorded as cancelled on " in said
    assert f", though it arrived on {DAY + timedelta(days=9)}" in said
    assert "Did the bottle come? Until somebody says otherwise it arrived" in said
    assert "contradictory_event" not in told.asked("settled"), "one of the two was taken back"


def test_what_happens_to_a_bottle_on_order_is_left_out_and_asked_about(told):
    said = told.asked("moved")["contradictory_event"]
    assert said.count("though it has not arrived") == 2 and "Record that it arrived" in said


def test_days_that_cross_are_asked_about_and_what_was_corrected_on_order_is_not(told):
    said = told.asked("crossed")["contradictory_event"]
    assert ", before it was ordered on 2026-03-03" in said and "It counts all the same" in said
    said = told.asked("early")["contradictory_event"]
    assert "opened on 2026-03-04" in said and ", before it was acquired on 2026-03-05" in said
    assert ", though it arrived on a day nobody named" in told.asked("undated")["contradictory_event"]
    assert "contradictory_event" not in told.asked("patient")


def test_an_order_that_was_due_is_asked_about_once_and_no_other(told):
    asked = {r["order_id"]: r for r in told.rows("mart_review_queue", kind="overdue_order")}
    ours = {told.named[name] for name in ("late", "years_late")}
    assert ours <= {*asked} and told.named["this_month"] not in asked
    [waiting] = told.rows("mart_on_order", bottle_id=told.named["waiting"])
    assert waiting["order_id"] not in asked
    row = asked[told.named["years_late"]]
    assert row["item_id"] == f"overdue_order:{row['order_id']}" and row["severity"] == "check"
    assert row["detail"].startswith(
        "2 bottles on order since 2020-02-01 (Bodega years_late Rioja) should have come by 2020-12-31."
    )
    assert f"by {DAY + timedelta(days=2)}. Did they?" in asked[told.named["late"]]["detail"]


def test_a_line_that_is_older_than_orders_is_read_as_a_bottle_that_was_not_ordered(told):
    [row] = told.rows("mart_cellar_current", bottle_id=told.named["old"])
    assert (row["status"], row["shipping_usd"], row["duties_usd"]) == ("in_cellar", None, None)
    [row] = told.rows("fct_cellar_inventory", bottle_id=told.named["old"])
    assert (row["order_id"], row["expected_arrival"]) == (None, None)


def test_a_build_over_a_lake_of_a_newer_version_says_to_update(lake, monkeypatch):
    monkeypatch.setattr(embeddings, "_model", Told._no_model)
    monkeypatch.setattr(embeddings, "fetch", Told._no_model)
    cellar.add_bottle(lake, **RIDGE)
    [path] = lake.files("raw_bottle_events")
    newer = json.loads(path.read_text(encoding="utf-8")) | {"event_id": "later", "event_type": "teleported"}
    path.with_name("235959999999-0000000a.jsonl").write_text(json.dumps(newer) + "\n", encoding="utf-8")
    with pytest.raises(warehouse.WarehouseError) as error:
        warehouse.build(lake)
    assert str(error.value) == (
        "the build failed:\nthis lake was written by a newer version of wine-registry: update this one first"
        " (raw_bottle_events: event_type)"
    )
