"""When to take a bottle out, or chill it, so that it is at its serving temperature when the food is."""

from __future__ import annotations

import math
from typing import Any

from . import config


def lead_time(
    storage_temp_c: float | None,
    serve_min: float | None,
    serve_max: float | None,
    decant_minutes: int | None = None,
) -> dict[str, Any]:
    """How long before the meal to start, and what to do, in words.

    Newton's law of cooling with the constants of config `serving`, which are estimates. The aim is the middle of the
    serving range. Decanting happens in the room, so the wine warms meanwhile: that time counts towards warming up, and
    against a wine that must stay cool.
    """
    decant = max(decant_minutes or 0, 0)
    if storage_temp_c is None or serve_min is None or serve_max is None:
        text = f"Decant it {_duration(decant)} before. " if decant else ""
        return _answer("unknown", decant, decant, None, f"{text}No serving temperature is known for it.")

    target = (serve_min + serve_max) / 2
    after_decanting = _after(decant, storage_temp_c, "room")
    if after_decanting > serve_max:
        return _chill(after_decanting, target, decant)
    if after_decanting >= serve_min:
        if decant:
            text = f"Take it out and decant it {_duration(decant)} before."
            return _answer("take_out", decant, decant, after_decanting, text)
        return _answer("serve_now", 0, 0, storage_temp_c, "Pour it straight from where it is kept.")
    # The room's own temperature is approached, never reached: aim at most one degree short of it.
    room = config()["serving"]["room_temp_c"]
    wait = _round(_minutes(storage_temp_c, min(target, room - 1), "room"))
    text = f"Take it out {_duration(wait)} before"
    text += f" and decant it {_duration(decant)} before." if decant else "."
    return _answer("take_out", wait, decant, _after(wait, storage_temp_c, "room"), text)


def _chill(start: float, target: float, decant: int) -> dict[str, Any]:
    settings = config()["serving"]
    ice = _round(_minutes(start, max(target, settings["ice_water_temp_c"] + 1), "ice_water"))
    if decant:
        text = f"Decant it {_duration(decant + ice)} before, then stand the decanter in ice water for {_duration(ice)}."
        return _answer("chill", decant + ice, decant, _after(ice, start, "ice_water"), text)
    if target > settings["fridge_temp_c"]:
        fridge = _round(_minutes(start, target, "fridge"))
        text = (
            f"Put it in the kitchen fridge {_duration(fridge)} before, or in ice water for {_duration(ice)}."
        )
        return _answer("chill", fridge, 0, _after(fridge, start, "fridge"), text)
    text = f"Put it in ice water {_duration(ice)} before."
    return _answer("chill", ice, 0, _after(ice, start, "ice_water"), text)


def temperature_text(low: float | None, high: float | None) -> str | None:
    """A serving range in both scales: '12-14 °C (54-57 °F)'."""
    if low is None or high is None:
        return None
    return f"{_range(low, high)} °C ({_range(fahrenheit(low), fahrenheit(high))} °F)"


def fahrenheit(celsius: float) -> float:
    return celsius * 9 / 5 + 32


def _range(low: float, high: float) -> str:
    a, b = f"{low:.0f}", f"{high:.0f}"
    return a if a == b else f"{a}-{b}"


def _minutes(start: float, target: float, where: str) -> float:
    """Time for a bottle to go from `start` to `target` in the room, the fridge or ice water."""
    settings = config()["serving"]
    around = settings[f"{where}_temp_c"]
    return settings[f"{where}_time_constant_minutes"] * math.log((start - around) / (target - around))


def _after(minutes: float, start: float, where: str) -> float:
    settings = config()["serving"]
    around = settings[f"{where}_temp_c"]
    return around + (start - around) * math.exp(-minutes / settings[f"{where}_time_constant_minutes"])


def _round(minutes: float) -> int:
    step = config()["serving"]["round_to_minutes"]
    return max(step, round(minutes / step) * step)


def _duration(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} minutes"
    hours, rest = divmod(minutes, 60)
    text = "1 hour" if hours == 1 else f"{hours} hours"
    return f"{text} {rest} minutes" if rest else text


def _answer(action: str, start: int, decant: int, temp: float | None, text: str) -> dict[str, Any]:
    return {
        "action": action,
        "start_minutes_before": start,
        "decant_minutes": decant,
        "expected_temp_c": None if temp is None else round(temp, 1),
        "text": text,
    }
