"""The wine ontology: regions, grapes, soils, vintages and tasting words, read from ontology/*.yaml.

The same graph answers in Python and is staged as Parquet for dbt. When the snapshot of the EU register (France and
Italy) is in the lake, it adds names, colours and grapes to the nodes written by hand, and one node for every file of
the register that they do not cover.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Container, Hashable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache, lru_cache
from itertools import pairwise
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from . import contracts, settings
from .enrichment import outside
from .lake import Lake

FILES = (
    "name_normalisation",
    "names_in_questions",
    "regions_hierarchy",
    "soils_and_climate",
    "grapes",
    "tasting_taxonomy",
    "vintage_charts",
    "serving",
)

# The ends of an ageing curve, in the order of a `window`.
_CURVE = ("drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years")
_SERVE = ("serve_temp_min_c", "serve_temp_max_c")
_GRAPE_FIELDS = {"id", "name", "colour", "colour_in_reviews", "is_blend", "aliases", "styles"}
_STYLE_FIELDS = {"structure", "window", "serve_c", "decant_minutes", "glass", "sparkling", "style_text"}
_LEVELS_WITHIN = ("cru_tier", "climat")  # parts of one appellation: what it is made of, they are made of
_LOW, _MIDDLE, _HIGH = 0.0, 2.5, 5.0  # every axis runs from 0 to 5

# How good a claim to a name is, best first. A worse claim gives way; two equal ones cancel out.
_OWN, _QUALIFIED, _WITH_COLOUR, _REGISTER, _REGISTER_WITH_COLOUR = range(5)

_ARROW = {
    "VARCHAR": pa.string(),
    "INTEGER": pa.int32(),
    "DOUBLE": pa.float64(),
    "BOOLEAN": pa.bool_(),
    "VARCHAR[]": pa.list_(pa.string()),
}


# --- names ----------------------------------------------------------------------------------------------------------


def _plain(text: str) -> str:
    """Lower case without accents, as strip_accents(lower(...)) in DuckDB."""
    split = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in split if unicodedata.category(c) != "Mn")


@cache
def _steps(folder: Path) -> tuple[tuple[re.Pattern[str], str], ...]:
    steps = settings.read_yaml(folder / "name_normalisation.yaml")["steps"]
    return tuple((re.compile(pattern), replacement) for pattern, replacement in steps)


def normalise(text: str, folder: Path = settings.ONTOLOGY) -> str:
    """A name in the form names are matched in. The dbt macro of the same name applies the same steps."""
    out = _plain(text)
    for pattern, replacement in _steps(folder):
        out = pattern.sub(replacement, out)
    return " ".join(out.split())


# --- the graph ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Graph:
    """Everything the files and the register say together. Rows are shared: callers copy before they change one."""

    nodes: dict[str, dict[str, Any]]  # id to its dim_appellations row
    paths: dict[str, tuple[str, ...]]  # id to the ids from its country down to itself
    names: dict[str, str]  # normalised name to id
    grapes: dict[str, dict[str, Any]]  # id to its entry in grapes.yaml, or its name in the register
    grape_names: dict[str, str]
    settled_names: dict[str, str]  # as ingest compares them (settled_grape)
    cut_grape_names: dict[str, str]  # what a photo can leave of one, to id
    styles: dict[tuple[str, str, str], dict[str, Any]]  # (scope, id, colour) to its row
    implied: dict[tuple[str, str], str]  # (node, colour) to the grape that tells how a wine ages
    rose_places: frozenset[str]  # ids of the places where black grapes do not tell the colour


_HELD: ContextVar[_Graph | None] = ContextVar("held", default=None)


@contextmanager
def held() -> Iterator[None]:
    """Looks once for what is on this computer, and not for every name. For an answer that looks up thousands."""
    before = _HELD.set(_current())
    try:
        yield
    finally:
        _HELD.reset(before)


def _current(lake: Lake | None = None) -> _Graph:
    if lake is None and (graph := _HELD.get()):
        return graph
    return _graph(settings.ONTOLOGY, outside.table(lake or Lake(settings.lake_dir()), "eambrosia_pdo"))


@lru_cache(maxsize=4)
def _graph(folder: Path, snapshot: Path | None) -> _Graph:
    """Kept per snapshot file: another version of the register has another name."""
    regions, grape_file = (settings.read_yaml(folder / f"{f}.yaml") for f in ("regions_hierarchy", "grapes"))
    grapes = {g["id"]: g for g in grape_file["grapes"]}
    grape_names = _grape_names(grapes, folder)
    nodes = {n["id"]: n for n in regions["nodes"]}
    paths = _paths(nodes)
    own = {i: _own_names(i, nodes, paths, folder) for i in nodes}

    skip = {normalise(n, folder) for n in grape_file["not_in_register"]}
    in_register = {n: g for n, g in grape_names.items() if n not in skip}
    register = _register(snapshot, grapes, in_register, folder)
    added, register_names = _place(register, nodes, paths, own, folder)
    rows = _rows(nodes, paths, added, settings.read_yaml(folder / "soils_and_climate.yaml"))
    for file in register:
        if (new := file.pdo_id.lower()) in added:
            country = file.country.lower()
            paths[new] = (country, new)
            rows[new] = _register_row(file, new, rows[country], added[new])
    later = {normalise(n, folder) for n in grape_file["compared_by_words"]}
    settled_names = {n: _usual_grape(grapes[g]) for n, g in grape_names.items() if n not in later}
    more_grapes, more_names = _register_grapes(register, grapes, grape_names, folder)
    grapes, grape_names = grapes | more_grapes, grape_names | more_names
    prescribed = _prescribed(register, grapes, in_register | more_names, folder)
    closed = regions["rules_name_every_grape"].keys()
    for i, row in rows.items():
        allowed, unknown = prescribed.get(row["pdo_id"], ([], []))
        row["prescribed_grapes"], row["prescribed_unknown"] = allowed, unknown
        row["prescribed_is_complete"] = bool(allowed) and not unknown and not closed.isdisjoint(paths[i])
    names = _names(own, register_names, rows, paths, folder)
    styles = (
        _appellation_styles(regions["styles"], rows, paths)
        | _empty_styles(regions["unlike_their_grape"], rows)
        | _grape_styles(grapes, grape_file["made_as"])
    )
    rose = set(regions["rose_of_black_grapes"])
    rose_places = frozenset(i for i, path in paths.items() if rose & set(path))
    whole = {normalise(n, folder) for n in grape_file["never_cut_off"]}
    cut = _cut_grape_names(grapes, grape_names, grape_file["cut_name_letters"], whole)
    implied = _implied(rows, styles, grape_file)
    return _Graph(rows, paths, names, grapes, grape_names, settled_names, cut, styles, implied, rose_places)


def _paths(nodes: Mapping[str, Mapping[str, Any]]) -> dict[str, tuple[str, ...]]:
    paths: dict[str, tuple[str, ...]] = {}

    def walk(node: str) -> tuple[str, ...]:
        if node not in paths:
            parent = nodes[node].get("parent")
            paths[node] = (*(walk(parent) if parent else ()), node)
        return paths[node]

    for node in nodes:
        walk(node)
    return paths


def _rows(
    nodes: Mapping[str, Mapping[str, Any]],
    paths: Mapping[str, tuple[str, ...]],
    added: Mapping[str, _Added],
    places: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """The dim_appellations row of every node of the files, parents first so that each can take from the one above."""
    rows: dict[str, dict[str, Any]] = {}
    for i in sorted(nodes, key=lambda i: len(paths[i])):
        node, more = nodes[i], added.get(i, _Added())
        above = rows.get(node.get("parent") or "", {})
        within = above if node["level"] in _LEVELS_WITHIN else {}
        named = {
            "colours": _merged(node.get("colours", []), more.colours),
            "grapes": _merged(node.get("grapes", []), more.grapes),
            "soils": places["node_soils"].get(i, []),
        }
        rows[i] = {
            "appellation_id": i,
            "name": node["name"],
            "level": node["level"],
            "parent_id": node.get("parent"),
            "country": above.get("country", node["name"]),
            "region": node["name"] if node["level"] == "region" else above.get("region"),
            "hierarchy": " → ".join(nodes[p]["name"] for p in paths[i]),
            "aliases": node.get("aliases", []),
            **{field: value or within.get(field, []) for field, value in named.items()},
            "climate": places["node_climates"].get(i, above.get("climate")),
            "pdo_id": node.get("pdo_id", within.get("pdo_id")),
            "source": "ontology",
        }
    return rows


def _merged(first: Iterable[str], second: Iterable[str]) -> list[str]:
    return list(dict.fromkeys([*first, *second]))


# --- the EU register ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Wine:
    names: tuple[str, ...]
    colours: tuple[str, ...]
    grapes: tuple[str, ...]


@dataclass(frozen=True)
class _File:
    """One file of the register: an appellation and the wines its rules allow."""

    pdo_id: str
    country: str
    names: tuple[str, ...]
    wines: tuple[_Wine, ...]
    varieties: frozenset[str]  # main and secondary, of all its wines, as the register writes them


@dataclass(frozen=True)
class _Added:
    """What the register adds to a node."""

    colours: tuple[str, ...] = ()
    grapes: tuple[str, ...] = ()


def _register(
    snapshot: Path | None,
    grapes: Mapping[str, Mapping[str, Any]],
    grape_names: Mapping[str, str],
    folder: Path,
) -> list[_File]:
    if snapshot is None:
        return []
    con = duckdb.connect()
    try:
        # One row per wine name; "na" stands for missing.
        found = con.execute(
            "SELECT PDOid, min(Country), min(PDOnam), WineNam, list(DISTINCT Color ORDER BY Color),"
            " list(Main_var ORDER BY Color, Main_var) FILTER (WHERE Main_var <> 'na'),"
            " list(Second_var ORDER BY Color, Second_var) FILTER (WHERE Second_var <> 'na')"
            " FROM read_parquet(?) WHERE PDOid IS NOT NULL AND WineNam IS NOT NULL"
            " GROUP BY PDOid, WineNam ORDER BY PDOid, WineNam",
            [str(snapshot)],
        ).fetchall()
    finally:
        con.close()
    known = contracts.enum("dim_wines", "colour")
    files: dict[str, tuple[str, str, list[_Wine], set[str]]] = {}  # and its varieties
    for pdo_id, country, name, wine, colours, main, secondary in found:
        written = {_plain(c or "") for c in colours}
        ids = (_register_grape(v, grapes, grape_names, folder) for v in _varieties(main))
        _, _, wines, varieties = files.setdefault(pdo_id, (country, name, [], set()))
        varieties |= {*_varieties(main), *_varieties(secondary)}
        wines.append(
            _Wine(
                tuple(_wine_names(wine, name.split("/"))),
                tuple(c for c in known if c in written),
                tuple(dict.fromkeys(i for i in ids if i)),
            )
        )
    return [
        _File(
            pdo_id,
            country,
            tuple(p.strip() for p in name.split("/")),
            tuple(wines),
            frozenset(varieties),
        )
        for pdo_id, (country, name, wines, varieties) in files.items()
    ]


def _varieties(lists: Iterable[str] | None) -> list[str]:
    return [
        v for text in lists or [] for variety in re.split(";|--+", text) if (v := " ".join(variety.split()))
    ]


def _variety(text: str) -> tuple[str, str]:
    """The name and the berry's colour in 'Pinot Noir N'."""
    name, _, code = text.rpartition(" ")
    return (name, code) if re.fullmatch("[A-Z][a-z]?", code) else (text, "")


def _register_grapes(
    register: Sequence[_File], grapes: Mapping[str, Any], names: Mapping[str, str], folder: Path
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """The varieties of the register that grapes.yaml doesn't name, as grapes known by name only, and their names."""
    more: dict[str, dict[str, Any]] = {}
    called: dict[str, str] = {}
    for text in sorted(frozenset().union(*(file.varieties for file in register))):
        name, code = _variety(text)
        norm = normalise(name, folder)
        grape = norm.replace(" ", "_")
        if not norm or norm in names or grape in grapes:
            continue
        colour = {"N": "red", "B": "white"}.get(code)  # what wine a grey or pink berry gives is not said
        if more.setdefault(grape, {"id": grape, "name": name, "colour": colour})["colour"] != colour:
            more[grape]["colour"] = None
        called[norm] = grape
    return more, called


def _prescribed(
    register: Sequence[_File], grapes: Mapping[str, Mapping[str, Any]], names: Mapping[str, str], folder: Path
) -> dict[str, tuple[list[str], list[str]]]:
    """The grapes the register names for each file, and the varieties among them that nobody here knows."""
    varieties = frozenset().union(*(file.varieties for file in register))
    known = {v: _register_grape(v, grapes, names, folder) for v in varieties}
    return {
        file.pdo_id: (
            sorted({grape for v in file.varieties if (grape := known[v])}),
            sorted(v for v in file.varieties if not known[v]),
        )
        for file in register
    }


def _register_grape(
    text: str, grapes: Mapping[str, Mapping[str, Any]], names: Mapping[str, str], folder: Path
) -> str | None:
    """'Pinot Noir N' to pinot_noir. The code tells Malvasia N, a red grape, from the white ones of the same name."""
    name, code = _variety(text)
    grape = names.get(normalise(name, folder))
    colour = grapes[grape].get("colour") if grape else None
    if colour and code and (code == "N") != (colour == "red"):
        return None
    return grape


def _wine_names(wine: str, files: Sequence[str]) -> Iterator[str]:
    """The names in 'Coteaux du Layon Saint-Aubin-de-Luigné/Saint-Aubin'. What follows a slash replaces only the end
    of the first name, so it is given back with the appellation in front: 'Saint-Aubin' alone is another wine."""
    first, *others = (part.strip() for part in wine.split("/"))
    yield first
    starts = tuple(f.strip() for f in files)
    for other in others:
        if other.startswith(starts):
            yield other
        else:
            yield from (f"{start} {other}" for start in starts if first.startswith(start))


def _place(
    register: Sequence[_File],
    nodes: Mapping[str, Mapping[str, Any]],
    paths: Mapping[str, tuple[str, ...]],
    own: Mapping[str, Mapping[str, int]],
    folder: Path,
) -> tuple[dict[str, _Added], list[tuple[str, str]]]:
    """What each wine of the register adds, and to which node: the one its name names among those of its file, else
    the highest of them, else a new node of its own. Returns that, and (name, node) for the names in the register."""
    of_file: dict[str, list[str]] = {}
    for i in sorted(nodes, key=lambda i: len(paths[i])):
        if "pdo_id" in nodes[i]:
            of_file.setdefault(nodes[i]["pdo_id"], []).append(i)
    added: dict[str, _Added] = {}
    names: list[tuple[str, str]] = []
    for file in register:
        candidates = of_file.get(file.pdo_id, [file.pdo_id.lower()])
        names += [(name, candidates[0]) for name in file.names]
        places = [normalise(n, folder) for n in file.names] + [n for c in candidates for n in own.get(c, {})]
        for wine in file.wines:
            wanted = {normalise(n, folder) for n in wine.names}
            node = next((c for c in reversed(candidates) if wanted & own.get(c, {}).keys()), candidates[0])
            before = added.get(node, _Added())
            added[node] = _Added(
                tuple(_merged(before.colours, wine.colours)), tuple(_merged(before.grapes, wine.grapes))
            )
            names += [(n, node) for n in wine.names if _names_one_of(normalise(n, folder), places)]
    return added, names


def _names_one_of(name: str, places: Iterable[str]) -> bool:
    """Whether a name holds every word of a place's name, in any order and not counting those as short as "di". Some
    rows of the register name only a grape, a colour or a type, "Chardonnay" or "Vino Bianco Secco", or another file's
    wine: on a label that is no name of this place."""
    words = set(name.split())
    return any({w for w in place.split() if len(w) > 2} <= words for place in places if place)


def _register_row(file: _File, node: str, country: Mapping[str, Any], added: _Added) -> dict[str, Any]:
    return {
        "appellation_id": node,
        "name": file.names[0],
        "level": "appellation",
        "parent_id": country["appellation_id"],
        "country": country["name"],
        "region": None,
        "hierarchy": f"{country['name']} → {file.names[0]}",
        "aliases": list(file.names[1:]),
        "colours": list(added.colours),
        "grapes": list(added.grapes),
        "soils": [],
        "climate": None,
        "pdo_id": file.pdo_id,
        "source": "pdo_register",
    }


# --- which name means which node ------------------------------------------------------------------------------------


def _own_names(
    node: str, nodes: Mapping[str, Mapping[str, Any]], paths: Mapping[str, tuple[str, ...]], folder: Path
) -> dict[str, int]:
    """The normalised names of a node and how good its claim to each is. A climat is also known by its name behind
    that of its appellation or tier, and with its tier behind; a country is not something a label is matched to."""

    def written(i: str) -> list[str]:
        return [normalise(n, folder) for n in (nodes[i]["name"], *nodes[i].get("aliases", []))]

    level = nodes[node]["level"]
    if level == "country":
        return {}
    if level != "climat":
        return dict.fromkeys(written(node), _OWN)
    above = [i for i in paths[node][:-1] if nodes[i]["level"] in ("appellation", "cru_tier")]
    fronts = ["", *(f"{name} " for i in above for name in written(i))]
    crus = [normalise(w, folder) for w in settings.read_yaml(folder / "name_normalisation.yaml")["cru_words"]]
    tier = next((f" {c}" for c in crus if any(front.endswith(f"{c} ") for front in fronts)), "")
    return {
        f"{front}{name}{back}": _QUALIFIED
        for name in written(node)
        for front in fronts
        for back in ("", tier)
    }


def _names(
    own: Mapping[str, Mapping[str, int]],
    register: Iterable[tuple[str, str]],
    rows: Mapping[str, Mapping[str, Any]],
    paths: Mapping[str, tuple[str, ...]],
    folder: Path,
) -> dict[str, str]:
    words = settings.read_yaml(folder / "name_normalisation.yaml")["colour_words"]
    claims: dict[str, dict[str, int]] = {}

    def claim(name: str, node: str, rank: int) -> None:
        held = claims.setdefault(name, {})
        held[node] = min(rank, held.get(node, rank))

    def claim_all(name: str, node: str, rank: int, with_colour: int) -> None:
        if not name:
            return
        claim(name, node, rank)
        for colour, written in words.get(paths[node][0], {}).items():
            if colour in rows[node]["colours"]:
                for word in written:
                    claim(f"{name} {normalise(word, folder)}", node, with_colour)

    for node, names in own.items():
        for name, rank in names.items():
            claim_all(name, node, rank, _WITH_COLOUR)
    for name, node in register:
        claim_all(normalise(name, folder), node, _REGISTER, _REGISTER_WITH_COLOUR)
    won = {name: _winner(held, paths) for name, held in claims.items()}
    return {name: node for name, node in won.items() if node}


def _winner(held: Mapping[str, int], paths: Mapping[str, tuple[str, ...]]) -> str | None:
    """The node with the best claim. Of a node and its own ancestor the deeper one; of strangers, none."""
    best = [node for node, rank in held.items() if rank == min(held.values())]
    deepest = max(best, key=lambda node: len(paths[node]))
    return deepest if set(best) <= set(paths[deepest]) else None


def _grape_names(grapes: Mapping[str, Mapping[str, Any]], folder: Path) -> dict[str, str]:
    return {normalise(n, folder): i for i, g in grapes.items() for n in (g["name"], *g.get("aliases", []))}


def _usual_grape(grape: Mapping[str, Any]) -> str:
    """Itself; of a name for blends of several colours, the blend it was taken for before it had an entry."""
    return grape["styles"][grape["colour_in_reviews"]] if "colour_in_reviews" in grape else grape["id"]


def _cut_grape_names(
    grapes: Mapping[str, Mapping[str, Any]], names: Mapping[str, str], letters: int, whole: Container[str]
) -> dict[str, str]:
    """Every beginning of a grape's name that ends inside a word and can be of no other grape. Blends do not count:
    "Sauvignon Bl" is a Sauvignon Blanc, though "Sauvignon Blanc-Semillon" begins so too."""
    begin: dict[str, set[str]] = {}
    inside: set[str] = set()
    for name, grape in names.items():
        if not grapes[grape].get("is_blend"):
            for end in range(1, len(name)):
                begin.setdefault(name[:end], set()).add(grape)
                if " " not in name[end - 1 : end + 1]:
                    inside.add(name[:end])
    return {
        cut: next(iter(begin[cut]))
        for cut in sorted(inside - names.keys())
        if len(begin[cut]) == 1 and len(cut.replace(" ", "")) >= letters and cut not in whole
    }


def _short_names(graph: _Graph) -> list[tuple[str, str]]:
    """(grape, another grape that a label may mean by its name). A label often gives the family alone: Moscato for
    Moscato Giallo, Cabernet for Cabernet Franc."""
    single = {n: g for n, g in graph.grape_names.items() if not graph.grapes[g].get("is_blend")}
    found = set()
    for name, grape in single.items():
        words = name.split()
        shorter = (single.get(" ".join(words[:end])) for end in range(1, len(words)))
        found |= {(short, grape) for short in shorter if short and short != grape}
    return sorted(found)


# --- styles ---------------------------------------------------------------------------------------------------------


@cache
def axes() -> tuple[str, ...]:
    """The structure axes, in the order of every structure_vector."""
    return tuple(settings.ontology("tasting_taxonomy")["axes"])


def _style(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The columns of ontology_styles an entry gives; a column it says nothing about is left out."""
    out: dict[str, Any] = dict(entry.get("structure", {}))
    out |= dict(zip(_CURVE, entry.get("window", ()), strict=False))
    out |= dict(zip(_SERVE, entry.get("serve_c", ()), strict=False))
    out |= {field: entry[field] for field in ("decant_minutes", "glass", "style_text") if field in entry}
    if "glass" in entry:
        out["is_sparkling"] = entry.get("sparkling", entry["glass"] == "tulip")
    if "style_text" in out:
        out["text_sha"] = hashlib.sha256(out["style_text"].encode()).hexdigest()
    return out


def _style_row(scope: str, scope_id: str, colour: str, found: Mapping[str, Any]) -> dict[str, Any]:
    empty = dict.fromkeys(_staged_columns()["ontology_styles"])
    empty |= {"is_sparkling": False, "unlike_grape": False}
    return empty | {"scope": scope, "scope_id": scope_id, "colour": colour} | dict(found)


def _appellation_styles(
    entries: Iterable[Mapping[str, Any]],
    rows: Mapping[str, Mapping[str, Any]],
    paths: Mapping[str, tuple[str, ...]],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Every node in every colour it makes: each column from the nearest node, itself first, that gives it."""
    given = {(node, e["colour"]): _style(e) for e in entries for node in e["nodes"]}
    styles = {}
    for node, path in paths.items():
        for colour in rows[node]["colours"] or contracts.enum("dim_wines", "colour"):
            found: dict[str, Any] = {}
            for above in path:
                found |= given.get((above, colour), {})
            if found:
                styles["appellation", node, colour] = _style_row("appellation", node, colour, found)
    return styles


def _empty_styles(
    files: Iterable[str], rows: Mapping[str, Mapping[str, Any]]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """For a place of the register whose wine is not what its grapes suggest: a row that says only that."""
    return {
        ("appellation", node, colour): _style_row("appellation", node, colour, {"unlike_grape": True})
        for node in (pdo_id.lower() for pdo_id in files)
        if node in rows
        for colour in rows[node]["colours"]
    }


def _grape_styles(
    grapes: Mapping[str, Mapping[str, Any]], made_as: Mapping[str, Mapping[str, str]]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Every grape in its own colour, and in the colours it can also be made into."""
    styles = {}
    for grape, entry in grapes.items():
        named = {colour: _style(grapes[other]) for colour, other in entry.get("styles", {}).items()}
        found = named or {entry["colour"]: _style(entry)}
        for colour, rule in made_as.items():
            if entry.get("colour") == rule["from"]:
                found[colour] = _style(grapes[rule["style"]])
        for colour, given in found.items():
            if given:
                styles["grape", grape, colour] = _style_row("grape", grape, colour, given)
    return styles


def _implied(
    rows: Mapping[str, Mapping[str, Any]],
    styles: Mapping[tuple[str, str, str], Mapping[str, Any]],
    grape_file: Mapping[str, Any],
) -> dict[tuple[str, str], str]:
    """Whose style a wine has when nobody stated its grape: that of the first usual grape of a place whose rules name
    grapes, in each colour in which the curves of all its usual grapes are alike. The list need not be whole: other
    grapes may be allowed besides, but the main one is fixed, and it decides the ageing. It says how a wine ages, never
    what it is of. Rosé and orange wines are not here: they have the one style of their colour (made_as)."""
    implied = {}
    for node, row in rows.items():
        for colour in row["colours"] or contracts.enum("dim_wines", "colour"):
            if colour in grape_file["made_as"]:
                continue
            found = ((g, styles.get(("grape", g, colour), {})) for g in row["grapes"])
            curves = {g: [s[c] for c in _CURVE] for g, s in found if s.get(_CURVE[0]) is not None}
            apart = [max(years) - min(years) for years in zip(*curves.values(), strict=True)]
            if row["prescribed_grapes"] and apart and max(apart) <= grape_file["implied_within_years"]:
                implied[node, colour] = next(iter(curves))
    return implied


# --- questions ------------------------------------------------------------------------------------------------------


def resolve(appellation_label: str | None, cuvee: str | None = None) -> str | None:
    """The deepest node that a reading of the label names; of two as deep, the one read first. A reading that names
    nothing is tried again without the words on ageing and sweetness. The dbt model int_wine_appellations does the
    same."""
    if not appellation_label:
        return None
    graph = _current()
    _, added = _label_words()
    found = []
    for name in _readings(appellation_label, cuvee):
        plainer = " ".join(word for word in name.split() if word not in added)
        if node := graph.names.get(name) or graph.names.get(plainer):
            found.append(node)
    return max(found, key=lambda node: len(graph.paths[node])) if found else None


@cache
def _label_words() -> tuple[tuple[str, ...], frozenset[str]]:
    """The cru tiers, normalised, and the words a label may add to a place."""
    words = settings.ontology("name_normalisation")
    return tuple(normalise(tier) for tier in words["cru_words"]), frozenset(words["added_words"])


@cache
def countries() -> frozenset[str]:
    """Their names, normalised. `resolve` knows none of them: a country tells no place of a wine."""
    nodes = _current().nodes.values()
    return frozenset(normalise(n["name"]) for n in nodes if n["level"] == "country")


def _readings(label: str, cuvee: str | None) -> list[str]:
    """The names a label may give, normalised: that of the appellation with the cuvée behind it; with the tier that
    the cuvée states, for a climat not known here ("Chablis" and "Les Inconnus Premier Cru"); and alone."""
    tiers, _ = _label_words()
    alone, names = normalise(label), []
    if cuvee:
        names.append(normalise(f"{label} {cuvee}"))
        inside = f" {normalise(cuvee)} "
        for tier in tiers:
            if f" {tier} " in inside:
                front = alone if alone.endswith(tier) else f"{alone} {tier}"
                names += [f"{front} {inside.replace(f' {tier} ', ' ').strip()}", front]
    return [*names, alone]


def grape_id(name: str | None) -> str | None:
    """The id of a grape, or of a blend a source names in its place; None when the ontology does not know it.

    A name the photo cut inside a word, "Sauvignon Bl", counts when it can only be one grape."""
    graph, wanted = _current(), normalise(name or "")
    return graph.grape_names.get(wanted) or graph.cut_grape_names.get(wanted)


def grape_meant(name: str) -> str | None:
    """The grape that somebody names. What people type is never cut off: "merle" is no Merlot."""
    return _current().grape_names.get(normalise(name))


def grape_key(name: str) -> str:
    """What two spellings of one grape have in common: its id, else the normalised name. A name that was cut off has one
    of its own."""
    wanted = normalise(name)
    return _current().grape_names.get(wanted, wanted)


def settled_grape(name: str) -> str | None:
    """The grape that ingest has compared this name by since the first wines were recorded; None for a newer name."""
    return _current().settled_names.get(normalise(name))


def may_be_one_grape(a: str, b: str) -> bool:
    """Whether two names, cut off or not, are of one grape, or of a blend and another name for it."""
    one, other = grape_id(a), grape_id(b)
    if one is None or other is None:
        return False
    grapes = _current().grapes
    return one in _stands_for(grapes[other]) or other in _stands_for(grapes[one])


def _stands_for(grape: Mapping[str, Any]) -> set[str]:
    return {grape["id"], *grape.get("styles", {}).values()}


def entry(kind: str, key: str) -> Mapping[str, Any]:
    """What is known of a grape or a place, by its id; nothing for an id that is not one."""
    graph = _current()
    return (graph.grapes if kind == "grape" else graph.nodes).get(key, {})


def name(kind: str, key: str) -> str:
    """What a grape or a place is called, by its id. The tables hold some that are not in here, a grape that only the reviews
    know or a place of a register that is missing on this computer: the id of such a grape is its name in small letters."""
    return str(entry(kind, key).get("name") or key.replace("_", " ").title())


def is_blend(grape: str) -> bool:
    return bool(entry("grape", grape).get("is_blend"))


def grapes_in(blend: str) -> frozenset[str]:
    """The grapes that the names of a blend speak of: Cabernet Sauvignon and Merlot of a Bordeaux-style red."""
    known = entry("grape", blend)
    if not known.get("is_blend"):
        return frozenset()
    names = (known["name"], *known.get("aliases", []))
    parts = {part for name in names for part in re.split(r"[-,]", name.replace("Blend", ""))}
    return frozenset(g for part in parts if (g := grape_meant(part)) and not is_blend(g))


def all_names(kind: str) -> dict[str, str]:
    """Every normalised name of the grapes or the places, to the id it stands for."""
    graph = _current()
    names = graph.grape_names if kind == "grape" else graph.names
    return {name: key for name, key in names.items() if key}


def path(place: str) -> tuple[str, ...]:
    """The ids from the country of a place down to itself: that alone for a place that is not in here."""
    return _current().paths.get(place, (place,))


def place_meant(text: str) -> str | None:
    """The place somebody asks for. A country or a region goes before the appellation of its name, which is what the same
    words are on a label (`resolve`): whoever asks for Burgundy means all of it."""
    wanted, places = normalise(text), _places_in_questions()
    return places.get(wanted) or _current().names.get(wanted)


@cache
def _places_in_questions() -> dict[str, str]:
    nodes = settings.ontology("regions_hierarchy")["nodes"]
    also = settings.ontology("names_in_questions")["also_called"]
    return {normalise(name): node for node, name in _names_in_questions(nodes, also) if normalise(name)}


def _names_in_questions(
    nodes: Iterable[Mapping[str, Any]], also: Mapping[str, Iterable[str]]
) -> list[tuple[str, str]]:
    """What the countries and the regions are called, each name with its node."""
    wide = [n for n in nodes if n["level"] in ("country", "region")]
    own = [(n["id"], name) for n in wide for name in (n["name"], *n.get("aliases", []))]
    return [*own, *((node, name) for node, names in also.items() for name in names)]


def _likely_colour(graph: _Graph, appellation_id: str | None, grape_ids: Sequence[str]) -> str | None:
    """The only colour the appellation makes, else the one its grapes share, as dbt's int_wine_traits works it out."""
    made = graph.nodes[appellation_id]["colours"] if appellation_id in graph.nodes else []
    colours = {graph.grapes[g].get("colour") for g in grape_ids if g in graph.grapes} - {None}
    shared = colours.pop() if len(colours) == 1 else None
    if len(made) == 1:  # grapes of another colour mean that the place or the grapes are not right
        return made[0] if shared in (None, made[0]) or made[0] == "rose" else None
    if shared == "red" and appellation_id in graph.rose_places:
        return None
    return shared if not made or shared in made else None


def style(appellation_id: str | None, grape_ids: Sequence[str], colour: str | None) -> dict[str, Any] | None:
    """What an appellation implies about a wine of a colour, with the gaps filled from its main grape.

    The main grape is the first with a style in that colour. Without a colour, it is the only one the appellation
    makes, else that of the grapes, if they share one and the appellation makes it: a Champagne of Pinot Noir is no
    red wine.
    Returns a row of ontology_styles, or None when nothing is known, or when the appellation makes another kind of
    wine than its grapes suggest.
    """
    graph = _current()
    colour = colour or _likely_colour(graph, appellation_id, grape_ids)
    if colour is None:
        return None
    grape = next((s for g in grape_ids if (s := graph.styles.get(("grape", g, colour)))), None)
    own = graph.styles.get(("appellation", appellation_id or "", colour))
    if own and own["unlike_grape"]:
        return None
    if own is None or grape is None:
        found = own or grape
        return dict(found) if found else None
    return {column: grape[column] if value is None else value for column, value in own.items()}


def window(style_row: Mapping[str, Any], appellation_id: str | None, vintage: int) -> list[int] | None:
    """Ready, best from, best until, drink by: the ageing curve of a style, moved by the vintage chart nearest to the place
    but never to before the vintage, as in dbt's int_drink_windows. None without a curve."""
    years = [style_row[column] for column in _CURVE]
    if None in years:
        return None
    chart = vintage_chart(appellation_id, style_row["colour"], vintage)
    shift = chart["shift_years"] if chart else 0
    return [max(vintage, vintage + year + shift) for year in years]


def _can_be_read(pattern: str, replacement: str) -> bool:
    try:
        re.compile(pattern).sub(replacement, "")
    except re.error:
        return False
    return True


def vintage_chart(
    appellation_id: str | None, colour: str | None, vintage: int | None
) -> Mapping[str, Any] | None:
    """What is on record of a year, from the chart nearest to the place."""
    charts = settings.ontology("vintage_charts")["charts"]
    return next(
        (
            chart
            for above in reversed(_current().paths.get(appellation_id or "", ()))
            for chart in charts
            if chart["node"] == above and colour in chart["colours"] and vintage in chart["vintages"]
        ),
        None,
    )


@cache
def _terms() -> dict[str, tuple[str, float]]:
    by_axis = settings.ontology("tasting_taxonomy")["terms"]
    return {term: (axis, effect) for axis, terms in by_axis.items() for term, effect in terms.items()}


@cache
def _negation() -> tuple[float, frozenset[str], frozenset[str]]:
    rule = settings.ontology("tasting_taxonomy")["negation"]
    return rule["factor"], frozenset(rule["negating"]), frozenset(rule["passed_over"])


def text_axes(text: str, *, mentions: bool = True) -> dict[str, float]:
    """The axes a description speaks about, 0 to 5: the middle of the scale moved by its words.

    The rules are those of the dbt model int_reference_words: what is said another way ("far from crisp") is first put into
    the usual words, a two-word term uses up its words, a term behind a negating word counts the other way, and either
    counts once however often it is written. An axis no word speaks about is left out.

    Without `mentions`, a word that only names the acidity says nothing of how much there is. That is the reading for the
    words of a web page, where silence is better than a guess.
    """
    terms = _terms()
    factor, negating, passed_over = _negation()
    text = " ".join(re.findall("[a-z0-9]+", _plain(text)))
    for pattern, replacement in settings.ontology("tasting_taxonomy")["negation"]["steps"]:
        text = re.sub(pattern, replacement, text)
    words = [w for w in text.split() if w not in passed_over]
    found = {i: f"{a} {b}" for i, (a, b) in enumerate(pairwise(words)) if f"{a} {b}" in terms}
    used = {place for i in found for place in (i, i + 1)}
    found |= {i: w for i, w in enumerate(words) if i not in used and w in terms}
    only_named = () if mentions else settings.ontology("tasting_taxonomy")["mentions"]
    moved: dict[str, float] = {}
    for term, denied in {(term, words[i - 1] in negating if i else False) for i, term in found.items()}:
        if term in only_named and not denied:
            continue
        axis, effect = terms[term]
        moved[axis] = moved.get(axis, 0) + effect * (factor if denied else 1)
    return {a: round(min(_HIGH, max(_LOW, _MIDDLE + moved[a])), 3) for a in axes() if a in moved}


# --- the files dbt reads --------------------------------------------------------------------------------------------


@cache
def _staged_columns() -> dict[str, dict[str, str]]:
    def columns(kind: str, *names: str) -> dict[str, str]:
        return dict.fromkeys(names, kind)

    return {
        "ontology_appellations": contracts.load("dim_appellations").columns,
        "ontology_names": columns("VARCHAR", "name_norm", "appellation_id") | columns("INTEGER", "depth"),
        # The role is tier, added, colour (with the colour), sparkling, grape_filler or after_a_blend.
        "ontology_label_words": columns("VARCHAR", "word", "role", "colour"),
        "ontology_rose_places": columns("VARCHAR", "appellation_id"),
        "ontology_styles": columns("VARCHAR", "scope", "scope_id", "colour")
        | columns("INTEGER", *_CURVE)
        | columns("DOUBLE", *axes(), *_SERVE)
        | columns("INTEGER", "decant_minutes")
        | columns("VARCHAR", "glass", "style_text", "text_sha")
        | columns("BOOLEAN", "is_sparkling", "unlike_grape"),
        # The colour of an outside source's wine when neither it nor the grape says one (grapes.yaml).
        "ontology_grapes": columns("VARCHAR", "grape_id", "name", "colour", "colour_in_reviews")
        | columns("BOOLEAN", "is_blend"),
        "ontology_grape_names": columns("VARCHAR", "name_norm", "grape_id"),
        "ontology_label_blends": columns("VARCHAR", "name_norm", "grape_id"),
        # Only for names read from a label, and only when ontology_grape_names does not have them.
        "ontology_cut_grape_names": columns("VARCHAR", "name_norm", "grape_id"),
        "ontology_implied_grapes": columns("VARCHAR", "appellation_id", "colour", "grape_id"),
        "ontology_made_as": columns("VARCHAR", "colour", "grape_id"),
        "ontology_serving": columns("VARCHAR", "colour") | columns("DOUBLE", *_SERVE),
        "ontology_short_names": columns("VARCHAR", "grape_id", "may_mean"),
        "vintage_shifts": columns("VARCHAR", "appellation_id", "colour")
        | columns("INTEGER", "vintage", "shift_years")
        | columns("VARCHAR", "note"),
        "taxonomy_terms": columns("VARCHAR", "term", "axis") | columns("DOUBLE", "effect"),
        # A negating word with its factor; a word that is passed over has none.
        "taxonomy_negation": columns("VARCHAR", "word") | columns("DOUBLE", "factor"),
    }


def stage(lake: Lake, staged: Path) -> None:
    """Write the ontology, with the register's snapshot when the lake has one, as the Parquet files dbt reads.

    Raises ValueError for a broken ontology, before anything is written.
    """
    if broken := problems():
        raise ValueError(f"the ontology has {len(broken)} problems: " + "; ".join(broken[:10]))
    graph = _current(lake)
    factor, negating, passed_over = _negation()
    tiers, added = _label_words()
    rows: dict[str, list[dict[str, Any]]] = {
        "ontology_appellations": list(graph.nodes.values()),
        "ontology_names": [
            {"name_norm": n, "appellation_id": i, "depth": len(graph.paths[i])}
            for n, i in graph.names.items()
        ],
        "ontology_label_words": [
            *({"word": w, "role": "tier"} for w in tiers),
            *({"word": w, "role": "added"} for w in sorted(added)),
            *_telling_words(),
        ],
        "ontology_rose_places": [{"appellation_id": i} for i in sorted(graph.rose_places)],
        "ontology_styles": list(graph.styles.values()),
        "ontology_grapes": [
            {
                "grape_id": i,
                "name": g["name"],
                "colour": g.get("colour"),
                "colour_in_reviews": g.get("colour_in_reviews"),
                "is_blend": g.get("is_blend", False),
            }
            for i, g in graph.grapes.items()
        ],
        "ontology_grape_names": [{"name_norm": n, "grape_id": i} for n, i in graph.grape_names.items()],
        "ontology_label_blends": [
            {"name_norm": normalise(name), "grape_id": blend}
            for blend, called in settings.ontology("grapes")["blends_on_labels"].items()
            for name in called
        ],
        "ontology_cut_grape_names": [
            {"name_norm": n, "grape_id": i} for n, i in graph.cut_grape_names.items()
        ],
        "ontology_implied_grapes": [
            {"appellation_id": i, "colour": colour, "grape_id": g} for (i, colour), g in graph.implied.items()
        ],
        "ontology_made_as": [
            {"colour": colour, "grape_id": rule["style"]}
            for colour, rule in settings.ontology("grapes")["made_as"].items()
        ],
        "ontology_serving": [
            {"colour": colour} | dict(zip(_SERVE, span, strict=True))
            for colour, span in settings.ontology("grapes")["serve_c_by_colour"].items()
        ],
        "ontology_short_names": [{"grape_id": g, "may_mean": other} for g, other in _short_names(graph)],
        "vintage_shifts": _shifts(graph),
        "taxonomy_terms": [{"term": t, "axis": a, "effect": e} for t, (a, e) in _terms().items()],
        "taxonomy_negation": [
            {"word": w, "factor": factor if w in negating else None} for w in sorted(negating | passed_over)
        ],
    }
    for table, columns in _staged_columns().items():
        schema = pa.schema([(column, _ARROW[kind]) for column, kind in columns.items()])
        pq.write_table(pa.Table.from_pylist(rows[table], schema), staged / f"{table}.parquet")


@cache
def _colour_words() -> frozenset[tuple[str, str]]:
    """The words of a label that tell the colour of the wine, whatever its country, each with that colour."""
    return frozenset(
        (normalise(w), colour)
        for by_colour in settings.ontology("name_normalisation")["colour_words"].values()
        for colour, written in by_colour.items()
        for w in written
    )


@cache
def words_that_tell_no_grape() -> frozenset[str]:
    """Those in the names of many grapes, colours among them."""
    fillers = settings.ontology("name_normalisation")["grape_name_fillers"]
    return frozenset({w for w, _ in _colour_words()} | {*fillers})


def _telling_words() -> list[dict[str, Any]]:
    """The words of a label that tell the colour of the wine or that it is sparkling, those that tell no grape, and those
    that may follow the name of a blend."""
    words = settings.ontology("name_normalisation")
    after_a_blend = {normalise(w) for w in settings.ontology("grapes")["after_a_blend"]}
    return [
        *({"word": w, "role": "colour", "colour": colour} for w, colour in sorted(_colour_words())),
        *({"word": normalise(w), "role": "sparkling"} for w in words["sparkling_words"]),
        *({"word": w, "role": "grape_filler"} for w in sorted(words_that_tell_no_grape())),
        *(
            {"word": w, "role": "after_a_blend"}
            for w in sorted(after_a_blend | {w for w, _ in _colour_words()} | {*words["added_words"]})
        ),
    ]


def _shifts(graph: _Graph) -> list[dict[str, Any]]:
    """The vintage charts for every node below the ones they name. The chart of the nearest node counts."""
    charts: dict[tuple[str, str, int], Mapping[str, Any]] = {
        (c["node"], colour, vintage): c
        for c in settings.ontology("vintage_charts")["charts"]
        for colour in c["colours"]
        for vintage in c["vintages"]
    }
    nearest = {
        (node, colour, vintage): chart
        for node, path in graph.paths.items()
        for above in path
        for (charted, colour, vintage), chart in charts.items()
        if charted == above and colour in (graph.nodes[node]["colours"] or [colour])
    }
    return [
        {"appellation_id": n, "colour": c, "vintage": v, "shift_years": x["shift_years"], "note": x["note"]}
        for (n, c, v), x in nearest.items()
    ]


# --- validation -----------------------------------------------------------------------------------------------------


def problems(folder: Path = settings.ONTOLOGY) -> list[str]:
    """What is wrong with the ontology files, one line each; empty when they are sound."""
    return list(_problems(folder))


@cache
def _problems(folder: Path) -> tuple[str, ...]:
    files: dict[str, Any] = {}
    found: list[str] = []
    for name in FILES:
        try:
            files[name] = yaml.load((folder / f"{name}.yaml").read_text(encoding="utf-8"), _NoDuplicates)
        except (OSError, yaml.YAMLError) as e:
            found.append(f"{name}.yaml: {' '.join(str(e).split())}")
    if found:
        return tuple(found)
    try:
        _steps(folder)
    except re.error as e:
        return (f"name_normalisation.yaml: {e.pattern!r} is not a pattern: {e}",)
    regions, grapes = files["regions_hierarchy"], files["grapes"]
    # The rest needs a tree and grapes to refer to, so when those are broken they are all that is reported.
    if found := [*_tree_problems(regions["nodes"]), *_grape_problems(grapes, folder)]:
        return tuple(found)
    graph = _graph(folder, None)
    return (
        *_node_problems(graph, regions["nodes"]),
        *_name_problems(graph, regions["nodes"], folder),
        *_style_problems(regions, graph),
        *_reference_problems(files, graph),
        *_question_problems(files, folder),
        *_taxonomy_problems(files["tasting_taxonomy"]),
        *_serving_problems(files["serving"]["after_peak"]),
    )


class _NoDuplicates(settings.YAML_LOADER):
    """YAML keeps the last of two equal keys without a word; here that is an error."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        if repeated := _repeated(keys):
            raise yaml.constructor.ConstructorError(None, None, f"written twice: {repeated}", node.start_mark)
        return super().construct_mapping(node, deep)


def _repeated(values: Iterable[Any]) -> list[Any]:
    seen: set[Any] = set()
    twice = []
    for value in values:
        if value in seen:
            twice.append(value)
        seen.add(value)
    return twice


def _tree_problems(nodes: Sequence[Mapping[str, Any]]) -> Iterator[str]:
    parents = {n["id"]: n.get("parent") for n in nodes}
    yield from (f"node {i} is there twice" for i in _repeated(n["id"] for n in nodes))
    for i, parent in parents.items():
        if parent and parent not in parents:
            yield f"node {i}: its parent {parent} does not exist"
        above, seen = parent, {i}
        while above and above not in seen:
            seen.add(above)
            above = parents.get(above)
        if above == i:
            yield f"node {i} is its own ancestor"


def _node_problems(graph: _Graph, nodes: Iterable[Mapping[str, Any]]) -> Iterator[str]:
    levels = contracts.enum("dim_appellations", "level")
    colours = contracts.enum("dim_wines", "colour")
    for i, parent, level in ((n["id"], n.get("parent"), n["level"]) for n in nodes):
        row = graph.nodes[i]
        try:
            # The contract knows the regions, levels, soils, climates and the form of a PDO number.
            contracts.complete_row("dim_appellations", row)
        except contracts.ContractError as e:
            yield f"node {i}: {e}"
            continue
        if (parent is None) != (level == "country") or not i.startswith(f"{parent}-" if parent else i):
            yield f"node {i}: only a country has no parent, and an id starts with its parent's"
        elif parent and levels.index(level) < levels.index(graph.nodes[parent]["level"]):
            yield f"node {i}: a {level} cannot be under a {graph.nodes[parent]['level']}"
        yield from (f"node {i}: unknown colour {c}" for c in row["colours"] if c not in colours)
        yield from (f"node {i}: unknown grape {g}" for g in row["grapes"] if g not in graph.grapes)


def _name_problems(graph: _Graph, nodes: Iterable[Mapping[str, Any]], folder: Path) -> Iterator[str]:
    """Names that nobody gets because several have an equal claim. Two villages may each have a climat of one name:
    it then only counts with the village in front."""
    claims: dict[str, list[str]] = {}
    for node in nodes:
        if node["level"] not in ("country", "climat"):
            for name in {normalise(n, folder) for n in (node["name"], *node.get("aliases", []))}:
                claims.setdefault(name, []).append(node["id"])
    yield from (
        f"the name {name!r} could be {' or '.join(held)}"
        for name, held in claims.items()
        if name not in graph.names
    )
    yield from (
        f"name_normalisation.yaml: {key}: {word!r} is not one word as normalised"
        for key in ("added_words", "grape_name_fillers")
        for word in settings.read_yaml(folder / "name_normalisation.yaml")[key]
        if " " in word or normalise(word, folder) != word
    )


def _style_problems(regions: Mapping[str, Any], graph: _Graph) -> Iterator[str]:
    held = {row["pdo_id"] for row in graph.nodes.values()}
    for pdo_id in regions["unlike_their_grape"]:
        if pdo_id in held or not re.fullmatch("PDO-[A-Z]{2}-[A-Z]?[0-9]+", pdo_id):
            yield f"unlike_their_grape: {pdo_id} is not a file of the register without a node here"
    for node in regions["rose_of_black_grapes"]:
        if "rose" not in graph.nodes.get(node, {}).get("colours", []):
            yield f"rose_of_black_grapes: {node} is no node that makes rosé"
    entries = regions["styles"]
    for entry in entries:
        for node in entry["nodes"]:
            if node not in graph.nodes:
                yield f"style of {node}: there is no such node"
            elif entry["colour"] not in graph.nodes[node]["colours"]:
                yield f"style of {node}: it makes no {entry['colour']} wine"
        yield from _value_problems(
            f"{entry['colour']} style of {entry['nodes'][0]}", entry, {"nodes", "colour"}
        )
    twice = _repeated((node, e["colour"]) for e in entries for node in e["nodes"])
    yield from (f"style of {node}: {colour} is there twice" for node, colour in twice)


def _value_problems(where: str, entry: Mapping[str, Any], others: set[str]) -> Iterator[str]:
    for axis, value in entry.get("structure", {}).items():
        if axis not in axes():
            yield f"{where}: unknown axis {axis}"
        elif not _LOW <= value <= _HIGH:
            yield f"{where}: {axis} {value} is outside 0 to 5"
    for field, length in (("window", len(_CURVE)), ("serve_c", len(_SERVE))):
        values = entry.get(field, [0] * length)
        if len(values) != length or list(values) != sorted(values) or values[0] < 0:
            yield f"{where}: {field} {values} is not {length} numbers in order"
    if "sparkling" in entry and "glass" not in entry:
        yield f"{where}: whether it is sparkling goes with a glass"
    if entry.get("glass", "universal") not in contracts.enum("dim_wines", "glass"):
        yield f"{where}: unknown glass {entry['glass']}"
    if unknown := entry.keys() - _STYLE_FIELDS - others:
        yield f"{where}: unknown fields {sorted(unknown)}"


def _grape_problems(file: Mapping[str, Any], folder: Path) -> Iterator[str]:
    entries = file["grapes"]
    yield from (f"grape {i} is there twice" for i in _repeated(g["id"] for g in entries))
    held: dict[str, str] = {}
    for grape in entries:
        where = f"grape {grape['id']}"
        known = contracts.enum("dim_wines", "colour")
        colours = grape.get("styles") or [grape.get("colour")]
        colours = [*colours, *filter(None, [grape.get("colour_in_reviews")])]
        yield from (f"{where}: unknown colour {colour}" for colour in colours if colour not in known)
        yield from _value_problems(where, grape, _GRAPE_FIELDS)
        for name in {normalise(n, folder) for n in (grape["name"], *grape.get("aliases", []))}:
            if held.setdefault(name, grape["id"]) != grape["id"]:
                yield f"the name {name!r} could be grape {held[name]} or {grape['id']}"
    newer = (n for n in file["compared_by_words"] if normalise(n, folder) not in held)
    yield from (f"compared_by_words: {name} is not the name of a grape" for name in newer)
    ids = {g["id"] for g in entries}
    blends = {g["id"] for g in entries if g.get("is_blend")}
    yield from (f"blends_on_labels: {b} is not a blend" for b in file["blends_on_labels"] if b not in blends)
    named = [rule["style"] for rule in file["made_as"].values()] + [b["grape"] for b in file["legal_blends"]]
    named += [other for grape in entries for other in grape.get("styles", {}).values()]
    yield from (f"grapes.yaml names the grape {g}, which does not exist" for g in named if g not in ids)
    served = file["serve_c_by_colour"]
    if set(served) != set(contracts.enum("dim_wines", "colour")):
        yield "serve_c_by_colour: its colours are not those of the contract"
    for colour, span in served.items():
        yield from _value_problems(f"serve_c_by_colour {colour}", {"serve_c": span}, set())


def _reference_problems(files: Mapping[str, Any], graph: _Graph) -> Iterator[str]:
    """Names one file uses that another, or the contract, does not have."""
    places, charts = files["soils_and_climate"], files["vintage_charts"]["charts"]
    contract = contracts.load("dim_appellations")
    known = (
        ("soils", "dim_appellations", contracts.enum_of(contract.spec("soils")["items"])),
        ("soils", "raw_wine_records", contracts.enum("raw_wine_records", "soil")),
        ("climates", "dim_appellations", contract.enum("climate")),
    )
    for kind, table, ids in known:
        if set(places[kind]) != set(ids):
            yield f"soils_and_climate.yaml: its {kind} are not those of the contract of {table}"
    named = {
        "regions_hierarchy.yaml": [*files["regions_hierarchy"]["rules_name_every_grape"]],
        "soils_and_climate.yaml": [*places["node_soils"], *places["node_climates"]],
        "vintage_charts.yaml": [c["node"] for c in charts],
        "grapes.yaml": [b["appellation"] for b in files["grapes"]["legal_blends"]],
        "names_in_questions.yaml": [*files["names_in_questions"]["also_called"]],
    }
    for file, nodes in named.items():
        yield from (f"{file} names the node {n}, which does not exist" for n in nodes if n not in graph.nodes)
    colours = contracts.enum("dim_wines", "colour")
    entries = [
        (c["node"], colour, vintage) for c in charts for colour in c["colours"] for vintage in c["vintages"]
    ]
    yield from (f"vintage chart of {node}: unknown colour {c}" for node, c, _ in entries if c not in colours)
    yield from (
        f"vintage chart of {node}: {c} {vintage} is there twice" for node, c, vintage in _repeated(entries)
    )


def _question_problems(files: Mapping[str, Any], folder: Path) -> Iterator[str]:
    also, claims = files["names_in_questions"]["also_called"], dict[str, set[str]]()
    for node, name in _names_in_questions(files["regions_hierarchy"]["nodes"], also):
        claims.setdefault(normalise(name, folder), set()).add(node)
    yield from (
        f"names_in_questions.yaml: {name!r} could be {' or '.join(sorted(nodes))}"
        for name, nodes in claims.items()
        if len(nodes) > 1
    )


def _serving_problems(rule: Mapping[str, Any]) -> Iterator[str]:
    where, minutes = "serving.yaml: after_peak", rule["decant_minutes"]
    known = contracts.enum("dim_wines", "colour")
    yield from (f"{where}: unknown colour {c}" for c in rule["colours"] if c not in known)
    if minutes is not None and (type(minutes) is not int or minutes < 0):
        yield f"{where}: decant_minutes {minutes!r} is not a whole number from 0"
    if not rule["advice"]:
        yield f"{where}: no advice"


def _taxonomy_problems(file: Mapping[str, Any]) -> Iterator[str]:
    columns = contracts.load("dim_wines").columns
    yield from (
        f"tasting_taxonomy.yaml: {a} is not an axis of dim_wines" for a in file["axes"] if a not in columns
    )
    yield from (
        f"tasting_taxonomy.yaml: terms for an unknown axis {a}"
        for a in file["terms"]
        if a not in file["axes"]
    )
    terms = [str(term) for of_axis in file["terms"].values() for term in of_axis]
    yield from (
        f"tasting_taxonomy.yaml: {term!r} is not one or two plain lower-case words"
        for term in terms
        if not re.fullmatch("[a-z0-9]+( [a-z0-9]+)?", term)
    )
    yield from (f"tasting_taxonomy.yaml: {term!r} is there twice" for term in _repeated(terms))
    yield from (
        f"tasting_taxonomy.yaml: mentions: {word!r} is not a term"
        for word in file["mentions"]
        if word not in terms
    )
    negation = file["negation"]
    words = [*negation["negating"], *negation["passed_over"]]
    yield from (
        # An unquoted no is false to YAML.
        f"tasting_taxonomy.yaml: negation: {word!r} is not one plain lower-case word"
        for word in words
        if not re.fullmatch("[a-z0-9]+", str(word)) or not isinstance(word, str)
    )
    yield from (f"tasting_taxonomy.yaml: negation: {word!r} is there twice" for word in _repeated(words))
    yield from (
        f"tasting_taxonomy.yaml: negation: the step {step!r} is not a pattern and what it is read as"
        for step in negation["steps"]
        if len(step) != 2 or not _can_be_read(*step)
    )
    yield from (
        f"tasting_taxonomy.yaml: {term!r} is never found, because one of its words is passed over"
        for term in terms
        if set(term.split()) & set(negation["passed_over"])
    )
