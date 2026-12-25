"""How many bottles of what go into a case, over options that say nothing but how well they suit."""

from __future__ import annotations

from wine_registry.recs import config
from wine_registry.recs.case import Option, compose

RULES = config()["case"]


def option(name, tier=0, *, group=None, look=None, region=None, **more):
    given = {
        "places": [name.lower()],
        "region": region or name,
        "look": look or ("white", name),
        "is_near": tier < 2,
    }
    of = frozenset() if group is None else frozenset({group})
    return Option(name=name, order=(tier,), of=of, **(given | more))


def many(count, prefix="Kind", **more):
    return [option(f"{prefix} {i}", **more) for i in range(count)]


def test_it_has_exactly_so_many_bottles_and_the_same_options_give_the_same_case():
    for size in (1, 2, 6, 12, 13, 24):
        case = compose(many(20), size)
        assert case.total == size and max(case.bottles.values()) <= RULES["most"]
        assert case.bottles == compose(many(20), size).bottles


def test_what_they_like_is_filled_up_but_takes_no_more_than_its_share():
    liked = [option(f"Loved {i}", -2, is_liked=True, again=3) for i in range(5)]
    case = compose([*liked, *many(9)], 12)
    assert sum(n for name, n in case.bottles.items() if name.startswith("Loved")) == 12 * RULES["again_share"]
    assert all(name in case.bottles for name in (o.name for o in liked)), "each once before one comes twice"


def test_every_kind_they_buy_has_a_place_and_a_fair_share():
    near, far = many(8, "Near", group=0), many(3, "Far", tier=3, group=1)
    case = compose([*near, *far], 12, groups=2)
    assert case.of_group(0) + case.of_group(1) == 12
    assert case.of_group(1) >= RULES["share_of_even"] * 12 / 2 - 1


def test_at_most_two_kinds_of_a_region_or_of_a_grape_as_long_as_there_are_others():
    here = many(6, "Here", region="one")
    alike = many(6, "Alike", look=("white", "grape"))
    case = compose([*here, *alike, *many(4, "Other", tier=1)], 12)
    assert sum(name.startswith("Here") for name in case.bottles) <= RULES["per_region"]
    assert sum(name.startswith("Alike") for name in case.bottles) <= RULES["per_look"]


def test_one_or_two_are_new_and_one_bottle_of_each():
    case = compose([*many(8), *many(8, "New", is_new=True)], 12)
    new = {name: n for name, n in case.bottles.items() if name.startswith("New")}
    assert 1 <= len(new) <= RULES["most_new"] and set(new.values()) == {1}


def test_a_change_leaves_the_rest_as_it_was():
    white, red = many(6, "White", counted=frozenset({0})), many(6, "Red")
    options = [o for pair in zip(white, red, strict=True) for o in pair]
    first = compose(options, 12)
    whites = sum(n for name, n in first.bottles.items() if name.startswith("White"))
    more = compose(options, 12, numbers=[whites + 1], former=first.bottles)
    assert more.total == 12
    changed = {n for n in {*first.bottles, *more.bottles} if first.bottles.get(n) != more.bottles.get(n)}
    assert len(changed) <= 2, "one more here and one less there"


def test_the_numbers_they_gave_are_kept_to():
    white = many(8, "White", counted=frozenset({0}))
    red = many(8, "Red", counted=frozenset({1}))
    case = compose([*white, *red], 12, numbers=[8, 4])
    assert sum(n for name, n in case.bottles.items() if name.startswith("White")) == 8 and case.total == 12
    assert not any(name.startswith("Red") for name in compose([*white, *red], 6, numbers=[6, 0]).bottles)


def test_a_budget_is_kept_with_a_place_for_what_they_like():
    loved = option("Loved", -2, is_liked=True, again=3, usd=40)
    dear, cheap = many(6, "Dear", usd=45), many(8, "Cheap", tier=1, usd=15)
    case = compose([loved, *dear, *cheap], 12, budget=260)
    assert case.total == 12 and case.bottles["Loved"]
    assert sum(case.options[name].usd * n for name, n in case.bottles.items()) <= 260


def test_too_few_options_give_more_of_each_and_say_so():
    case = compose(many(2), 12)
    assert case.total == 12 and case.is_over_the_most
    assert compose([], 12).total == 0


def test_a_kind_that_may_cost_too_much_never_fills_the_case():
    assert compose([option("Loved", may_be_dear=True)], 12).total == RULES["most"]
