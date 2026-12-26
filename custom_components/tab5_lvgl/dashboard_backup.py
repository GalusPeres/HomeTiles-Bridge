"""A panel's whole dashboard as the file its Web Admin exports, and back.

The same format (version 3), so a file from here can be imported in the Web
Admin and the other way round. Importing here takes a file from a panel with
the same screen and grid; the Web Admin also fits one from another size.

No Home Assistant import, so everything here is unit tested.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import json
from typing import Any

from . import dashboard_tiles as tiles
from .dashboard_tiles import TileError

Request = Callable[[str, str, Mapping[str, Any] | None], Awaitable[Any]]

SCREENSAVER = 65534
SETTINGS, BACK, FOLDER = 7, 8, 4
_SCREENSAVER_KEYS = (
    "use_wallpapers", "shuffle", "tile_shadow", "tile_border", "show_time", "show_date", "show_weekday", "clock_shadow",
    "time_format", "date_format", "time_alignment", "date_alignment", "time_font_size", "date_font_size", "clock_x",
    "clock_y", "duration_seconds", "wallpapers")


def _exported(tile: Mapping[str, Any]) -> dict[str, Any]:
    """A tile without a folder's PIN; whether there is one stays on the panel."""
    return {key: value for key, value in tile.items() if key not in ("folder_pin", "folder_pin_enabled")}


async def export(request: Request, exported_at: str) -> dict[str, Any]:
    info = await request("GET", "/api/dashboard", None)
    folders = await request("GET", "/api/folders", None)
    saver = await request("GET", "/api/screensaver", None)
    layouts = await request("GET", "/api/layouts", None)

    async def grid(folder: int) -> list[dict]:
        return [_exported(tile) for tile in await request("GET", "/api/tiles", {"folder": folder, "layout": "classic"})]
    grids = {str(folder["id"]): await grid(folder["id"]) for folder in folders}
    settings = layouts.get("settings") or {}
    parked = settings.get("tile") or {}
    return {
        "version": 3,
        "exported_at": exported_at,
        "folders": [{key: folder.get(key) for key in ("id", "parent_id", "name", "icon_name")} for folder in folders],
        "grids": grids,
        "settings_tile": {"hidden": True, **{key: parked.get(key) for key in (
            "title", "icon_name", "bg_color", "col", "row", "span_w", "span_h")}} if settings.get("hidden") else {"hidden": False},
        "layouts": {
            "screen_width": info["screen"][0], "screen_height": info["screen"][1],
            "grids": {key: info["grids"].get(key) for key in ("bar", "portrait")},
            "active": layouts.get("stored"), "places": layouts.get("places"), "clock": layouts.get("clock"),
            "settings_parked": settings.get("parked"), "parked_settings_view": parked.get("view_id"),
        },
        "screensaver": {
            "version": 2,
            "config": {"version": saver.get("version", 1), **{key: saver.get(key) for key in _SCREENSAVER_KEYS if key in saver}},
            "grid": await grid(SCREENSAVER),
            "source_layout": {key: saver.get(key) for key in ("screen_width", "screen_height", "grid_cols", "grid_rows")},
        },
    }


def _filled(grid: Any) -> list[dict]:
    return [tile for tile in grid or [] if isinstance(tile, dict) and int(tile.get("type") or 0)]


def check(backup: Any, info: Mapping[str, Any]) -> None:
    """Refuses a file that would not come back whole, before anything is written."""
    if not isinstance(backup, dict) or not isinstance(backup.get("grids"), dict) or "0" not in backup["grids"]:
        raise TileError("this is no HomeTiles backup: it has no \"grids\" with a Home page \"0\"")
    layouts = backup.get("layouts") or {}
    source = (backup.get("screensaver") or {}).get("source_layout") or {}
    here = info["grids"]["classic"]
    screen = [layouts.get("screen_width"), layouts.get("screen_height")]
    if screen != list(info["screen"]) or [source.get("grid_cols"), source.get("grid_rows")] != list(here):
        raise TileError(f"this backup is from a panel with another screen ({screen[0]}x{screen[1]}, this one has "
                        f"{info['screen'][0]}x{info['screen'][1]}); import it in the panel's Web Admin, which fits it in")
    for folder, grid in backup["grids"].items():
        taken: set[tuple[int, int]] = set()
        for tile in _filled(grid):
            name = tile.get("title") or tiles.NAMES.get(int(tile["type"]), "?")
            tiles.form_of(tile)  # Every type is known.
            if tile.get("layout_hidden"):
                continue
            col, row, width, height = (round(float(tile.get(key) or 0) * 2) for key in ("col", "row", "span_w", "span_h"))
            cells = {(x, y) for x in range(col, col + width) for y in range(row, row + height)}
            if col + width > here[0] * 2 or row + height > here[1] * 2 or cells & taken:
                raise TileError(f"the tile {name!r} on page {folder} lies on another one or beside the grid")
            taken |= cells


class Import:
    """Writes a backup over a panel's dashboard, page by page."""

    def __init__(self, request: Request, post: Callable[[str, Mapping[str, Any]], Awaitable[dict]], backup: Mapping[str, Any]) -> None:
        self._request = request
        self._post = post
        self._backup = backup
        # The backup's page -> the panel's page.
        self._pages = {0: 0}
        # The backup's page and tile -> the panel's page and slot.
        self._slots: list[tuple[int, int, int, int]] = []

    async def run(self) -> dict[str, Any]:
        grids = self._backup["grids"]
        waiting = [int(folder) for folder in grids if folder != "0" and folder.isdigit()]
        written = await self._page(0, grids["0"], SETTINGS)
        while ready := [folder for folder in waiting if folder in self._pages]:
            for folder in ready:
                waiting.remove(folder)
                written += await self._page(folder, grids[str(folder)], BACK)
        saver = self._backup.get("screensaver") or {}
        if isinstance(saver.get("config"), dict):
            await self._post("/api/screensaver", {"plain": json.dumps(saver["config"])})
        if isinstance(saver.get("grid"), list):
            written += await self._screensaver(saver["grid"])
        await self._layouts()
        # A page no folder tile leads to cannot be reached on the panel either.
        return {"done": "imported", "pages": len(self._pages), "tiles": written, "left_out_pages": waiting}

    async def _put(self, page: int, slot: int, tile: Mapping[str, Any], spots: Mapping[str, Any]) -> dict:
        form = {**tiles.form_of(tile), "folder": page, "index": slot, "layout": "classic"}
        if tile.get("layout_hidden"):
            form["layout_hidden"] = "1"
            spot = spots.get(str(tile.get("view_id")))
            if isinstance(spot, list) and len(spot) == 4:
                form["layout_spot"] = ",".join(str(part) for part in spot)
        if form["type"] == str(FOLDER):
            form["navigate_target"] = self._pages.get(int(tile.get("navigate_target") or 0), 0)
        return await self._post("/api/tiles", form)

    async def _page(self, source: int, grid: Any, own_type: int) -> int:
        """One page. Its Settings or Back tile stays the panel's and takes the
        place it has in the backup."""
        target = self._pages[source]
        now = await self._request("GET", "/api/tiles", {"folder": target, "layout": "classic"})
        own = next((slot for slot, tile in enumerate(now) if tile.get("type") == own_type), None)
        spots = ((self._backup.get("layouts") or {}).get("places") or {}).get("classic_parked", {}).get(str(source), {})
        for slot, tile in enumerate(now):
            if slot != own and tile.get("type"):
                await self._post("/api/tiles", {"folder": target, "index": slot, "type": 0, "delete_folder": 1, "layout": "classic"})
        filled = _filled(grid)
        system = next((tile for tile in filled if int(tile["type"]) == own_type), None)
        free = [slot for slot in range(len(now)) if slot != own]
        if own is not None and system is not None:
            await self._put(target, own, system, spots)
            self._slots.append((source, int(system.get("view_id") or 0), target, own))
        written = 0
        for tile in filled:
            if int(tile["type"]) in (SETTINGS, BACK):
                continue
            slot = free.pop(0)
            answer = await self._put(target, slot, tile, spots)
            written += 1
            self._slots.append((source, int(tile.get("view_id") or 0), target, slot))
            if int(tile["type"]) == FOLDER and answer.get("navigate_target"):
                self._pages.setdefault(int(tile.get("navigate_target") or 0), int(answer["navigate_target"]))
        return written

    async def _screensaver(self, grid: list) -> int:
        now = await self._request("GET", "/api/tiles", {"folder": SCREENSAVER, "layout": "classic"})
        for slot, tile in enumerate(now):
            if tile.get("type"):
                await self._post("/api/tiles", {"folder": SCREENSAVER, "index": slot, "type": 0, "layout": "classic"})
        spots = ((self._backup.get("layouts") or {}).get("places") or {}).get("classic_parked", {}).get(str(SCREENSAVER), {})
        written = 0
        for slot, tile in enumerate(grid):
            if int(tile.get("type") or 0):
                await self._put(SCREENSAVER, slot, {**tile, "view_id": slot + 1}, spots)
                written += 1
        return written

    async def _layouts(self) -> None:
        """The places in the other layouts, the pages of the head bar and the
        screensaver's clock follow their tiles, which have new numbers now."""
        layouts = self._backup.get("layouts") or {}
        places = layouts.get("places") or {}
        tiles_now = {target: await self._request("GET", "/api/tiles", {"folder": target, "layout": "classic"})
                     for target in dict.fromkeys(slot[2] for slot in self._slots)}
        pages = [self._pages.get(int(page), 0) if page else 0 for page in places.get("pages") or []]
        parked = layouts.get("settings_parked") or []
        for number, key in enumerate(("classic", "bar", "portrait")):
            asked: dict[str, Any] = {"layout": key}
            if number < len(parked) and isinstance(parked[number], bool):
                asked["settings_parked"] = parked[number]
            if key != "classic" and isinstance(places.get(key), dict):
                folders: dict[str, dict] = {}
                for source, view, target, slot in self._slots:
                    place = places[key].get(str(source), {}).get(str(view))
                    tile = tiles_now[target][slot]
                    # The Back tile is not shown below a head bar, a page's tile not on Home.
                    if (place and tile.get("view_id") and tile.get("type") != BACK
                            and not (target == 0 and tile.get("navigate_target") in pages and tile.get("type") == FOLDER)):
                        folders.setdefault(str(target), {})[str(tile["view_id"])] = place
                if saver := places[key].get(str(SCREENSAVER)):
                    folders[str(SCREENSAVER)] = saver
                if folders:
                    asked["folders"] = folders
                if key == "bar" and places.get("pages") is not None:
                    asked |= {"pages": pages, "unlock": True}
            clock = (layouts.get("clock") or {}).get(key)
            if isinstance(clock, list) and len(clock) == 4:
                asked["clock"] = clock
            if len(asked) > 1:
                try:
                    await self._post("/api/layouts", {"plain": json.dumps(asked)})
                except TileError as error:
                    # A square panel has no upright layout; the tiles are there.
                    if key != "portrait":
                        raise error
