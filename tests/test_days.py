"""The lake's times are UTC, and every day somebody reads is the owner's. On an evening in America UTC is a day ahead, and
on a morning in Japan it is a day behind."""

import io
import re
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from PIL import ExifTags, Image

from wine_registry import connections, finished, pages, provenance, settings
from wine_registry.ingest import cellar, drinking, mistakes, web
from wine_registry.recs import cellar as at_home
from wine_registry.recs import shelf
from wine_registry.taste import telling

WINE = {"producer": "Domaine Imaginaire", "vintage": 2015}
LABEL = {"labels": [WINE | {"legibility": "clear"}], "unread_bottles": 0}


@pytest.fixture(
    params=[
        ("America/New_York", datetime(2026, 1, 16, 2), date(2026, 1, 15)),  # nine in the evening
        ("America/New_York", datetime(2026, 7, 16, 1), date(2026, 7, 15)),  # the same in summer
        ("Asia/Tokyo", datetime(2026, 5, 2, 20), date(2026, 5, 3)),  # five in the morning
    ],
    ids=["New York in winter", "New York in summer", "Tokyo"],
)
def today(request, monkeypatch):
    zone, now, day = request.param
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", zone)
    monkeypatch.setattr(settings, "utcnow", lambda: now)
    return day


def earlier(monkeypatch, **ago):
    """The clock, set back."""
    now = settings.utcnow() - timedelta(**ago)
    monkeypatch.setattr(settings, "utcnow", lambda: now)


@pytest.mark.parametrize("days", [0, 1], ids=["now", "a day without a time"])
def test_what_happened_is_told_with_the_day_it_was_for_them(lake, today, days):
    day = today - timedelta(days=days)
    opened, gone = (cellar.add_bottle(lake, **WINE)["bottle_id"] for _ in range(2))
    cellar.log_tasting(lake, opened, "opened", occurred_at=day)
    with pytest.raises(ValueError, match=f"already open, since {day}"):
        cellar.log_tasting(lake, opened, "opened", occurred_at=day)
    note = cellar.log_tasting(lake, gone, "consumed", occurred_at=day, notes="Chalk.")["note_id"]
    with pytest.raises(ValueError, match=f"consumed on {day}"):
        cellar.log_tasting(lake, gone, "consumed", occurred_at=day, notes="Chalk.")
    assert f"drunk, on {day}" in mistakes.take_back_tasting(lake, note)["question"]


def test_one_evening_is_one_day_and_the_next_noon_another(lake, today, monkeypatch):
    first = cellar.log_drunk_elsewhere(lake, **WINE, notes="The first glass.", occurred_at=today)
    with monkeypatch.context() as clock:
        earlier(clock, hours=3)  # UTC's day was another one, theirs was not
        assert settings.today() == today
        same = cellar.log_drunk_elsewhere(lake, **WINE, notes="The second glass.", occurred_at=today)
    assert same["note_id"] == first["note_id"]
    earlier(monkeypatch, hours=-15)
    other = cellar.log_drunk_elsewhere(lake, **WINE, notes="Another one.", occurred_at=settings.today())
    assert (settings.today() == today) == (other["note_id"] == first["note_id"])


def test_a_photo_of_what_they_drink_comes_twice_on_one_evening(lake, today, monkeypatch):
    def show(**label):
        reading = LABEL | {"labels": [LABEL["labels"][0] | label]}
        return cellar.ingest_photo(lake, None, "front_label", purpose="drinking", reading=reading)

    show()
    earlier(monkeypatch, hours=3)
    [asked] = show(cuvee="Les Essais")["open_labels"]
    assert asked["tastings"][0]["opened_on"] == str(today)
    assert "T" not in str(asked["tastings"][0]["opened_on"]), "no time that somebody could take for theirs"


def test_an_evening_goes_on_past_midnight(lake, monkeypatch):
    """The front of a label at 23:55 and its back at 00:05 are of one bottle, or it is asked. Not so the next noon."""
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", "America/New_York")

    def show(at, **label):
        monkeypatch.setattr(settings, "utcnow", lambda: settings.from_the_clock(at))
        reading = LABEL | {"labels": [LABEL["labels"][0] | label]}
        return cellar.ingest_photo(lake, None, "front_label", purpose="drinking", reading=reading)

    show(datetime(2026, 7, 10, 23, 55))
    [asked] = show(datetime(2026, 7, 11, 0, 5), cuvee="Les Essais")["open_labels"]
    assert asked["tastings"][0]["opened_on"] == "2026-07-10"
    assert not show(datetime(2026, 7, 11, 12), cuvee="Les Essais")["open_labels"]


def test_a_refusal_tells_their_day_too(lake, today):
    bottle_id = cellar.add_bottle(lake, **WINE)["bottle_id"]
    cellar.log_tasting(lake, bottle_id, "opened", occurred_at=today)
    with pytest.raises(ValueError, match=rf"before the bottle was opened \({today} \d\d:\d\d\)"):
        cellar.log_tasting(lake, bottle_id, "consumed", occurred_at=today - timedelta(days=1))
    with pytest.raises(ValueError, match=f"{today + timedelta(days=1)} is still to come"):
        cellar.log_tasting(lake, bottle_id, "consumed", occurred_at=settings.utcnow() + timedelta(days=1))


@pytest.mark.parametrize(("hour", "last"), [(9, date(2026, 5, 2)), (11, date(2026, 5, 3))])
def test_without_a_zone_a_day_has_begun_when_it_has_anywhere(lake, monkeypatch, hour, last):
    """A server that goes by UTC doesn't know where they are. Bought and drunk follow one rule."""
    monkeypatch.delenv("WINE_REGISTRY_TIME_ZONE", raising=False)
    monkeypatch.setattr(settings, "on_the_clock", lambda at: at)
    monkeypatch.setattr(settings, "utcnow", lambda: datetime(2026, 5, 2, hour))
    assert settings.latest_day() == drinking.when(last) == last
    with pytest.raises(ValueError, match="still to come"):
        drinking.when(last + timedelta(days=1))


@pytest.mark.parametrize("days", [0, 1, 3])
def test_how_long_a_bottle_is_open_is_counted_in_their_days(tables, today, days):
    opened = drinking.Tasting(occurred_at=today - timedelta(days=days)).at(settings.utcnow())
    con = tables(
        mart_cellar_current=[{"bottle_id": "b", "status": "opened", "as_of": today}],
        fct_cellar_inventory=[{"bottle_id": "b", "event_type": "opened", "occurred_at": opened}],
    )
    [bottle] = at_home.bottles(con)
    assert bottle["days_open"] == days and "opened_at" not in bottle


def test_what_they_thought_and_when_they_drank_it_is_told_with_their_day(lake, tables, today):
    bottle_id = cellar.add_bottle(lake, **WINE)["bottle_id"]
    cellar.log_tasting(lake, bottle_id, "consumed", occurred_at=today)
    assert telling.may_be(lake, "the Imaginaire")[0]["bottles"] == f"drunk {today}"
    at = settings.utcnow()
    note = {"note_id": "n", "wine_id": "w", "display_name": "2015 Mas Essai", "note_text": "Chalk."}
    con = tables(fct_tasting_notes=[note | {"opened_at": at}])
    assert telling.what_they_said(con)["noted_at_a_tasting"][0]["said_on"] == str(today)


def taken(moment):
    """A photo as a camera makes it, with the time of its own clock."""
    image, out = Image.effect_noise((320, 480), 60).convert("RGB"), io.BytesIO()
    exif = image.getexif()
    exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = f"{moment:%Y:%m:%d %H:%M:%S}"
    image.save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_the_day_a_camera_wrote_is_theirs_already(lake, today):
    for hour in (1, 12, 23):
        photo = taken(datetime.combine(today - timedelta(days=2), datetime.min.time()).replace(hour=hour))
        label = {"labels": [LABEL["labels"][0] | {"vintage": 1990 + hour}], "unread_bottles": 0}
        done = cellar.ingest_photo(lake, photo, "front_label", purpose="elsewhere", reading=label)
        assert any(f"taken on {today - timedelta(days=2)}" in said for said in done["messages"]), hour


def test_a_back_label_is_told_by_the_day_on_its_camera(lake, today):
    for hour in (1, 23):
        photo = taken(datetime.combine(today - timedelta(days=2), datetime.min.time()).replace(hour=hour))
        label = {"labels": [LABEL["labels"][0] | {"vintage": 1990 + hour}], "unread_bottles": 0}
        cellar.ingest_photo(lake, photo, "back_label", purpose="cellar", reading=label)
        front = cellar.ingest_photo(lake, None, "front_label", purpose="cellar", reading=label)
        assert any(f"photographed on {today - timedelta(days=2)}" in said for said in front["messages"]), hour


@pytest.mark.parametrize(("hours", "asked"), [(-1, True), (1, False)])
def test_a_bottle_may_be_the_one_on_a_photo_when_it_left_after_that(lake, today, hours, asked):
    """An hour before or after they drank it, on the clock of the camera."""
    bottle_id = cellar.add_bottle(lake, **WINE)["bottle_id"]
    cellar.log_tasting(lake, bottle_id, "consumed", occurred_at=settings.utcnow())
    photo = taken(settings.on_the_clock(settings.utcnow()) + timedelta(hours=hours))
    shown = cellar.ingest_photo(lake, photo, "front_label", purpose="cellar", reading=LABEL)
    assert bool(shown["open_labels"]) == asked


def test_a_day_that_has_not_begun_for_them_is_refused(lake, today):
    cellar.add_bottle(lake, **WINE, purchase_date=today)
    with pytest.raises(ValueError, match="purchase_date is in the future"):
        cellar.add_bottle(lake, **WINE, purchase_date=today + timedelta(days=1))


def test_a_page_was_read_on_their_day(lake, today):
    cellar.add_bottle(lake, **WINE)
    [wine_id] = {bottle["wine_id"] for bottle in cellar.bottles(lake).values()}
    page = {"url": "https://example.org/wine", "publisher": "Example", "publisher_kind": "other"}
    page |= {"wine_id": wine_id, "read_as": "page", "about": "any_vintage", "quote": "Chalk and lemon."}
    web.add_pages(lake, [page])
    web.add_nothing_found(lake, wine_id, ["abv"], "Domaine Imaginaire 2015")
    assert [line["read_on"] for line in lake.rows(web.TABLE)] == [str(today)] * 2
    with pytest.raises(ValueError, match="read_on is in the future"):
        web.add_pages(lake, [page | {"read_on": today + timedelta(days=1)}])


def test_tables_say_when_they_were_made_on_the_owners_clock(lake, tables, today):
    bottle_id = cellar.add_bottle(lake, **WINE)["bottle_id"]
    made = {"built_at": settings.utcnow().isoformat(), "as_of": str(today), "raw_files": []}
    note, _ = finished._notes_on_this_computer(lake, made, None)  # the other one is on the older contracts
    assert note.startswith(f"this is the state of {today} ")
    held = SimpleNamespace(private=True, sources=lambda: {"raw/a": 1}, files=[*lake.sources()])
    state = finished._State(held, made | {"raw_sha256": "", "definitions_sha256": ""}, made["built_at"])
    assert any(
        f"this is the state of {today} " in said for said in finished._notes_on_the_dataset(lake, state)
    )
    assert f"as it was on {today} " in finished._older(state, "no answer").note
    known = provenance.of_bottle(finished.Reading(tables(), None, made, [], lambda _: lake), bottle_id, lake)
    assert known["tables"]["built_at"][:10] == str(today) == known["recorded"][0]["recorded_on"]


def test_tools_and_prices_have_the_owners_day_too(tmp_path, today):
    now = settings.utcnow()
    known = connections.Connections(tmp_path, "1", token_seconds=60, unused_days=1)
    used = known.by_token(known.add_token("A script", saves=False, days=1))
    assert used.made == used.used == str(today)
    ends = int(datetime.fromisoformat(f"{now}+00:00").timestamp())
    token = connections.Connection(name="A script", saves=False, owner_id="1", ends=ends, made=str(today))
    assert f"good until {today}" in pages._card(token, "proof")
    offer = {"price_usd": 28.0, "vintage": 2015, "fetched_at": now}
    _, _, words = shelf._usual_price(SimpleNamespace(offers=[offer], vintage=2015))
    assert words == f"the cheapest US offer on Vivino on {today}"


@pytest.mark.parametrize(("zone", "year"), [("America/New_York", 2026), ("Asia/Tokyo", 2027), ("UTC", 2027)])
def test_a_year_begins_where_they_are(monkeypatch, zone, year):
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", zone)
    monkeypatch.setattr(settings, "utcnow", lambda: datetime(2027, 1, 1, 2))
    assert shelf._this_year() == year


# --- the next one -----------------------------------------------------------------------------------------------------

# A day taken from a time without asking whose day it is: the first characters of its text, or a date in Python or SQL.
CUT = re.compile(
    r"""(?<!sha256['"]\])\[0?:(7|10|16|19)\]|:%Y-%m|\bstrftime\(|\.date\(\)|\bdate(time)?\.today\(|\bsplit\(["']T"""
    r"""|_at\)*\s*::\s*date\b|_at as date\b|\bdate\([\w.]*_at\b|\bdate_(trunc|diff|part)\([^)]*_at\b"""
    r"""|\b(year|month|day)\([\w.]*_at\b""",
    re.IGNORECASE,
)
# The lines in which that is right, and why. A new one belongs here only when its time is none of the lake, or its day is
# nobody's.
ALLOWED = {
    "settings.py": [  # the one place that does it
        "return on_the_clock(moment).date()",
        'return f"{on_the_clock(moment):%Y-%m-%d %H:%M}"',
    ],
    "ingest/drinking.py": ["stated = stated.date()"],  # a day that somebody stated, written as a time
    "ingest/orders.py": ['date.fromisoformat(f"{said}-01-01"[:10])  # the first day it can be'],
    "recs/shops.py": [  # a day as the publisher of the listing states it
        'answer["remarks"] = [*middle.remarks, *remarks, *_remarks(answer, shown, near[0]["release"][:10])]'
    ],
    "enrichment/vivino.py": [  # the month of a budget, by UTC on both sides
        'return self._spent[f"{settings.utcnow():%Y-%m}"]',
        'self._spent[line["fetched_at"][:7]] += self._price(line["credits_used"])',
    ],
    "lake.py": [
        '/ f"dt={now:%Y-%m-%d}"',  # a folder, which no answer shows
        # a version by the day of its commit, which is one on every computer
        'f"the tables in the dataset were made by a newer version of wine-registry, of {dates[1][:10]}",',
    ],
    # The first ten of a list.
    "ontology.py": [
        'raise ValueError(f"the ontology has {len(broken)} problems: " + "; ".join(broken[:10]))'
    ],
    "queries.py": [
        '"SELECT kind, severity, count(*) AS items, list(detail ORDER BY item_id)[:10] AS first_details"'
    ],
}


def test_no_day_is_cut_from_a_time_of_the_lake():
    """Take settings.day_of, or settings.minute_of where the hour is shown too. In a model, the macro `local`."""
    source, found = settings.ROOT / "src" / "wine_registry", {}
    for path in source.rglob("*.py"):
        if lines := [line.strip() for line in path.read_text().splitlines() if CUT.search(line)]:
            found[path.relative_to(source).as_posix()] = lines
    assert found == ALLOWED


def cut_in_a_model(line):
    """A model says whose day it is with `local` or `minute`, and a column that is a day already needs neither."""
    asked = re.sub(r"\{\{ (local|minute)\([^)]*\) \}\}", "asked_on", line)
    return CUT.search(re.sub(r"\bstrftime\([\w.]*_(on|date)\b", "", asked))


def test_no_model_cuts_a_day_from_a_time_either():
    models = [*(settings.DBT / "models").rglob("*.sql"), *(settings.DBT / "macros").rglob("*.sql")]
    assert models
    lines = (line.strip() for path in models for line in path.read_text().splitlines())
    assert not [line for line in lines if cut_in_a_model(line)]


@pytest.mark.parametrize(
    "line",
    [
        "since[:10]",
        'note.get("opened_at")[:10]',
        'str(note.get("opened_at"))[:10]',
        'f"{since:%Y-%m-%d}"',
        'since.strftime("%Y-%m-%d")',
        "note['opened_at'].split('T')[0]",
        "last.looked_at[0:16]",
        "datetime.now(UTC).date().isoformat()",
        "date.today().year",
        "SELECT opened_at::date",
        "SELECT CAST(o.opened_at AS DATE)",
        "max(occurred_at)::date as day",
        "date(occurred_at) as day",
        "date_diff('day', o.opened_at, c.as_of) as days_open",
        "date_trunc('month', fetched_at)",
        "year(e.occurred_at)",
        "strftime(e.occurred_at, '%Y-%m-%d')",
    ],
)
def test_the_search_sees_how_it_is_usually_written(line):
    assert CUT.search(line) and cut_in_a_model(line)


@pytest.mark.parametrize(
    "line",
    [
        "strftime({{ local('opened_at') }}, '%Y-%m-%d')",
        "date_diff('day', {{ local('o.opened_at') }}::date, c.as_of)",
        "purchase_date::date",
        "strftime(b.purchase_date, '%Y')",
        "a['sha256'][:16]",
    ],
)
def test_the_search_leaves_a_day_that_is_one(line):
    assert not cut_in_a_model(line)
