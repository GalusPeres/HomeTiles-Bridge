"""The panel's own settings for an assistant: brightness, standby, screensaver,
theme, rotation, night mode and the page it shows.

They are the entities the Bridge makes for the panel's device, found by their
unique ids, so nothing else of Home Assistant is ever touched. Left out on
purpose: the microphone, the built-in camera, and relays, lights and buttons
wired to the panel.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import time
from typing import Any, NamedTuple

from .dashboard_tiles import TileError


class Setting(NamedTuple):
    about: str
    # Platform and the end of the unique id behind the panel's; the first there is.
    entities: tuple[tuple[str, str], ...]


SETTINGS: dict[str, Setting] = {
    "brightness": Setting("Brightness of the display by day, in percent", (("light", "_display_brightness_light"),)),
    "screensaver_brightness": Setting("Brightness of the screensaver, in percent",
                                      (("light", "_screensaver_brightness_light"),)),
    "standby": Setting("on: the display is off now; off: it is awake", (("switch", "_display_sleep"),)),
    "standby_after": Setting("How long without a touch until the display goes off", (("select", "_sleep_mains"),)),
    "screensaver": Setting("on: the screensaver shows now", (("switch", "_screensaver"),)),
    "screensaver_after": Setting("How long without a touch until the screensaver comes", (("select", "_screensaver_after"),)),
    "home_after": Setting("How long without a touch until the panel is back on Home", (("select", "_home_after"),)),
    "popup_after": Setting("How long without a touch until an open popup closes", (("select", "_popup_after"),)),
    "theme": Setting("The look: dark, light, or auto (light by day)", (("select", "_display_theme"),)),
    "rotation": Setting("Which way up the picture is; on some panels only on or off, turned by 180 degrees",
                        (("select", "_display_rotation"), ("switch", "_display_rotate"))),
    "night_mode": Setting("What the display does at night: normal (nothing), dim, or off",
                          (("select", "_night_mode"),)),
    "night_start": Setting("When the night begins, for example 22:00", (("time", "_night_start"),)),
    "night_end": Setting("When it ends", (("time", "_night_end"),)),
    "night_brightness": Setting("Brightness at night with the night mode dim, in percent", (("number", "_night_brightness"),)),
    "night_touch_brightness": Setting("Brightness at night after a touch, in percent", (("number", "_night_touch_brightness"),)),
    "night_after": Setting("How long it stays brighter after a touch at night", (("select", "_night_after"),)),
    "page_shown": Setting("The page the panel shows now; set it to open another one, for example before a screenshot",
                          (("select", "_view"),)),
}

_ON = {"on": True, "true": True, "yes": True, "1": True, "off": False, "false": False, "no": False, "0": False}


def read(platform: str, state: str, attributes: Mapping[str, Any]) -> Any:
    """The setting's value in words of the tools, None while it is unknown."""
    if platform == "light" and state == "off":
        return 0
    if state in ("unavailable", "unknown", ""):
        return None
    if platform == "light":
        return round(float(attributes.get("brightness") or 0) * 100 / 255)
    if platform == "number":
        value = float(state)
        return int(value) if value == int(value) else value
    if platform == "switch":
        return state == "on"
    return state[:5] if platform == "time" else state


def allowed(platform: str, attributes: Mapping[str, Any]) -> Any:
    if platform == "select":
        return list(attributes.get("options") or [])
    return {"light": "1 to 100", "switch": "true or false", "time": "HH:MM",
            "number": f"{attributes.get('min', 1):g} to {attributes.get('max', 100):g}"}[platform]


def _wrong(name: str, value: Any, right: Any) -> TileError:
    right = ", ".join(right) if isinstance(right, list) else right
    return TileError(f"{name}: {value!r} is not possible; it takes {right}")


def action(name: str, platform: str, attributes: Mapping[str, Any], value: Any) -> tuple[str, dict[str, Any]]:
    """The Home Assistant action that sets it, and its data."""
    right = allowed(platform, attributes)
    if platform == "switch":
        said = value if isinstance(value, bool) else _ON.get(str(value).strip().casefold())
        if said is None:
            raise _wrong(name, value, right)
        return ("turn_on" if said else "turn_off"), {}
    if platform == "select":
        for option in right:
            if str(value).strip().casefold() == str(option).casefold():
                return "select_option", {"option": option}
        raise _wrong(name, value, right)
    if platform == "time":
        try:
            return "set_value", {"time": time.fromisoformat(str(value).strip()).isoformat()}
        except ValueError:
            raise _wrong(name, value, right) from None
    try:
        number = float(str(value).strip().rstrip("%"))
    except ValueError:
        raise _wrong(name, value, right) from None
    low, high = (1, 100) if platform == "light" else (float(attributes.get("min", 1)), float(attributes.get("max", 100)))
    if not low <= number <= high:
        raise _wrong(name, value, right)
    return ("turn_on", {"brightness_pct": round(number)}) if platform == "light" else ("set_value", {"value": number})
