"""A panel's dashboard, read and changed from Home Assistant.

The panel answers the same requests its own Web Admin makes (dashboard_link.py),
so every rule about sizes, places and types is the panel's; here they get
names (dashboard_tiles.py), a free place where none was given, and a way back:
before each change the tiles it touches are kept, and ``undo`` puts them back.

No Home Assistant import, so everything here is unit tested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import json
from typing import Any

from . import dashboard_backup as backups
from . import dashboard_tiles as tiles
from .dashboard_tiles import TileError

Form = dict[str, str]
# method, path, form -> the panel's JSON
Request = Callable[[str, str, Mapping[str, Any] | None], Awaitable[Any]]
# The entity and the tile's type -> why it cannot be used, or None.
EntityCheck = Callable[[str, str], Awaitable[str | None]]

HOME = 0
MOST_UNDO = 20
# The panel's own words for what went wrong, with what helps.
_REASONS = {
    "Tile overlaps": "another tile is in the way",
    "Unsupported tile size": "it does not fit the page there",
    "Folder not empty": "the page still has tiles; delete or move them first",
    "Settings tile only allowed in Home": "the settings tile stays on Home",
    "Back tile only allowed in folders": "a back tile belongs on a page, not on Home",
    "Back tile stays on its page": "a back tile stays on its page",
    "A page of the head bar has no tile": "this page is one of the head bar's dots; take it out of them in the Web Admin first",
    "A page cannot go into itself": "a page cannot go into itself",
    "Changes from Home Assistant are switched off": "the panel does not take changes from Home Assistant; the switch is in "
                                                    "its Web Admin under Settings > System > Security",
}


class DashboardError(TileError):
    """The panel refused, or something named does not exist."""

    # Another place or size would do: the answer then names the free ones.
    about_room = False


# --- Places ----------------------------------------------------------------------


def _halves(tile: Mapping[str, Any]) -> tuple[int, int, int, int]:
    return tuple(round(float(tile.get(key) or 0) * 2) for key in ("col", "row", "span_w", "span_h"))


def _taken(page: list[dict], columns: float, rows: float, leave_out: Any = None) -> list[list[bool]]:
    """Which half cells of the page have a tile."""
    field = [[False] * round(columns * 2) for _ in range(round(rows * 2))]
    for tile in page:
        if tile.get("layout_hidden") or (leave_out is not None and tile.get("view_id") == leave_out):
            continue
        col, row, width, height = _halves(tile)
        for y in range(row, min(row + height, len(field))):
            for x in range(col, min(col + width, len(field[0]))):
                field[y][x] = True
    return field


def free_place(page: list[dict], columns: float, rows: float, size: tuple[float, float],
               leave_out: Any = None) -> tuple[float, float] | None:
    """The first place for this size: from the top left, whole cells first."""
    field = _taken(page, columns, rows, leave_out)
    width, height = round(size[0] * 2), round(size[1] * 2)
    for step in (2, 1):
        for row in range(0, len(field) - height + 1, 1 if height % 2 else step):
            for col in range(0, len(field[0]) - width + 1, step):
                if not any(field[y][x] for y in range(row, row + height) for x in range(col, col + width)):
                    return col / 2, row / 2
    return None


def free_areas(page: list[dict], columns: float, rows: float, most: int = 6) -> list[list[float]]:
    """The largest free areas as [column, row, width, height]."""
    field = _taken(page, columns, rows)
    found = set()
    for top in range(len(field)):
        for left in range(len(field[0])):
            if field[top][left]:
                continue
            width = len(field[0])
            for bottom in range(top, len(field)):
                run = 0
                while left + run < width and not field[bottom][left + run]:
                    run += 1
                width = left + run
                if run < 2:
                    break
                found.add((left, top, run, bottom - top + 1))
    areas = sorted(found, key=lambda a: (-a[2] * a[3], a[1], a[0]))
    kept: list[tuple[int, int, int, int]] = []
    for a in areas:
        if not any(b[0] <= a[0] and b[1] <= a[1] and a[0] + a[2] <= b[0] + b[2] and a[1] + a[3] <= b[1] + b[3] for b in kept):
            kept.append(a)
    return [[_plain(part / 2) for part in area] for area in kept[:most]]


def _plain(value: float) -> float:
    return int(value) if value == int(value) else value


# --- The dashboard ---------------------------------------------------------------


class PanelDashboard:
    """One panel. Its methods wait for each other, so changes keep their order."""

    def __init__(self, request: Request, *, check_entity: EntityCheck | None = None,
                 undo: list[dict] | None = None, changed: Callable[[list[dict]], None] | None = None) -> None:
        self._request = request
        self._check_entity = check_entity
        # What takes the last changes back, the newest last; JSON, so it can be kept.
        self.undo_steps: list[dict] = list(undo or [])[-MOST_UNDO:]
        self._changed = changed
        self._lock = asyncio.Lock()

    # Reading -----------------------------------------------------------------

    async def info(self) -> dict[str, Any]:
        return await self._request("GET", "/api/dashboard", None)

    async def _folders(self) -> list[dict]:
        return await self._request("GET", "/api/folders", None)

    async def _tiles(self, folder: int) -> list[dict]:
        """The page's tiles, each with its slot ("index")."""
        return [tile for tile in await self._request("GET", "/api/tiles", {"folder": folder, "filled": 1}) if tile.get("type")]

    async def overview(self) -> dict[str, Any]:
        """The panel and its pages."""
        info, folders = await self.info(), await self._folders()
        return {"model": info.get("model"), "firmware": info.get("firmware"),
                "grid": {"columns": info["cols"], "rows": info["rows"]},
                "layout": {"bar": "landscape with a head bar", "portrait": "upright with a head bar"}.get(
                    info.get("layout"), "landscape without a head bar"),
                "changes_allowed": info.get("changes") is True,
                "pages": [{"page": folder["id"], "name": folder["name"],
                           **({} if folder["id"] == HOME else {"inside": folder["parent_id"]})} for folder in folders]}

    async def _page(self, page: Any, folders: list[dict] | None = None) -> dict:
        """A page by its number or its name."""
        folders = folders or await self._folders()
        said = str(HOME if page is None else page).strip()
        for folder in folders:
            if said.isdigit() and folder["id"] == int(said):
                return folder
        named = [folder for folder in folders if str(folder["name"]).strip().casefold() == said.casefold()]
        if len(named) == 1:
            return named[0]
        if named:
            raise DashboardError(f"there are several pages named {said!r}, name one by its number: "
                                 + ", ".join(str(folder["id"]) for folder in named))
        raise DashboardError(f"there is no page {said!r}; there are: "
                             + ", ".join(f"{folder['name']} ({folder['id']})" for folder in folders))

    async def read_page(self, page: Any = None) -> dict[str, Any]:
        """A page's tiles in words, and where there is room.

        ``free`` lists the largest free areas as [column, row, width, height];
        they overlap each other.
        """
        info, folder = await self.info(), await self._page(page)
        found = await self._tiles(folder["id"])
        return {"page": folder["id"], "name": folder["name"], "grid": {"columns": info["cols"], "rows": info["rows"]},
                # Below a head bar the page's Back tile is its X, not a tile.
                "tiles": [tiles.describe(tile) for tile in sorted(found, key=lambda t: (t.get("row", 0), t.get("col", 0)))
                          if not (tile.get("layout_hidden") and tiles.NAMES.get(tile["type"]) == "back")],
                "free": free_areas(found, info["cols"], info["rows"])}

    async def _find(self, tile_id: Any, page: Any = None) -> tuple[int, dict, list[dict]]:
        """A tile by its number: its page's number, the tile and that page's tiles."""
        try:
            wanted = int(tile_id)
        except (TypeError, ValueError):
            raise DashboardError(f"a tile is named by its number, not {tile_id!r}") from None
        folders = await self._folders()
        if page is not None:
            folders = [await self._page(page, folders)]
        for folder in folders:
            found = await self._tiles(folder["id"])
            for tile in found:
                if tile.get("view_id") == wanted:
                    return folder["id"], tile, found
        raise DashboardError(f"there is no tile {wanted}" + (" on that page" if page is not None else ""))

    # Changing ----------------------------------------------------------------

    async def _allowed(self) -> dict:
        info = await self.info()
        if info.get("changes") is not True:
            raise DashboardError(_REASONS["Changes from Home Assistant are switched off"])
        return info

    async def _post(self, path: str, form: Mapping[str, Any]) -> dict:
        answer = await self._request("POST", path, form)
        if not isinstance(answer, dict) or not answer.get("success"):
            reason = str(answer.get("error") if isinstance(answer, dict) else answer)
            error = DashboardError(_REASONS.get(reason, reason))
            error.about_room = reason in ("Tile overlaps", "Unsupported tile size")
            raise error
        return answer

    def _keep(self, steps: list[dict]) -> None:
        self.undo_steps = (self.undo_steps + steps)[-MOST_UNDO:]
        if self._changed:
            self._changed(self.undo_steps)

    async def _check(self, form: Form, name: str) -> None:
        if tiles.missing_entity(form, name):
            raise TileError(f"a {name} tile needs an entity: one of " + ", ".join(tiles.KINDS[name].takes or ("sensor",)))
        for entity_id in tiles.entities_of(form, name) if self._check_entity else ():
            if refused := await self._check_entity(entity_id, name):
                raise TileError(refused)

    async def set_tile(self, *, tile: Any = None, page: Any = None, type: str | None = None, **changes: Any) -> dict[str, Any]:
        """Change a tile, or make one when none is named."""
        async with self._lock:
            info = await self._allowed()
            columns, rows = info["cols"], info["rows"]
            if type is not None and (type not in tiles.KINDS or tiles.KINDS[type].built_in):
                raise TileError(f"no tile type {type!r}; there are: " + ", ".join(tiles.catalogue()))
            if tile is None:
                if type is None:
                    raise TileError("a new tile needs a type: " + ", ".join(tiles.catalogue()))
                return await self._add(await self._page(page), type, columns, rows, changes)
            folder, before, found = await self._find(tile, page)
            old_name = tiles.NAMES.get(before["type"], "")
            old_form, name = tiles.form_of(before), type or old_name
            form = old_form
            if name != old_name:
                # Another type starts anew, in the same place with the same name.
                form = {**tiles.new_form(name), **{key: old_form[key] for key in (
                    "title", "icon_name", "col", "row", "span_w", "span_h")}}
                changes.setdefault("size", [max(float(form["span_w"]), tiles.KINDS[name].least[0]),
                                            max(float(form["span_h"]), tiles.KINDS[name].least[1])])
            form = tiles.apply(form, name, **changes)
            await self._check(form, name)
            try:
                await self._post("/api/tiles", {**form, "folder": folder, "index": before["index"]})
            except DashboardError as error:
                raise self._with_room(error, found, columns, rows, before["view_id"]) from None
            self._keep([{"do": "put", "page": folder, "index": before["index"], "form": old_form, "tile": before["view_id"]}])
            return {"done": "changed", "page": folder, "tile": await self._one(folder, before["index"])}

    async def _add(self, page: dict, name: str, columns: float, rows: float, changes: dict[str, Any]) -> dict[str, Any]:
        found = await self._tiles(page["id"])
        size = tiles.checked_size(name, changes.get("size") or tiles.KINDS[name].size)
        changes["size"] = size
        if changes.get("position") is None:
            changes["position"] = free_place(found, columns, rows, size)
            if changes["position"] is None:
                raise self._with_room(self._no_place(size, page["name"]), found, columns, rows)
        form = tiles.apply(tiles.new_form(name), name, **changes)
        await self._check(form, name)
        used = {tile["index"] for tile in found}
        index = next((slot for slot in range((await self.info()).get("slots", 64)) if slot not in used), None)
        if index is None:
            raise DashboardError(f"{page['name']} has no room for more tiles")
        try:
            answer = await self._post("/api/tiles", {**form, "folder": page["id"], "index": index})
        except DashboardError as error:
            raise self._with_room(error, found, columns, rows) from None
        self._keep([{"do": "clear", "page": page["id"], "index": index, "tile": answer.get("view_id")}])
        return {"done": "added", "page": page["id"], "tile": await self._one(page["id"], index)}

    @staticmethod
    def _no_place(size: tuple[float, float], page: str) -> DashboardError:
        error = DashboardError(f"there is no free place of {size[0]:g}x{size[1]:g} on {page}")
        error.about_room = True
        return error

    @staticmethod
    def _with_room(error: DashboardError, found: list[dict], columns: float, rows: float, leave_out: Any = None) -> DashboardError:
        if not error.about_room:
            return error
        others = [tile for tile in found if tile.get("view_id") != leave_out]
        areas = free_areas(others, columns, rows)
        return DashboardError(f"{error}. The page is {columns} wide and {rows} high; free [column, row, width, height]: "
                              + (json.dumps(areas) if areas else "nothing"))

    async def _one(self, folder: int, index: int) -> dict[str, Any]:
        return tiles.describe(await self._request("GET", "/api/tiles", {"folder": folder, "index": index}))

    async def move_tile(self, tile: Any, *, to_page: Any = None, position: Any = None, page: Any = None) -> dict[str, Any]:
        """Move a tile on its page or to another one; it stays the same tile."""
        async with self._lock:
            info = await self._allowed()
            columns, rows = info["cols"], info["rows"]
            folder, before, found = await self._find(tile, page)
            target = folder if to_page is None else (await self._page(to_page))["id"]
            if target == folder and position is None:
                raise TileError("say where to: another page, a position, or both")
            others = found if target == folder else await self._tiles(target)
            if position is None:
                position = free_place(others, columns, rows, (before["span_w"], before["span_h"]))
                if position is None:
                    raise self._with_room(self._no_place((before["span_w"], before["span_h"]), "that page"),
                                          others, columns, rows)
            col, row = tiles._pair("position", position)
            answer = await self._move(folder, before["index"], target, col, row, others, columns, rows, before["view_id"])
            self._keep([{"do": "move", "page": target, "index": answer["index"], "to": folder,
                         "col": before["col"], "row": before["row"], "tile": before["view_id"]}])
            return {"done": "moved", "page": target, "tile": await self._one(target, answer["index"])}

    async def _move(self, folder: int, index: int, target: int, col: float, row: float, others: list[dict],
                    columns: float, rows: float, tile_id: Any) -> dict:
        try:
            return await self._post("/api/tiles/move", {"folder": folder, "index": index, "to": target,
                                                        "col": f"{col:g}", "row": f"{row:g}"})
        except DashboardError as error:
            raise self._with_room(error, others, columns, rows, tile_id) from None

    async def delete_tile(self, tile: Any, *, page: Any = None) -> dict[str, Any]:
        async with self._lock:
            await self._allowed()
            folder, before, _ = await self._find(tile, page)
            name = tiles.NAMES.get(before["type"], "")
            if tiles.KINDS.get(name) and tiles.KINDS[name].built_in:
                raise DashboardError(f"the {name} tile stays")
            # A page with tiles is refused by the panel: it is never deleted by the way.
            await self._post("/api/tiles", {"folder": folder, "index": before["index"], "type": 0})
            self._keep([{"do": "put", "page": folder, "index": before["index"], "form": tiles.form_of(before), "tile": None}])
            return {"done": "deleted", "page": folder, "tile": tiles.describe(before)}

    async def undo(self) -> dict[str, Any]:
        """Take the last change back, unless someone changed that tile since."""
        async with self._lock:
            await self._allowed()
            if not self.undo_steps:
                raise DashboardError("there is nothing to undo")
            step = self.undo_steps[-1]
            if step["do"] == "import":
                said = await backups.Import(self._request, self._post, step["backup"]).run()
                self._drop()
                return {**said, "done": "the dashboard before the import is back", "more_to_undo": 0}
            now = await self._request("GET", "/api/tiles", {"folder": step["page"], "index": step["index"]})
            here = now.get("view_id") if now.get("type") else None
            if here != step["tile"]:
                self._drop()
                raise DashboardError("that tile was changed on the panel since; it stays as it is")
            if step["do"] == "clear":
                await self._post("/api/tiles", {"folder": step["page"], "index": step["index"], "type": 0})
                said = {"done": "removed again", "page": step["page"], "tile": tiles.describe(now)}
            elif step["do"] == "move":
                answer = await self._post("/api/tiles/move", {"folder": step["page"], "index": step["index"], "to": step["to"],
                                                              "col": f"{step['col']:g}", "row": f"{step['row']:g}"})
                said = {"done": "moved back", "page": step["to"], "tile": await self._one(step["to"], answer["index"])}
            else:
                form = dict(step["form"])
                if form.get("type") == "4" and step["tile"] is None:
                    form.pop("navigate_target", None)  # Its page went with it; it gets a new one.
                await self._post("/api/tiles", {**form, "folder": step["page"], "index": step["index"]})
                said = {"done": "as before", "page": step["page"], "tile": await self._one(step["page"], step["index"])}
            self._drop()
            return {**said, "more_to_undo": len(self.undo_steps)}

    # The whole dashboard -------------------------------------------------------

    async def export(self, exported_at: str = "") -> dict[str, Any]:
        """The file the panel's Web Admin exports (dashboard_backup.py)."""
        async with self._lock:
            return await backups.export(self._request, exported_at)

    async def import_backup(self, backup: Any) -> dict[str, Any]:
        """Replaces every page. The dashboard before it is kept for undo."""
        async with self._lock:
            backups.check(backup, await self._allowed())
            before = await backups.export(self._request, "")
            # The older steps name tiles that are gone after this.
            self.undo_steps = []
            self._keep([{"do": "import", "backup": before}])
            return await backups.Import(self._request, self._post, backup).run()

    def _drop(self) -> None:
        self.undo_steps = self.undo_steps[:-1]
        if self._changed:
            self._changed(self.undo_steps)
