"""Several tiles of a page in one go: where each of them goes, worked out
before the panel is asked.

One tile by itself costs the panel a save of the whole page and several
questions; a page built that way took minutes (user 2026-12-27). Here the whole
page is planned first, so the panel gets it with one request and saves once.

No Home Assistant import, so it is unit tested.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import dashboard_room as room
from . import dashboard_tiles as tiles
from .dashboard_tiles import Form, TileError

WORDS = ("tile", "type", "entity", "title", "icon", "position", "size", "options", "colors")
FOLDER = "folder"

# page, columns, rows, size -> the first free place
FreePlace = Callable[[list[dict], float, float, tuple[float, float]], tuple[float, float] | None]


@dataclass
class Wanted:
    """A tile that is new or changes."""

    label: str
    name: str
    form: Form
    before: dict | None = None
    old_form: Form | None = None
    rect: room.Rect | None = None

    def put(self, rect: room.Rect) -> None:
        self.rect = rect
        self.form = {**self.form, **{key: f"{part:g}" for key, part in zip(tiles.PLACE, room.cells(rect))}}


@dataclass
class Plan:
    # What goes, tiles that only get another place, and what is new or changes.
    gone: list[dict] = field(default_factory=list)
    places: dict[int, room.Rect] = field(default_factory=dict)
    wanted: list[Wanted] = field(default_factory=list)


def _label(number: int, said: Any) -> str:
    title = said.get("title") or said.get("entity") if isinstance(said, Mapping) else None
    return f"tiles[{number}]" + (f" {title}" if title else "")


def _wanted(number: int, said: Any, here: Mapping[int, dict], columns: float, rows: float) -> tuple[Wanted, bool]:
    """One entry of the list, and whether it names a place or gets another size."""
    if not isinstance(said, Mapping):
        raise TileError("a tile is an object like {\"type\": \"switch\", \"entity\": \"light.kitchen\"}")
    said = {key: value for key, value in said.items() if value is not None}
    if unknown := [key for key in said if key not in WORDS]:
        raise TileError(f"there is no {unknown[0]!r}; a tile has: " + ", ".join(WORDS))
    name, tile_id = said.pop("type", None), said.pop("tile", None)
    if name is not None and (name not in tiles.KINDS or tiles.KINDS[name].built_in):
        raise TileError(f"no tile type {name!r}; there are: " + ", ".join(tiles.catalogue()))
    if "entity" in said:
        said["entity_id"] = said.pop("entity")
    placed = "position" in said
    if tile_id is None:
        if name is None:
            raise TileError("a new tile needs a type: " + ", ".join(tiles.catalogue()))
        said["size"] = tiles.checked_size(name, said.get("size") or tiles.KINDS[name].size)
        one = Wanted(_label(number, said), name, tiles.apply(tiles.new_form(name), name, **said))
    else:
        before = here.get(int(tile_id)) if str(tile_id).isdigit() else None
        if before is None:
            raise TileError(f"there is no tile {tile_id} on this page")
        if tiles.KINDS.get(tiles.NAMES.get(before["type"], "")) and tiles.KINDS[tiles.NAMES[before["type"]]].built_in:
            raise TileError(f"the {tiles.NAMES[before['type']]} tile stays as it is")
        old_form, form, name = tiles.edited(before, name, columns, rows, **said)
        one = Wanted(_label(number, said), name, form, before, old_form)
        placed = placed or (not before.get("layout_hidden") and any(form[key] != old_form[key] for key in tiles.PLACE))
    if placed:
        one.rect = room.halves(one.form[key] for key in tiles.PLACE)
        if one.rect[0] + one.rect[2] > round(columns * 2) or one.rect[1] + one.rect[3] > round(rows * 2):
            raise TileError(f"it does not fit there; the page is {columns} wide and {rows} high")
    return one, placed


def plan(found: list[dict], wanted: Any, replace: bool, columns: float, rows: float, free_place: FreePlace) -> Plan:
    """Raises TileError, naming the entry, before anything has changed."""
    if not isinstance(wanted, (list, tuple)) or not wanted:
        raise TileError("tiles: a list of tiles, for example [{\"type\": \"switch\", \"entity\": \"light.kitchen\"}]")
    here = {tile["view_id"]: tile for tile in found if tile.get("view_id")}
    said = Plan()
    fixed: dict[Any, room.Rect] = {}
    owner: dict[Any, Wanted] = {}
    for number, entry in enumerate(wanted):
        label = _label(number, entry)
        try:
            one, placed = _wanted(number, entry, here, columns, rows)
        except TileError as error:
            raise TileError(f"{label}: {error}") from None
        key = one.before["view_id"] if one.before else ("new", number)
        if key in owner:
            raise TileError(f"{label}: tile {key} is in the list twice")
        owner[key] = one
        said.wanted.append(one)
        if placed:
            if other := next((name for name, rect in fixed.items() if room.overlap(rect, one.rect)), None):
                raise TileError(f"{owner[other].label} and {label} would lie on each other")
            fixed[key] = one.rect
    if replace:
        # Never a page's own tile, nor what lies beside the page.
        said.gone = [tile for tile in found if tile.get("view_id") not in owner and not tile.get("layout_hidden")
                     and tiles.NAMES.get(tile["type"]) != FOLDER
                     and not getattr(tiles.KINDS.get(tiles.NAMES.get(tile["type"], "")), "built_in", False)]
    gone = {tile["view_id"] for tile in said.gone}
    now = {tile["view_id"]: room.halves(tile.get(key) for key in tiles.PLACE)
           for tile in sorted(found, key=lambda tile: tile.get("index", 0))
           if tile.get("view_id") and tile["view_id"] not in gone and not tile.get("layout_hidden")}
    moved = room.make_room(now, fixed, round(columns * 2), round(rows * 2))
    full = f"there is no room for all of them; the page is {columns} wide and {rows} high"
    if moved is None:
        raise TileError(full)
    after = {**now, **fixed, **moved}
    for key, one in owner.items():
        if key not in after:
            size = room.halves((one.form["span_w"], one.form["span_h"]))
            taken = [dict(zip(tiles.PLACE, room.cells(rect))) for rect in after.values()]
            place = free_place(taken, columns, rows, (size[0] / 2, size[1] / 2))
            if place is None:
                raise TileError(f"{one.label}: {full}")
            after[key] = (*room.halves(place), *size)
        one.put(after[key])
    said.places = {name: rect for name, rect in after.items() if name in now and rect != now[name]}
    return said
