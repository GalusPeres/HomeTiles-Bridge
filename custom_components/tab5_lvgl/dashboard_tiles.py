"""The panel's tiles in plain words, for whoever sets one up from Home Assistant.

The panel stores and sends a tile as numbers (``sensor_display_mode: 14``).
Here every tile type has a name, the entities it takes and its options with
their allowed values, and three translations:

- ``form_of(tile)``: the Web Admin's complete form for a tile the panel sent.
  A form that is posted back unchanged leaves the tile as it is, so an edit
  changes only what it names (the panel clears what a form leaves out).
- ``describe(tile)``: that tile in the names below.
- ``apply(form, ...)``: changes in those names, checked, into the form.

The form fields are those of the firmware's ``src/types/<type>/web_handler.cpp``
and of its importer (``src/web/admin/tiles/import-export.js`` postTile). No
Home Assistant import, so everything here is unit tested.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import re
from typing import Any

from .entity_search import LIST_DOMAINS

Form = dict[str, str]
Tile = Mapping[str, Any]


class TileError(ValueError):
    """A change that cannot be made; the text says why and what is allowed."""


# --- Options -----------------------------------------------------------------


@dataclass(frozen=True)
class Option:
    """One setting of a tile, read from and written to the panel's form."""

    about: str
    get: Callable[[Form], Any]
    put: Callable[[Form, Any], None]
    # What a value may be, in the words of the description.
    values: Any = None


def _refuse(name: str, value: Any, allowed: str) -> TileError:
    return TileError(f"{name}: {value!r} is not possible, allowed: {allowed}")


def choice(name: str, form_field: str, about: str, values: Mapping[str, str]) -> Option:
    names = {stored: said for said, stored in values.items()}

    def put(form: Form, value: Any) -> None:
        if str(value) not in values:
            raise _refuse(name, value, ", ".join(values))
        form[form_field] = values[str(value)]

    return Option(about, lambda form: names.get(form.get(form_field, ""), next(iter(values))), put, list(values))


def _truth(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if str(value).lower() in ("true", "on", "yes", "1"):
        return True
    if str(value).lower() in ("false", "off", "no", "0"):
        return False
    raise _refuse(name, value, "true, false")


def switch(name: str, form_field: str, about: str, *, on: str = "1", off: str = "0") -> Option:
    def put(form: Form, value: Any) -> None:
        form[form_field] = on if _truth(name, value) else off

    return Option(about, lambda form: form.get(form_field) == on, put, "true or false")


def _number(name: str, value: Any, low: float, high: float, whole: bool) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise _refuse(name, value, f"{low:g} to {high:g}") from None
    if not low <= number <= high or (whole and number != int(number)):
        raise _refuse(name, value, f"{'whole numbers ' if whole else ''}{low:g} to {high:g}")
    return number


def number(name: str, form_field: str, about: str, low: float, high: float, *, whole: bool = True) -> Option:
    def get(form: Form) -> Any:
        try:
            value = float(form[form_field])
        except (KeyError, ValueError):
            return None
        return int(value) if value == int(value) else value

    def put(form: Form, value: Any) -> None:
        form[form_field] = f"{_number(name, value, low, high, whole):.6g}"

    return Option(about, get, put, f"{low:g} to {high:g}")


def text(name: str, form_field: str, about: str, most: int) -> Option:
    def put(form: Form, value: Any) -> None:
        said = "" if value is None else str(value)
        if len(said) > most:
            raise TileError(f"{name}: at most {most} characters")
        form[form_field] = said

    return Option(about, lambda form: form.get(form_field, ""), put, f"text, at most {most} characters")


_ENTITY = re.compile(r"[a-z_][a-z0-9_]*\.[a-z0-9_]+\Z")


def entity(name: str, form_field: str, about: str, domains: tuple[str, ...]) -> Option:
    def put(form: Form, value: Any) -> None:
        said = "" if value is None else str(value).strip()
        if said and (not _ENTITY.match(said) or said.split(".", 1)[0] not in domains):
            raise _refuse(name, value, "an entity of " + ", ".join(domains) + ", or empty")
        form[form_field] = said

    return Option(about, lambda form: form.get(form_field, ""), put, "an entity of " + ", ".join(domains) + ", or empty")


POPUP = "How the popup with the details opens"


def popup(never: bool = False) -> Option:
    values = {"tap": "1", "long_press": "0"}
    if never:
        values["never"] = "2"
    return choice("popup", "popup_open_mode", POPUP, values)


# The value's size in pixels of a 1280x800 panel. "automatic" suits nearly always.
VALUE_SIZE = choice("value_size", "sensor_value_font", "Size of the value; automatic suits the tile's size",
                    {"automatic": "0", "20": "1", "24": "2", "28": "5", "32": "3", "40": "4"})
EDIT_SIZE = choice("value_size", "sensor_value_font", "Size of the value",
                   {"24": "2", "20": "1", "28": "0", "32": "3", "40": "4"})
TEXT_SIZE = choice("text_size", "text_value_font", "Size of the text",
                   {"28": "0", "20": "1", "24": "2", "32": "3", "40": "4"})
UPRIGHT = choice("orientation", "bar_orientation", "Which way the bar runs; vertical suits tall tiles",
                 {"horizontal": "0", "vertical": "1"})
BORDER = switch("border", "tile_border", "Whether the tile has its card behind it")


def _text_align(shift: int, names: tuple[str, ...], about: str, name: str) -> Option:
    def raw(form: Form) -> int:
        try:
            return int(form.get("text_options", "100"))
        except ValueError:
            return 100

    def put(form: Form, value: Any) -> None:
        if value not in names:
            raise _refuse(name, value, ", ".join(names))
        form["text_options"] = str((raw(form) & ~(3 << shift)) | (names.index(value) << shift))

    return Option(about, lambda form: names[min((raw(form) >> shift) & 3, len(names) - 1)], put, list(names))


CLIMATE_FIELDS = ("automatic", "empty", "current_temperature", "current_humidity", "target_temperature",
                  "target_temperature_low", "target_temperature_high", "target_humidity", "mode")


def _climate_fields() -> Option:
    def get(form: Form) -> list[str]:
        packed = int(form.get("climate_slots_packed") or 0)
        said = [CLIMATE_FIELDS[slot] if (slot := (packed >> (4 * i)) & 15) < len(CLIMATE_FIELDS) else "automatic"
                for i in range(6)]
        while said and said[-1] == "automatic":
            said.pop()
        return said or ["automatic"]

    def put(form: Form, value: Any) -> None:
        wanted = [value] if isinstance(value, str) else list(value or [])
        if len(wanted) > 6:
            raise TileError("fields: at most 6")
        packed = 0
        for i, said in enumerate(wanted):
            if said not in CLIMATE_FIELDS:
                raise _refuse("fields", said, ", ".join(CLIMATE_FIELDS))
            packed |= CLIMATE_FIELDS.index(said) << (4 * i)
        form["climate_slots_packed"] = str(packed)
        # Other contents: the panel lays them out by itself again.
        form["climate_layouts_packed"] = "0"
        form["climate_geometry"] = ""

    return Option("What the small fields inside a tile from 1.5 cells on show, in this order, at most 6; "
                  "[\"automatic\"] lets the panel choose", get, put, list(CLIMATE_FIELDS))


FLOW_NODES = ("solar", "grid", "battery", "battery_charge", "home", "grid_export", "battery_charging")


def _flow_node(index: int, about: str) -> Option:
    def lines(form: Form) -> list[str]:
        said = form.get("flow_entities", "").split("\n")
        return said + [""] * (len(FLOW_NODES) - len(said))

    def put(form: Form, value: Any) -> None:
        said = "" if value is None else str(value).strip()
        if said and not re.match(r"sensor\.[a-z0-9_]+\Z", said):
            raise _refuse(FLOW_NODES[index], value, "a sensor, or empty")
        record = lines(form)
        record[index] = said
        form["flow_entities"] = "\n".join(record).rstrip("\n")

    return Option(about, lambda form: lines(form)[index], put, "an entity of sensor, or empty")


# The devices behind the home: the lines after the nodes, a sensor each and,
# after a tab, an icon of its own.
FLOW_CONSUMERS_MOST = 5


def _flow_consumers() -> Option:
    first = len(FLOW_NODES)

    def get(form: Form) -> list[dict[str, str]]:
        said = []
        for line in form.get("flow_entities", "").split("\n")[first:]:
            sensor, _, icon = line.partition("\t")
            if sensor:
                said.append({"sensor": sensor, "icon": f"mdi:{icon}"} if icon else {"sensor": sensor})
        return said

    def put(form: Form, value: Any) -> None:
        wanted = [value] if isinstance(value, (str, dict)) else list(value or [])
        if len(wanted) > FLOW_CONSUMERS_MOST:
            raise TileError(f"consumers: at most {FLOW_CONSUMERS_MOST}")
        lines = []
        for one in wanted:
            said = one if isinstance(one, dict) else {"sensor": one}
            sensor = str(said.get("sensor") or "").strip()
            icon = str(said.get("icon") or "").strip().removeprefix("mdi:")
            if not re.match(r"sensor\.[a-z0-9_]+\Z", sensor):
                raise _refuse("consumers", sensor, "a sensor for each")
            if icon and not re.match(r"[a-z0-9-]{1,48}\Z", icon):
                raise _refuse("consumers", icon, "an icon like mdi:heat-pump")
            lines.append(f"{sensor}\t{icon}" if icon else sensor)
        nodes = form.get("flow_entities", "").split("\n")[:first]
        nodes += [""] * (first - len(nodes))
        form["flow_entities"] = "\n".join(nodes + lines).rstrip("\n")

    return Option("Devices whose power is a part of the home's, like a heat pump or a wallbox; what they leave stays in the "
                  "home's value. Two need a tile 3 cells wide, more a column beside the home: 3 on 2 cells of height, 5 on 3; "
                  "names show from 4 cells of width on", get, put,
                  f"a list of at most {FLOW_CONSUMERS_MOST}: {{\"sensor\": \"sensor.heat_pump\", \"icon\": \"mdi:heat-pump\"}}, "
                  "the icon only to replace the sensor's own")


def _calendar_more() -> Option:
    fields = ("calendar_entity_2", "calendar_entity_3", "calendar_entity_4")

    def put(form: Form, value: Any) -> None:
        wanted = [value] if isinstance(value, str) else list(value or [])
        if len(wanted) > 3 or any(not re.match(r"calendar\.[a-z0-9_]+\Z", str(said)) for said in wanted):
            raise _refuse("more_calendars", value, "up to three calendar entities")
        for i, name in enumerate(fields):
            form[name] = wanted[i] if i < len(wanted) else ""

    return Option("Up to three more calendars on the same tile", lambda form: [form[f] for f in fields if form.get(f)],
                  put, "a list of calendar entities")


def _camera_entries() -> Option:
    """The entries as "entity" or "entity | title"; the panel completes the rest."""

    def get(form: Form) -> list[str]:
        said = []
        for line in form.get("camera_entries", "").split("\n"):
            cells = line.split("\t")
            if len(cells) >= 2 and cells[1]:
                said.append(cells[1] + (f" | {cells[2]}" if len(cells) > 2 and cells[2] else ""))
        return said

    def put(form: Form, value: Any) -> None:
        wanted = [value] if isinstance(value, str) else list(value or [])
        if len(wanted) > 8:
            raise TileError("entries: at most 8")
        before = {line.split("\t")[1]: line for line in form.get("camera_entries", "").split("\n") if "\t" in line}
        lines = []
        for said in wanted:
            target, _, title = (part.strip() for part in str(said).partition("|"))
            if target in before and not title:
                lines.append(before[target])
                continue
            if not re.match(r"(camera|image)\.[a-z0-9_]+\Z", target):
                raise _refuse("entries", said, "camera or image entities")
            lines.append("\t".join(("h", target, title.replace("\t", " ")[:64], "", "", "")))
        form["camera_entries"] = "\n".join(lines)
        if lines:
            form["camera_entity"] = ""

    return Option("Several cameras or pictures in one tile, up to 8; the popup switches between them. Each as "
                  "\"entity\" or \"entity | title\"", get, put, "a list of camera or image entities")


# --- Types -------------------------------------------------------------------


@dataclass(frozen=True)
class Kind:
    """A tile type."""

    number: int
    about: str
    # The form field of its entity, and the picker list that says which fit.
    entity_field: str = ""
    entities: str = ""
    domains: tuple[str, ...] = ()
    needs_entity: bool = True
    half_height: bool = True
    # The size a new tile gets, and the smallest that shows everything.
    size: tuple[float, float] = (1, 1)
    least: tuple[float, float] = (1, 0.5)
    most: tuple[float, float] | None = None
    options: Mapping[str, Option] = field(default_factory=dict)
    # The panel's own tile: it is moved and named, never made or changed into.
    built_in: bool = False

    @property
    def takes(self) -> tuple[str, ...]:
        return self.domains or LIST_DOMAINS.get(self.entities, ())


SENSOR_LAYOUTS = {
    "value": "0", "graph": "2",
    "bar": "3", "bar_upward": "4", "bar_stripes": "5", "bar_stripes_upward": "6",
    "ring": "13", "ring_value_inside": "11", "ring_stripes": "14", "ring_stripes_value_inside": "12",
    "arc": "7", "arc_value_inside": "8", "arc_stripes": "9", "arc_stripes_value_inside": "10",
    "gauge": "1",
}

_DEVICE_POPUP = {"popup": popup(), "value_size": VALUE_SIZE}

KINDS: dict[str, Kind] = {
    "sensor": Kind(1, "Any sensor: a number or a text. The popup shows its history as a graph.",
                   "sensor_entity", "sensors", options={
                       "layout": choice("layout", "sensor_display_mode",
                                        "value: the number alone. graph: the last 24 hours below it. bar, ring and arc "
                                        "need min and max and suit percentages; from 1x1 on, half height shows the "
                                        "value alone", SENSOR_LAYOUTS),
                       "min": number("min", "sensor_gauge_min", "Lower end of bar, ring and arc", -1e9, 1e9, whole=False),
                       "max": number("max", "sensor_gauge_max", "Upper end of bar, ring and arc", -1e9, 1e9, whole=False),
                       "unit": text("unit", "sensor_unit", "Another unit than Home Assistant's", 15),
                       "decimals": number("decimals", "sensor_decimals",
                                          "Digits after the point; without it the value stays as Home Assistant sends it",
                                          0, 6),
                       "value_size": VALUE_SIZE, "popup": popup(never=True)}),
    "binary_sensor": Kind(20, "A binary sensor in the right words: Open or Closed, Detected or Clear.",
                          "binary_sensor_entity", "binary_sensors",
                          options={"value_size": VALUE_SIZE, "popup": popup()}),
    "energy": Kind(14, "A source of Home Assistant's Energy dashboard (kWh, m³, cost), today's sum.",
                   "energy_entity", options={
                       "layout": choice("layout", "sensor_display_mode", "graph adds today by the hour as bars, from 1x1 on",
                                        {"value": "0", "graph": "2"}),
                       "unit": text("unit", "sensor_unit", "Another unit than Home Assistant's", 15),
                       "decimals": number("decimals", "sensor_decimals", "Digits after the point", 0, 6),
                       "value_size": VALUE_SIZE, "popup": popup()}),
    "power_flow": Kind(28, "Solar, grid, battery and home with the power that flows between them now (W, not kWh).",
                       half_height=False, needs_entity=False, size=(2, 2), least=(2, 2), options={
                           "solar": _flow_node(0, "Power of the solar panels"),
                           "grid": _flow_node(1, "Power from the grid; positive while you draw from it"),
                           "battery": _flow_node(2, "Power of the battery; positive while it discharges"),
                           "battery_charge": _flow_node(3, "The battery's charge in percent"),
                           "home": _flow_node(4, "Power the home uses"),
                           "grid_export": _flow_node(5, "Only with a sensor of its own for each direction: power fed in"),
                           "battery_charging": _flow_node(6, "Only with a sensor for each direction: power into the battery"),
                           "consumers": _flow_consumers(),
                           "head": switch("head", "flow_header", "Show title and icon above it"),
                           "card": switch("card", "flow_no_card", "Show the card behind it", on="0", off="1"),
                           "invert_grid": switch("invert_grid", "flow_grid_invert", "The grid's sensor counts the other way"),
                           "invert_battery": switch("invert_battery", "flow_battery_invert",
                                                    "The battery's sensor counts the other way")}),
    "weather": Kind(12, "The weather now and as many days or hours as fit the width, from 1.5 cells of height.",
                    "weather_entity", "weathers", half_height=False, size=(2, 2), least=(1, 1), options={
                        "forecast": choice("forecast", "weather_forecast", "The next days, or the next hours with the "
                                           "chance of rain", {"days": "days", "hours": "hours"}),
                        "temperature_sensor": entity("temperature_sensor", "weather_temperature_sensor",
                                                     "Your own outdoor sensor for the current temperature", ("sensor",)),
                        "humidity_sensor": entity("humidity_sensor", "weather_humidity_sensor",
                                                  "Your own outdoor sensor for the current humidity", ("sensor",)),
                        "colored_icons": switch("colored_icons", "weather_colored_icons",
                                                "Colored weather icons instead of white outlines"),
                        "popup": popup()}),
    "calendar": Kind(27, "Events of up to four calendars.", "calendar_entity", "calendars", size=(2, 2), options={
        "view": choice("view", "calendar_view", "agenda suits every size, week needs 1.5 cells of height, month 2x2 and "
                       "a panel larger than 480x480, today counts on a half-height tile",
                       {"agenda": "0", "week": "1", "month": "2", "today": "3"}),
        "week_starts": choice("week_starts", "calendar_week_start", "First day of the week",
                              {"automatic": "255", "monday": "1", "sunday": "0", "saturday": "6"}),
        "more_calendars": _calendar_more(), "popup": popup()}),
    "switch": Kind(5, "Lights with a dimmer, sockets, helpers, automations. A light shows its own color.",
                   "switch_entity", "switches", options={
                       "layout": choice("layout", "switch_style", "dimmer: with a slider for the brightness. switch: with a "
                                        "bar that turns on and off. automatic: a dimmer for lights that dim, else a switch. "
                                        "icon_button: no slider, the whole tile is the button",
                                        {"automatic": "3", "dimmer": "2", "switch": "1", "icon_button": "0"}),
                       "orientation": UPRIGHT, "value_size": VALUE_SIZE, "popup": popup()}),
    "cover": Kind(19, "Blinds, curtains, garage doors with their position.", "cover_entity", "covers",
                  options=_DEVICE_POPUP),
    "climate": Kind(17, "A thermostat, radiator valve or air conditioner.", "climate_entity", "climates", options={
        "layout": choice("layout", "climate_view", "What stands in the head beside the icon: the title alone, or the title "
                         "with state and temperature", {"title": "0", "title_and_value": "1"}),
        "fields": _climate_fields(), "popup": popup()}),
    "fan": Kind(26, "A fan with its speed.", "fan_entity", "fans", options={"orientation": UPRIGHT, **_DEVICE_POPUP}),
    "button": Kind(2, "Runs a scene or script or presses a button with one tap. No popup.", "scene_alias", "scenes"),
    "vacuum": Kind(29, "A robot vacuum; from 2x2 on with its map.", "vacuum_entity", "vacuums", size=(2, 2), options={
        "map": entity("map", "vacuum_map", "The map's picture; empty takes the vacuum's own", ("image", "camera")),
        "map_every": number("map_every", "vacuum_every", "Seconds between two pictures of a camera map", 3, 60),
        "popup_layout": choice("popup_layout", "vacuum_layout", "Where the popup shows the map",
                               {"map_left": "0", "map_centered": "1"}), **_DEVICE_POPUP}),
    "number": Kind(21, "Sets a number, for example hot water.", "number_entity", "numbers",
                   options={"value_size": EDIT_SIZE, "popup": popup()}),
    "select": Kind(22, "Picks one of several options.", "select_entity", "selects",
                   options={"value_size": EDIT_SIZE, "popup": popup()}),
    "datetime": Kind(23, "Sets a time or a date.", "datetime_entity", "datetimes",
                     options={"value_size": EDIT_SIZE, "popup": popup()}),
    "media": Kind(15, "A media player with cover, title and controls. The tile can take the cover's colors.",
                  "media_entity", "media", half_height=False, size=(3, 2), least=(2, 1.5), most=(3, 3), options={
                      "volume": switch("volume", "media_volume", "A volume button on the tile"),
                      "more_buttons": switch("more_buttons", "media_more", "On/off, stop, shuffle and repeat behind three dots"),
                      "popup_layout": choice("popup_layout", "media_layout", "Where the popup shows the cover",
                                             {"cover_left": "0", "cover_centered": "1"})}),
    "camera": Kind(18, "A camera or picture, as an icon or with the picture on the tile.", "camera_entity",
                   domains=("camera", "image"), size=(2, 1), options={
                       "shows": choice("shows", "camera_display", "icon: only icon and title. picture: a still image every "
                                       "few seconds. live: moving pictures", {"icon": "0", "picture": "1", "live": "2"}),
                       "every": number("every", "camera_every", "Seconds between two still images", 3, 60),
                       "fit": choice("fit", "camera_fit", "How the picture fills the tile",
                                     {"fill": "fill", "fit": "fit", "original": "original"}),
                       "opens": choice("opens", "camera_tap", "What a tap opens", {"popup": "0", "full_screen": "1"}),
                       "large_view": choice("large_view", "camera_large", "What the popup and the full screen show. live: "
                                            "the video. picture: a still image every so many seconds (large_every)",
                                            {"live": "0", "picture": "1"}),
                       "large_every": number("large_every", "camera_large_every", "Seconds between two still images in the "
                                             "popup and the full screen", 3, 60),
                       "transparency": number("transparency", "camera_transparency", "Of the head over the picture, percent",
                                              0, 100),
                       "head": choice("head", "camera_head", "Color of the head over the picture",
                                      {"automatic": "", "light": "light", "dark": "dark"}),
                       "first": choice("first", "camera_shows", "Which of several entries the tile shows",
                                       {"first": "first", "last_chosen": "last"}),
                       "entries": _camera_entries()}),
    "lock": Kind(24, "A lock. The panel needs a Web Admin password for it.", "lock_entity", "locks", options=_DEVICE_POPUP),
    "alarm_panel": Kind(25, "An alarm panel. The panel needs a Web Admin password for it.", "alarm_entity", "alarm_panels",
                        options=_DEVICE_POPUP),
    "timer": Kind(30, "Starts a timer with one tap; without a length it asks.", needs_entity=False, options={
        "minutes": Option("Length of the timer, 0 asks each time",
                          lambda form: round(int(form.get("timer_length") or 0) / 60, 2),
                          lambda form, value: form.__setitem__(
                              "timer_length", str(int(_number("minutes", value, 0, 1440, False) * 60))), "0 to 1440")}),
    "clock": Kind(9, "The time, the date or both.", needs_entity=False, size=(2, 1), options={
        "time": switch("time", "clock_show_time", "Show the time"),
        "date": switch("date", "clock_show_date", "Show the date"),
        "time_size": choice("time_size", "key_code", "Size of the time",
                            {str(n): str(n) for n in (40, 20, 24, 28, 32, 48, 56, 64, 72, 80, 96)}),
        "date_size": choice("date_size", "key_modifier", "Size of the date",
                            {str(n): str(n) for n in (20, 24, 28, 32, 40, 48, 56, 64, 72)}),
        "time_format": choice("time_format", "clock_time_format", "12 or 24 hours",
                              {"automatic": "0", "24h": "1", "12h": "2"}),
        "border": BORDER}),
    "text": Kind(10, "A text of your own, for example a heading above a group of tiles.", needs_entity=False,
                 size=(2, 0.5), options={
                     "text": text("text", "text_value", "What it says", 255), "text_size": TEXT_SIZE,
                     "align": _text_align(11, ("center", "left", "right"), "Where the text stands, across", "align"),
                     "vertical_align": _text_align(13, ("middle", "top", "bottom"), "Where the text stands, down",
                                                   "vertical_align"),
                     "border": BORDER}),
    "folder": Kind(4, "Opens a page of its own; making one makes the page.", needs_entity=False),
    "animation": Kind(16, "A pixel animation from the microSD card.", needs_entity=False, half_height=False),
    "settings": Kind(7, "Opens the panel's settings.", needs_entity=False, built_in=True),
    "back": Kind(8, "Goes back from a page.", needs_entity=False, built_in=True),
}
NAMES = {kind.number: name for name, kind in KINDS.items()}

# Which colors a type takes (firmware src/types/tile_type_policy.h).
_NO_COLORS = {"power_flow", "calendar", "animation"}
_NUMBER_COLORS = {"sensor", "energy", "number"}
_STATE_COLORS = {"sensor", "binary_sensor", "select", "datetime"}


def color_names(name: str) -> list[str]:
    """What "colors" may hold for a tile of this type."""
    if name in _NO_COLORS:
        return []
    return ["icon_color", "fill", *(["from_cover"] if name == "media" else []),
            *(["state_colors"] if name in _STATE_COLORS else []), *(["number_colors"] if name in _NUMBER_COLORS else [])]


# --- The panel's form of a tile ------------------------------------------------


def _said(tile: Tile, key: str, missing: Any = "") -> str:
    value = tile.get(key)
    if value is None:
        value = missing
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


def _bits(form: Form, tile: Tile, names: Mapping[str, int]) -> None:
    bits = int(tile.get("key_code") or 0)
    for name, bit in names.items():
        form[name] = "1" if bits & bit else "0"


def form_of(tile: Tile) -> Form:
    """The form that stores this tile again, field for field."""
    kind_number = int(tile.get("type") or 0)
    name = NAMES.get(kind_number)
    if name is None:
        raise TileError(f"tile type {kind_number} is unknown; update the HomeTiles Bridge")
    form: Form = {"type": str(kind_number)}
    for key, missing in (("title", ""), ("icon_name", ""), ("icon_disc", 0), ("icon_glow", 1), ("icon_colors", ""),
                         ("col", 0), ("row", 0), ("span_w", 1), ("span_h", 1), ("background_opacity", 255)):
        form[key] = _said(tile, key, missing)
    color = int(tile.get("bg_color") or 0)
    form.update({"bg_color": str(color)} if color else {"bg_color_default": "1"})
    kind = KINDS[name]
    if kind.entity_field:
        form[kind.entity_field] = _said(tile, "scene_alias" if name == "button" else "sensor_entity")
    if "popup" in kind.options:
        form["popup_open_mode"] = _said(tile, "popup_open_mode", 1)
    if name in ("sensor", "energy"):
        form["sensor_unit"] = _said(tile, "sensor_unit")
        decimals = tile.get("sensor_decimals")
        if decimals is not None and int(decimals) >= 0:
            form["sensor_decimals"] = str(int(decimals))
        form["sensor_display_mode"] = _said(tile, "sensor_display_mode", 0)
        form["sensor_value_font"] = _said(tile, "sensor_value_font", 0)
        form["sensor_value_y_offset"] = _said(tile, "sensor_value_y_offset", 0)
    if name == "sensor":
        for key, missing in (("sensor_gauge_min", 0), ("sensor_gauge_max", 100), ("sensor_gauge_arc", 100),
                             ("sensor_gauge_size", 350), ("sensor_gauge_y_offset", 12), ("sensor_graph_height", 60)):
            form[key] = _said(tile, key, missing)
    elif name in ("binary_sensor", "switch", "cover", "number", "select", "datetime", "lock", "alarm_panel", "fan", "vacuum"):
        form["sensor_value_font"] = _said(tile, "sensor_value_font", 0)
    if name == "switch":
        form["switch_style"] = _said(tile, "switch_style", 0)
    if name in ("switch", "fan"):
        form["bar_orientation"] = _said(tile, "bar_orientation", 0)
    if name == "weather":
        form["weather_temperature_sensor"] = _said(tile, "weather_temperature_sensor")
        form["weather_humidity_sensor"] = _said(tile, "weather_humidity_sensor")
        form["weather_colored_icons"] = "0" if int(tile.get("sensor_display_mode") or 0) == 1 else "1"
        # A firmware before v0.9.14b36 has no hours and keeps ignoring the field.
        form["weather_forecast"] = "hours" if int(_said(tile, "sensor_decimals", 0) or 0) == 1 else "days"
    elif name == "media":
        form["media_layout"] = "1" if int(tile.get("sensor_display_mode") or 0) == 1 else "0"
        _bits(form, tile, {"media_volume": 1, "media_more": 2})
    elif name == "power_flow":
        form["flow_entities"] = _said(tile, "flow_entities")
        _bits(form, tile, {"flow_header": 1, "flow_no_card": 2, "flow_grid_invert": 4, "flow_battery_invert": 8})
    elif name == "climate":
        form["climate_view"] = "1" if int(tile.get("sensor_display_mode") or 0) == 1 else "0"
        form["climate_slots_packed"] = _said(tile, "sensor_gauge_min", 0)
        packed = int(tile.get("sensor_gauge_max") or 0)
        form["climate_layouts_packed"] = str(packed & 0xFFF if packed & 0xFFFF0000 == 0x434C0000 else 0)
        form["climate_geometry"] = _said(tile, "scene_alias")
    elif name == "calendar":
        calendars = (_said(tile, "sensor_entity").replace(",", "\n").split("\n") + [""] * 4)[:4]
        for i, field_name in enumerate(("calendar_entity", "calendar_entity_2", "calendar_entity_3", "calendar_entity_4")):
            form[field_name] = calendars[i].strip()
        form["calendar_view"] = _said(tile, "sensor_display_mode", 0)
        week = int(tile.get("sensor_decimals") if tile.get("sensor_decimals") is not None else -1)
        form["calendar_week_start"] = str(week if week in (0, 1, 6) else 255)
    elif name == "vacuum":
        form["vacuum_layout"] = "1" if int(tile.get("sensor_display_mode") or 0) == 1 else "0"
        form["vacuum_map"] = _said(tile, "vacuum_map")
        form["vacuum_every"] = _said(tile, "image_slideshow_sec", 5)
    elif name == "camera":
        form.update(_camera_form(tile))
    elif name == "timer":
        form["timer_length"] = _said(tile, "sensor_gauge_min", 0)
    elif name == "clock":
        flags = int(tile.get("sensor_decimals") or 1)
        form["clock_show_time"] = "1" if flags & 1 or flags < 0 else "0"
        form["clock_show_date"] = "1" if flags > 0 and flags & 2 else "0"
        form["key_code"] = _said(tile, "key_code", 40)
        form["key_modifier"] = _said(tile, "key_modifier", 20)
        form["clock_time_format"] = _said(tile, "sensor_gauge_min", 0)
        form["clock_date_format"] = _said(tile, "sensor_gauge_max", 0)
    elif name == "text":
        form["text_value"] = _said(tile, "scene_alias")
        form["text_value_font"] = _said(tile, "sensor_value_font", 0)
        form["text_options"] = _said(tile, "sensor_gauge_max", 100)
    elif name == "folder":
        form["navigate_target"] = _said(tile, "navigate_target", 0)
    elif name == "animation":
        form["animation_file"] = _said(tile, "scene_alias")
        form["animation_fps"] = _said(tile, "image_slideshow_sec", 10)
        form["animation_fit"] = _said(tile, "sensor_display_mode", 0)
        form["animation_zoom"] = _said(tile, "sensor_gauge_max", 100)
    if name in ("clock", "text", "back"):
        form["tile_border"] = "0" if int(tile.get("sensor_display_mode") or 0) == 1 else "1"
    return form


# types/camera/picture.h: the picture's settings in the tile's spare bytes.
_CAMERA_LIVE = 1
_CAMERA_FITS = {0: "fill", 1: "fit", 2: "original"}


def _camera_form(tile: Tile) -> Form:
    marks = int(tile.get("key_modifier") or 0)
    every = int(tile.get("image_slideshow_sec") or 0)
    shows_picture = int(tile.get("sensor_display_mode") or 0) == 1
    # The popup's own interval; a tile from before it had one shows it at its own.
    large_every = int(tile.get("sensor_gauge_min") or 0)
    return {
        "camera_entries": _said(tile, "camera_entries"),
        "camera_shows": "last" if marks & 8 else "first",
        "camera_display": "0" if not shows_picture else "2" if every == _CAMERA_LIVE else "1",
        "camera_fit": _CAMERA_FITS.get(int(tile.get("sensor_decimals") or 0), "fill"),
        "camera_every": str(every if every >= 3 else 10),
        "camera_transparency": _said(tile, "key_code", 0),
        "camera_head": "light" if marks & 2 else "dark" if marks & 4 else "",
        "camera_tap": "1" if marks & 1 else "0",
        "camera_large": "1" if marks & 16 else "0",
        "camera_large_every": str(large_every if 3 <= large_every <= 60 else every if every >= 3 else 10),
    }


# --- Colors --------------------------------------------------------------------

_COLOR = re.compile(r"#?([0-9A-Fa-f]{6})\Z")
_ICON = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
MOST_STATES = 6
# What the Web Admin's "Fill" writes (grid-preview.js ICON_FILL_DEFAULT).
_FILL = 20


def _color(name: str, value: Any) -> str:
    found = _COLOR.match(str(value).strip())
    if not found:
        raise _refuse(name, value, "a color like #FF9800")
    return found.group(1).upper()


def read_colors(record: str) -> dict[str, Any]:
    """The icon's colors in words (firmware tile_icon_colors.h, "v2")."""
    lines = record.split("\n") if record else []
    if not lines or lines[0] != "v2":
        return {}
    said: dict[str, Any] = {}
    if len(lines) > 1 and _COLOR.match(lines[1]):
        said["icon_color"] = "#" + lines[1]
    states: list[dict[str, Any]] = []
    for line in lines[2:]:
        word, _, rest = line.partition(" ")
        if word == "fill" and rest.isdigit() and int(rest):
            said["fill"] = True
        elif word == "cover":
            said["from_cover"] = True
        elif word == "src":
            said["colors_follow"] = rest.split(" ")[1] if " " in rest else rest
        elif word.rstrip("+-") in ("is", "has"):
            mark, _, value = rest.partition(" ")
            color, _, icon = mark.partition(",")
            state: dict[str, Any] = {"state": value, "color": "#" + color}
            if word.startswith("has"):
                state["contains"] = True
            if icon:
                state["icon"] = icon
            if word.endswith("+"):
                state["fill"] = True
            states.append(state)
        elif word == "bar":
            cells = rest.split(" ")
            try:
                low, high = float(cells[1]), float(cells[2])
                stops = []
                for cell in cells[3:]:
                    at, _, mark = cell.partition(":")
                    color, _, icon = mark.partition(",")
                    stop = {"from": round(low + (high - low) * int(at) / 1000, 3), "color": "#" + color}
                    if icon:
                        stop["icon"] = icon
                    stops.append(stop)
                said["number_colors"] = {"min": low, "max": high, "blend": cells[0] == "smooth", "stops": stops}
            except (IndexError, ValueError):
                continue
    if states:
        said["state_colors"] = states
    return said


def _icon_of(mark: Mapping[str, Any]) -> str:
    icon = normal_icon(mark.get("icon"))
    return f",{icon}" if icon else ""


def write_colors(record: str, changes: Mapping[str, Any]) -> str:
    """The record with these colors changed; what is not named stays."""
    lines = record.split("\n") if record.startswith("v2") else ["v2", ""]
    while len(lines) < 2:
        lines.append("")
    rest = lines[2:]

    def without(*words: str) -> list[str]:
        return [line for line in rest if line.partition(" ")[0] not in words]

    if "icon_color" in changes:
        value = changes["icon_color"]
        lines[1] = "" if value in (None, "", "automatic") else _color("icon_color", value)
    if "fill" in changes:
        rest = without("fill")
        if _truth("fill", changes["fill"]):
            rest.insert(0, f"fill {_FILL}")
    if "from_cover" in changes:
        rest = without("cover")
        if _truth("from_cover", changes["from_cover"]):
            rest.append(f"cover icon tile={_FILL}")
    if "number_colors" in changes:
        rest = without("bar")
        bar = changes["number_colors"]
        if bar:
            rest.append(_bar(bar))
    if "state_colors" in changes:
        rest = without("is", "is+", "is-", "has", "has+", "has-")
        states = changes["state_colors"] or []
        if len(states) > MOST_STATES:
            raise TileError(f"state_colors: at most {MOST_STATES}")
        for state in states:
            value = str(state.get("state", "")).strip()
            if not value or len(value.encode()) > 32 or "\n" in value:
                raise TileError("state_colors: each needs \"state\", the state's text (at most 32 bytes)")
            word = ("has" if state.get("contains") else "is") + ("+" if state.get("fill") else "")
            rest.append(f"{word} {_color('state_colors', state.get('color'))}{_icon_of(state)} {value}")
    # The panel's own order: fill, cover, source, bar, states.
    order = {"fill": 0, "cover": 1, "src": 2, "bar": 3}
    rest = sorted((line for line in rest if line), key=lambda line: order.get(line.partition(" ")[0], 4))
    return "" if not lines[1] and not rest else "\n".join(["v2", lines[1], *rest])


def _bar(bar: Mapping[str, Any]) -> str:
    try:
        low, high = float(bar["min"]), float(bar["max"])
        stops = [(float(stop["from"]), _color("number_colors", stop.get("color")), _icon_of(stop)) for stop in bar["stops"]]
    except (KeyError, TypeError, ValueError) as error:
        if isinstance(error, TileError):
            raise
        raise TileError("number_colors needs \"min\", \"max\" and \"stops\", each with \"from\" and \"color\"") from None
    if not low < high or not 2 <= len(stops) <= 6 or any(not low <= at <= high for at, _, _ in stops):
        raise TileError("number_colors: 2 to 6 stops between min and max, min below max")
    marks = [f"{round((at - low) / (high - low) * 1000)}:{color}{icon}" for at, color, icon in sorted(stops)]
    return f"bar {'smooth' if bar.get('blend', True) else 'steps'} {low:g} {high:g} " + " ".join(marks)


COLOR_HELP = {
    "icon_color": "A color like #FF9800, or automatic: the entity's own (a light shows its real color)",
    "fill": "true colors the whole tile with the icon's color",
    "from_cover": "Media tiles only: icon and tile take the colors of the cover",
    "state_colors": "Colors by the entity's state, at most 6, the first that fits counts: [{\"state\": \"on\", \"color\": "
                    "\"#FFB300\", \"icon\": \"door-open\", \"fill\": true, \"contains\": false}]; only state and color are needed",
    "number_colors": "Colors by a number: {\"min\": 0, \"max\": 100, \"blend\": true, \"stops\": [{\"from\": 0, \"color\": "
                     "\"#42A5F5\"}, {\"from\": 80, \"color\": \"#EF5350\"}]}, 2 to 6 stops",
}


def normal_icon(value: Any) -> str:
    """An MDI icon's name as the panel stores it; "none" hides the icon."""
    said = str(value or "").strip().lower()
    for prefix in ("mdi:", "mdi-"):
        said = said.removeprefix(prefix)
    if said and not _ICON.match(said):
        raise _refuse("icon", value, "the name of a Material Design icon, for example sofa")
    return said


# --- In words --------------------------------------------------------------------


def describe(tile: Tile) -> dict[str, Any]:
    """A tile in the names of this file; only what differs from a new one."""
    name = NAMES.get(int(tile.get("type") or 0))
    if name is None:
        return {"id": tile.get("view_id"), "type": "unknown"}
    kind, form = KINDS[name], form_of(tile)
    said: dict[str, Any] = {"id": tile.get("view_id"), "type": name, "title": form["title"]}
    if form["icon_name"]:
        said["icon"] = form["icon_name"]
    if kind.entity_field and form.get(kind.entity_field):
        said["entity"] = form[kind.entity_field]
    if tile.get("layout_hidden"):
        said["placed"] = False
    else:
        said["position"] = [_plain(tile.get("col")), _plain(tile.get("row"))]
    said["size"] = [_plain(tile.get("span_w")), _plain(tile.get("span_h"))]
    if name == "folder":
        said["page"] = tile.get("navigate_target")
    usual = new_form(name)
    options = {}
    for option_name, option in kind.options.items():
        value = option.get(form)
        if value not in (None, "") and value != option.get(usual):
            options[option_name] = value
    if options:
        said["options"] = options
    if colors := read_colors(form["icon_colors"]):
        said["colors"] = colors
    return said


def _plain(value: Any) -> Any:
    number_ = float(value or 0)
    return int(number_) if number_ == int(number_) else number_


def new_form(name: str) -> Form:
    """A new tile of this type, as the Web Admin starts one."""
    kind = KINDS[name]
    form = form_of({"type": kind.number, "popup_open_mode": 1, "span_w": kind.size[0], "span_h": kind.size[1]})
    if name == "switch":
        form["switch_style"] = "3"
    elif name in ("number", "select", "datetime"):
        form["sensor_value_font"] = "2"
    elif name == "energy":
        form["sensor_decimals"] = "1"
    return form


def apply(form: Form, name: str, *, title: Any = None, icon: Any = None, entity_id: Any = None,
          size: Any = None, position: Any = None, options: Mapping[str, Any] | None = None,
          colors: Mapping[str, Any] | None = None) -> Form:
    """A copy of the form with these changes. Raises TileError with the reason."""
    kind, form = KINDS[name], dict(form)
    if title is not None:
        said = str(title).replace("\r", "")
        if len(said.encode()) > 255 or said.count("\n") > 1:
            raise TileError("title: at most 255 bytes in two lines")
        form["title"] = said
    if icon is not None:
        form["icon_name"] = normal_icon(icon)
    if entity_id is not None:
        if not kind.entity_field:
            raise TileError(f"a {name} tile takes no entity" + (", its options name them" if kind.options else ""))
        said = str(entity_id).strip()
        if name != "energy" and said.split(".", 1)[0] not in kind.takes:
            raise _refuse("entity", entity_id, "entities of " + ", ".join(kind.takes))
        form[kind.entity_field] = said
        if name == "camera":
            form["camera_entries"] = ""
    if size is not None:
        form["span_w"], form["span_h"] = (f"{n:g}" for n in checked_size(name, size))
    if position is not None:
        form["col"], form["row"] = (f"{n:g}" for n in _pair("position", position))
    for option_name, value in (options or {}).items():
        option = kind.options.get(option_name)
        if option is None:
            raise TileError(f"a {name} tile has no option {option_name!r}; it has: " + (", ".join(kind.options) or "none"))
        option.put(form, value)
    if name == "clock" and form["clock_show_time"] == form["clock_show_date"] == "0":
        raise TileError("a clock tile shows the time, the date or both, not neither")
    if colors:
        unknown = [key for key in colors if key not in color_names(name)]
        if unknown:
            raise TileError(f"the colors of a {name} tile have no {unknown[0]!r}; there is: "
                            + (", ".join(color_names(name)) or "nothing to set"))
        form["icon_colors"] = write_colors(form["icon_colors"], colors)
    return form


PLACE = ("col", "row", "span_w", "span_h")


def edited(tile: Tile, name: str | None, columns: float, rows: float, **changes: Any) -> tuple[Form, Form, str]:
    """A tile's form as it is, with these changes, and its type then."""
    old_name = NAMES.get(tile["type"], "")
    old_form, name = form_of(tile), name or old_name
    form = old_form
    if name != old_name:
        # Another type starts anew, in the same place with the same name.
        form = {**new_form(name), **{key: old_form[key] for key in ("title", "icon_name", *PLACE)}}
        changes.setdefault("size", [max(float(form["span_w"]), KINDS[name].least[0]),
                                    max(float(form["span_h"]), KINDS[name].least[1])])
    form = apply(form, name, **changes)
    if changes.get("size") is not None and changes.get("position") is None:
        # Larger at the edge: it grows to the other side.
        for start, span, most in (("col", "span_w", columns), ("row", "span_h", rows)):
            form[start] = f"{max(0.0, min(float(form[start]), most - float(form[span]))):g}"
    return old_form, form, name


def _pair(name: str, value: Any) -> tuple[float, float]:
    try:
        first, second = (float(part) for part in value)
    except (TypeError, ValueError):
        raise _refuse(name, value, "two numbers, for example [2, 1]") from None
    if any(part < 0 or part * 2 != int(part * 2) for part in (first, second)):
        raise _refuse(name, value, "steps of 0.5")
    return first, second


def checked_size(name: str, size: Any) -> tuple[float, float]:
    kind = KINDS[name]
    width, height = _pair("size", size)
    if width < 1 or height < (0.5 if kind.half_height else 1):
        raise TileError(f"size: a {name} tile is at least 1 wide and {'0.5' if kind.half_height else '1'} high")
    if width < kind.least[0] or height < kind.least[1] or (
            kind.most and (width > kind.most[0] or height > kind.most[1])):
        most = f" and at most {kind.most[0]:g}x{kind.most[1]:g}" if kind.most else ""
        raise TileError(f"size: a {name} tile is at least {kind.least[0]:g}x{kind.least[1]:g}{most}")
    return width, height


def missing_entity(form: Form, name: str) -> bool:
    kind = KINDS[name]
    if name == "camera" and form.get("camera_entries"):
        return False
    return bool(kind.needs_entity and kind.entity_field and not form.get(kind.entity_field))


def entities_of(form: Form, name: str) -> list[str]:
    """Every entity this form names, to check that Home Assistant has it."""
    kind = KINDS[name]
    said = [form.get(kind.entity_field, "")] if kind.entity_field else []
    for key in ("weather_temperature_sensor", "weather_humidity_sensor", "vacuum_map", "calendar_entity_2",
                "calendar_entity_3", "calendar_entity_4"):
        said.append(form.get(key, ""))
    said += [line.split("\t")[0] for line in form.get("flow_entities", "").split("\n")]
    said += [line.split("\t")[1] for line in form.get("camera_entries", "").split("\n") if line.startswith("h\t")]
    return [entity_id for entity_id in dict.fromkeys(said) if entity_id]


def catalogue(name: str | None = None) -> dict[str, Any]:
    """All types in one line each, or one type with everything it can."""
    if name is None:
        return {key: kind.about for key, kind in KINDS.items() if not kind.built_in}
    kind = KINDS.get(name)
    if kind is None:
        raise TileError(f"no tile type {name!r}; there are: " + ", ".join(k for k, v in KINDS.items() if not v.built_in))
    said: dict[str, Any] = {"type": name, "about": kind.about}
    if kind.entity_field:
        said["entity"] = "a source of the Energy dashboard" if name == "energy" else "one of " + ", ".join(kind.takes)
    said["size"] = {"usual": list(kind.size), "smallest": [max(1, kind.least[0]), kind.least[1]],
                    **({"largest": list(kind.most)} if kind.most else {}), "steps": 0.5}
    said["options"] = {key: {"about": option.about, "values": option.values} for key, option in kind.options.items()}
    if names := color_names(name):
        said["colors"] = {key: COLOR_HELP[key] for key in names}
    return said
