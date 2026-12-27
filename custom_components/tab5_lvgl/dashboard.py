"""A panel's dashboard, read and changed from Home Assistant.

The panel answers the same requests its own Web Admin makes (dashboard_link.py),
so every rule about sizes, places and types is the panel's; here they get
names (dashboard_tiles.py), a free place where none was given, room where others
are in the way (dashboard_room.py), and a way back: before each change the tiles
it touches are kept, and ``undo`` puts them back.

No Home Assistant import, so everything here is unit tested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import json
from typing import Any

from . import dashboard_backup as backups
from . import dashboard_fill as filling
from . import dashboard_room as room
from . import dashboard_tiles as tiles
from .dashboard_tiles import TileError

Form = dict[str, str]
# method, path, form and, for several tiles at once, their forms -> the panel's JSON
Request = Callable[..., Awaitable[Any]]
# The entity and the tile's type -> why it cannot be used, or None.
EntityCheck = Callable[[str, str], Awaitable[str | None]]

HOME = 0
MOST_UNDO = 20
# The panel's own words for what went wrong, with what helps.
_REASONS = {
    "Tile overlaps": "another tile is in the way",
    "Unsupported tile size": "it does not fit the page there",
    "Folder without place": "a page's tile has to stay on the page, or nobody finds it",
    "Folder not empty": "the page still has tiles; delete or move them first",
    "Settings tile only allowed in Home": "the settings tile stays on Home",
    "Back tile only allowed in folders": "a back tile belongs on a page, not on Home",
    "Back tile stays on its page": "a back tile stays on its page",
    "A page of the head bar has no tile": "this page is one of the head bar's dots; take it out of them in the Web Admin first",
    "A page cannot go into itself": "a page cannot go into itself",
    "A PIN keeps this page": "a PIN protects this page, or one on the way to it; it has to be opened on the panel",
    "The page did not come up": "the page did not come up on the panel; someone may be using it",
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


def _rects(page: list[dict]) -> dict[int, room.Rect]:
    """The tiles that take room, by their number, in the order of their slots."""
    return {tile["view_id"]: _halves(tile) for tile in sorted(page, key=lambda tile: tile.get("index", 0))
            if tile.get("view_id") and not tile.get("layout_hidden")}


# --- The way back ----------------------------------------------------------------


def _with_new_ids(step: dict, ids: Mapping[int, int], pages: Mapping[int, int]) -> dict:
    """A step back after tiles or pages came back under another number."""
    if not ids and not pages:
        return step
    said = dict(step)
    for key in ("tile", "was"):
        if said.get(key) in ids:
            said[key] = ids[said[key]]
    for key in ("page", "to"):
        if said.get(key) in pages:
            said[key] = pages[said[key]]
    if step["do"] == "group":
        said["steps"] = [_with_new_ids(one, ids, pages) for one in step["steps"]]
    elif step["do"] == "places":
        for key in ("before", "after"):
            said[key] = {str(ids.get(int(name), int(name))): place for name, place in step[key].items()}
    elif step["do"] == "together":
        said["before"] = [[index, form, ids.get(tile, tile)] for index, form, tile in step["before"]]
        said["after"] = [[index, ids.get(tile, tile)] for index, tile in step["after"]]
    return said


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
        self._slots = 64
        # Tile -> the page it was on when last looked at.
        self._last_seen: dict[int, int] = {}

    # Reading -----------------------------------------------------------------

    async def info(self) -> dict[str, Any]:
        said = await self._request("GET", "/api/dashboard", None)
        self._slots = said.get("slots", 64)
        return said

    async def _folders(self) -> list[dict]:
        return await self._request("GET", "/api/folders", None)

    async def _tiles(self, folder: int) -> list[dict]:
        """The page's tiles, each with its slot ("index")."""
        return self._noted(folder, await self._request("GET", "/api/tiles", {"folder": folder, "filled": 1}))

    def _noted(self, folder: int, found: list[dict]) -> list[dict]:
        found = [tile for tile in found if tile.get("type")]
        self._last_seen.update({tile["view_id"]: folder for tile in found if tile.get("view_id")})
        return found

    async def overview(self) -> dict[str, Any]:
        """The panel and its pages."""
        info, folders = await self.info(), await self._folders()
        return {"model": info.get("model"), "firmware": info.get("firmware"),
                "grid": {"columns": info["cols"], "rows": info["rows"]},
                "layout": {"bar": "landscape with a head bar", "portrait": "upright with a head bar"}.get(
                    info.get("layout"), "landscape without a head bar"),
                "changes_allowed": info.get("changes") is True,
                # Test builds: what the last change of a page took on the panel.
                **({"last_change": info["last"]} if info.get("last") else {}),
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
        # The page it was on last, then the others: a question per page.
        for folder in sorted(folders, key=lambda folder: folder["id"] != self._last_seen.get(wanted)):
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

    async def show_page(self, page: Any) -> dict[str, Any]:
        """Brings a page up on the panel; answered once it shows."""
        async with self._lock:
            if not (await self._allowed()).get("together"):
                raise DashboardError("this panel's firmware does not open a page for this yet; it needs v0.9.14")
            here = await self._page(page)
            await self._post("/api/dashboard/show", {"folder": here["id"]})
            return {"page": here["id"], "name": here["name"]}

    async def changes_allowed(self) -> None:
        """Refused unless the panel takes changes from Home Assistant."""
        async with self._lock:
            await self._allowed()

    async def _post(self, path: str, form: Mapping[str, Any]) -> dict:
        answer = await self._request("POST", path, form)
        if not isinstance(answer, dict) or not answer.get("success"):
            reason = str(answer.get("error") if isinstance(answer, dict) else answer)
            error = DashboardError(_REASONS.get(reason, reason))
            error.about_room = reason in ("Tile overlaps", "Unsupported tile size")
            raise error
        return answer

    def _keep(self, steps: list[dict]) -> None:
        """What takes one change back, in the order it was made."""
        step = steps[0] if len(steps) == 1 else {"do": "group", "steps": steps}
        self.undo_steps = (self.undo_steps + [step])[-MOST_UNDO:]
        if self._changed:
            self._changed(self.undo_steps)

    # Places of several tiles at once, in the layout the panel shows: one save,
    # one new picture.

    async def _places(self, folder: int, places: Mapping[int, room.Rect]) -> dict:
        """Puts these tiles there; answers with the step back."""
        layouts = await self._request("GET", "/api/layouts", None)
        layout, stored = layouts["active"], layouts.get("places") or {}
        if layout == "classic":
            here = {str(row[1]): row[2:6] for row in (layouts.get("classic") or {}).get(str(folder), [])}
            hidden = {str(tile["view_id"]) for tile in await self._tiles(folder) if tile.get("layout_hidden")}
            here = {**{name: place for name, place in here.items() if name not in hidden},
                    **(stored.get("classic_parked") or {}).get(str(folder), {})}
        else:
            here = dict((stored.get(layout) or {}).get(str(folder), {}))
        before = {name: here[str(name)] for name in places if str(name) in here}
        # A tile that is not named here would leave the layout.
        here.update({str(name): room.cells(rect) for name, rect in places.items()})
        await self._post("/api/layouts", {"plain": json.dumps({"layout": layout, "folders": {str(folder): here}})})
        return {"do": "places", "page": folder, "layout": layout, "before": {str(key): place for key, place in before.items()},
                "after": {str(name): room.cells(rect) for name, rect in places.items()}}

    @staticmethod
    def _inside(rect: room.Rect, columns: float, rows: float) -> bool:
        return rect[0] >= 0 and rect[1] >= 0 and rect[0] + rect[2] <= columns * 2 and rect[1] + rect[3] <= rows * 2

    def _room(self, found: list[dict], fixed: Mapping[Any, room.Rect], columns: float, rows: float) -> dict[int, room.Rect]:
        """Where the tiles in the way go. Refused when they do not all fit."""
        said = room.make_room(_rects(found), fixed, round(columns * 2), round(rows * 2))
        if said is None:
            error = DashboardError("there is no room for the tiles in its way")
            error.about_room = True
            raise self._with_room(error, found, columns, rows, next(iter(fixed)) if len(fixed) == 1 else None)
        return said

    @staticmethod
    def _stepped_aside(found: list[dict], moved: Mapping[int, room.Rect]) -> dict[str, Any]:
        if not moved:
            return {}
        titles = {tile["view_id"]: tile.get("title") or "" for tile in found}
        return {"also_moved": [{"id": name, "title": titles.get(name, ""), "position": room.cells(rect)[:2]}
                               for name, rect in moved.items()]}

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
                return await self._add(await self._page(page), type, columns, rows, changes, info.get("slots", 64))
            folder, before, found = await self._find(tile, page)
            old_form, form, name = tiles.edited(before, type, columns, rows, **changes)
            await self._check(form, name)
            steps, moved = [], {}
            place = room.halves(form[key] for key in tiles.PLACE)
            if place != _halves(before) and not before.get("layout_hidden") and self._inside(place, columns, rows):
                moved = self._room(found, {before["view_id"]: place}, columns, rows)
                if moved:
                    steps.append(await self._places(folder, {before["view_id"]: place, **moved}))
                    old_form = {**old_form, **{key: form[key] for key in tiles.PLACE}}
            if not moved or form != old_form:
                try:
                    answer = await self._post("/api/tiles", {**form, "folder": folder, "index": before["index"]})
                except DashboardError as error:
                    await self._back(steps)
                    raise self._with_room(error, found, columns, rows, before["view_id"]) from None
                # A tile of another type is another tile for the panel.
                steps.append({"do": "put", "page": folder, "index": before["index"], "form": old_form,
                              "tile": answer.get("view_id") or before["view_id"], "was": before["view_id"]})
            self._keep(steps)
            return {"done": "changed", "page": folder, "tile": await self._one(folder, before["index"]),
                    **self._stepped_aside(found, moved)}

    async def _add(self, page: dict, name: str, columns: float, rows: float, changes: dict[str, Any],
                   slots: int) -> dict[str, Any]:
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
        index = next((slot for slot in range(slots) if slot not in used), None)
        if index is None:
            raise DashboardError(f"{page['name']} has no room for more tiles")
        steps, moved = [], {}
        place = room.halves(form[key] for key in tiles.PLACE)
        if self._inside(place, columns, rows):
            moved = self._room(found, {"new": place}, columns, rows)
            if moved:
                steps.append(await self._places(page["id"], moved))
        try:
            answer = await self._post("/api/tiles", {**form, "folder": page["id"], "index": index})
        except DashboardError as error:
            await self._back(steps)
            raise self._with_room(error, found, columns, rows) from None
        self._keep([*steps, {"do": "clear", "page": page["id"], "index": index, "tile": answer.get("view_id")}])
        return {"done": "added", "page": page["id"], "tile": await self._one(page["id"], index),
                **self._stepped_aside(found, moved)}

    # Several tiles at once ------------------------------------------------------

    async def fill_page(self, wanted: Any, *, page: Any = None, replace: bool = False) -> dict[str, Any]:
        """New tiles and changes for several of a page, with one save of the panel.

        wanted: a list; an entry with "tile" changes that one, any other is new.
        replace: the page's other tiles go, except the ones that lead to pages.
        All of it is done or nothing, and one undo takes it back.
        """
        async with self._lock:
            info = await self._allowed()
            if not info.get("together"):
                raise DashboardError("this panel's firmware takes one tile at a time; several at once need v0.9.14")
            here = await self._page(page)
            folder = here["id"]
            found = await self._tiles(folder)
            plan = filling.plan(found, wanted, replace, info["cols"], info["rows"], free_place)
            for one in plan.wanted:
                try:
                    await self._check(one.form, one.name)
                except TileError as error:
                    raise DashboardError(f"{one.label}: {error}") from None
            used = {tile["index"] for tile in found}
            free = [slot for slot in range(info.get("slots", 64)) if slot not in used] + [tile["index"] for tile in plan.gone]
            if sum(1 for one in plan.wanted if one.before is None) > len(free):
                raise DashboardError(f"{here['name']} has no room for so many tiles")
            slots = {id(one): one.before["index"] if one.before else free.pop(0) for one in plan.wanted}
            steps: list[dict] = []
            try:
                now = await self._fill(folder, found, plan, slots, steps)
            except DashboardError:
                await self._back(steps)
                raise
            if steps:
                self._keep(steps)
            named = {one.before["view_id"] for one in plan.wanted if one.before}
            titles = {tile["view_id"]: tile.get("title") or "" for tile in found}
            said = {"done": "filled", "page": folder, "name": here["name"],
                    "tiles": [tiles.describe(tile) for tile in sorted(now, key=lambda t: (t.get("row", 0), t.get("col", 0)))
                              if not (tile.get("layout_hidden") and tiles.NAMES.get(tile["type"]) == "back")],
                    "free": free_areas(now, info["cols"], info["rows"])}
            if plan.gone:
                said["deleted"] = [{"id": tile["view_id"], "title": tile.get("title") or ""} for tile in plan.gone]
            if aside := {name: rect for name, rect in plan.places.items() if name not in named}:
                said["also_moved"] = [{"id": name, "title": titles[name], "position": room.cells(rect)[:2]}
                                      for name, rect in aside.items()]
            return said

    async def _fill(self, folder: int, found: list[dict], plan: filling.Plan, slots: dict[int, int],
                    steps: list[dict]) -> list[dict]:
        """The plan, with as few saves as there can be; the page's tiles after it."""
        by_id = {tile["view_id"]: tile for tile in found}
        pages = [one for one in plan.wanted if filling.FOLDER in (one.name, one.before and tiles.NAMES.get(one.before["type"]))]
        others = [one for one in plan.wanted if one not in pages]
        clear = [("", {"index": tile["index"], "type": 0}) for tile in plan.gone]
        placed: dict[int, room.Rect] = {}
        if any(by_id[name]["type"] == tiles.KINDS[filling.FOLDER].number for name in plan.places):
            # A page's tile goes by itself. Its new place may still be taken by
            # one that moves too: all of them at once, before anything is new.
            if clear:
                found = await self._together(folder, found, clear, steps)
                clear = []
            placed = plan.places
            steps.append(await self._places(folder, placed))
            found = await self._tiles(folder)
        lines = list(clear)
        named = {one.before["view_id"] for one in plan.wanted if one.before}
        for name, rect in plan.places.items():
            if name not in placed and name not in named:
                form = {**tiles.form_of(by_id[name]), **dict(zip(tiles.PLACE, (f"{part:g}" for part in room.cells(rect))))}
                lines.append((by_id[name].get("title") or f"tile {name}", {**form, "index": by_id[name]["index"]}))
        for one in others:
            old_form = one.old_form
            if old_form and one.before["view_id"] in placed:
                old_form = {**old_form, **{key: one.form[key] for key in tiles.PLACE}}
            if one.form != old_form:
                lines.append((one.label, {**one.form, "index": slots[id(one)]}))
        if lines:
            found = await self._together(folder, found, lines, steps)
        for one in pages:
            index = slots[id(one)]
            # It has its place already; the step back leaves it there too.
            old_form = one.before and {**one.old_form, **{key: one.form[key] for key in tiles.PLACE}}
            if one.form == old_form:
                continue
            try:
                answer = await self._post("/api/tiles", {**one.form, "folder": folder, "index": index})
            except DashboardError as error:
                raise DashboardError(f"{one.label}: {error}") from None
            steps.append({"do": "put", "page": folder, "index": index, "form": old_form,
                          "tile": answer.get("view_id") or one.before["view_id"], "was": one.before["view_id"]}
                         if one.before else {"do": "clear", "page": folder, "index": index, "tile": answer.get("view_id")})
        return await self._tiles(folder) if pages else found

    async def _together(self, folder: int, found: list[dict], lines: list[tuple[str, dict]], steps: list[dict]) -> list[dict]:
        """Several tiles with one save. Adds the step back; the page's tiles after it."""
        answer = await self._request("POST", "/api/tiles/together", {"folder": folder},
                                     [{**form, "folder": folder} for _, form in lines])
        if not isinstance(answer, list):
            reason = str(answer.get("error") if isinstance(answer, dict) else answer)
            number = answer.get("tile") if isinstance(answer, dict) else None
            label = lines[number][0] if isinstance(number, int) and 0 <= number < len(lines) else ""
            raise DashboardError((f"{label}: " if label else "") + _REASONS.get(reason, reason))
        now = self._noted(folder, answer)
        before, after = ({tile["index"]: tile for tile in page} for page in (found, now))
        touched = sorted({int(form["index"]) for _, form in lines})
        steps.append({"do": "together", "page": folder,
                      "before": [[index, tiles.form_of(before[index]) if index in before else None,
                                  before[index]["view_id"] if index in before else None] for index in touched],
                      "after": [[index, after[index]["view_id"] if index in after else None] for index in touched]})
        return now

    async def _back(self, steps: list[dict]) -> None:
        """The panel refused the second half of a change: the first goes too."""
        for number in range(len(steps) - 1, -1, -1):
            ids, pages = {}, {}
            await self._take_back(steps[number], ids, pages)
            steps[:number] = [_with_new_ids(step, ids, pages) for step in steps[:number]]
            self.undo_steps = [_with_new_ids(step, ids, pages) for step in self.undo_steps]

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
        return tiles.describe(self._noted(folder, [await self._request("GET", "/api/tiles", {"folder": folder, "index": index})])[0])

    async def move_tile(self, tile: Any, *, to_page: Any = None, position: Any = None, page: Any = None) -> dict[str, Any]:
        """Move a tile on its page or to another one; it stays the same tile.
        The tiles in its way step aside."""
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
            place = room.halves((col, row, before["span_w"], before["span_h"]))
            # On another page it is a new one there, on its own the one that leaves its place.
            itself = before["view_id"]
            moved: dict[int, room.Rect] = {}
            if self._inside(place, columns, rows) and not (target == folder and before.get("layout_hidden")):
                moved = self._room(others, {itself: place}, columns, rows)
            if moved and target == folder:
                self._keep([await self._places(folder, {itself: place, **moved})])
                index = before["index"]
            else:
                steps = [await self._places(target, moved)] if moved else []
                try:
                    index = (await self._move(folder, before["index"], target, col, row, others, columns, rows, itself))["index"]
                except DashboardError:
                    await self._back(steps)
                    raise
                self._keep([*steps, {"do": "move", "page": target, "index": index, "to": folder,
                                     "col": before["col"], "row": before["row"], "tile": itself}])
            return {"done": "moved", "page": target, "tile": await self._one(target, index),
                    **self._stepped_aside(others, moved)}

    async def arrange_page(self, places: Any, *, page: Any = None) -> dict[str, Any]:
        """New places, and sizes, for several tiles of a page at once.

        places: the tile's number -> [column, row] or [column, row, width, height].
        The tiles that are not named stay, or step aside.
        """
        async with self._lock:
            info = await self._allowed()
            columns, rows = info["cols"], info["rows"]
            folder = await self._page(page)
            found = await self._tiles(folder["id"])
            shown = {tile["view_id"]: tile for tile in found if tile.get("view_id") and not tile.get("layout_hidden")}
            if not isinstance(places, Mapping) or not places:
                raise TileError("places: name the tiles with their new places, {\"12\": [0, 0], \"14\": [1, 0, 2, 1]}")
            fixed: dict[int, room.Rect] = {}
            for name, place in places.items():
                tile = shown.get(int(name)) if str(name).isdigit() else None
                if tile is None:
                    raise DashboardError(f"there is no tile {name} on {folder['name']}")
                if not isinstance(place, (list, tuple)) or len(place) not in (2, 4):
                    raise TileError(f"tile {name}: a place is [column, row] or [column, row, width, height]")
                kind = tiles.NAMES.get(tile["type"], "")
                size = tiles.checked_size(kind, place[2:]) if len(place) == 4 else (tile["span_w"], tile["span_h"])
                rect = room.halves((*tiles._pair("position", place[:2]), *size))
                if not self._inside(rect, columns, rows):
                    raise DashboardError(f"tile {name} does not fit there; the page is {columns} wide and {rows} high")
                if other := next((key for key, taken in fixed.items() if room.overlap(rect, taken)), None):
                    raise DashboardError(f"tiles {other} and {name} would lie on each other")
                fixed[int(name)] = rect
            now = _rects(found)
            fixed = {name: rect for name, rect in fixed.items() if rect != now[name]} or fixed
            moved = self._room(found, fixed, columns, rows)
            self._keep([await self._places(folder["id"], {**fixed, **moved})])
        return {"done": "arranged", **await self.read_page(folder["id"])}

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
            self._keep([{"do": "put", "page": folder, "index": before["index"], "form": tiles.form_of(before), "tile": None,
                         "was": before["view_id"]}])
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
            try:
                # A change made of two parts: the later one first.
                parts = list(step["steps"] if step["do"] == "group" else [step])
                while parts:
                    ids, pages = {}, {}
                    said = await self._take_back(parts.pop(), ids, pages)
                    parts = [_with_new_ids(part, ids, pages) for part in parts]
                    # What was undone may stand on tiles that are back under
                    # another number: the earlier steps have to know it.
                    self.undo_steps = [_with_new_ids(one, ids, pages) for one in self.undo_steps]
            finally:
                self._drop()
            return {**said, "more_to_undo": len(self.undo_steps)}

    async def _take_back(self, step: dict, ids: dict[int, int], pages: dict[int, int]) -> dict[str, Any]:
        """Puts one step back. ``ids`` and ``pages`` get the numbers of tiles
        and pages that the panel gave a new one: old -> new."""
        if step["do"] == "places":
            shown = _rects(await self._tiles(step["page"]))
            if any(shown.get(int(name)) != room.halves(place) for name, place in step["after"].items()):
                raise DashboardError("those tiles were moved on the panel since; they stay where they are")
            await self._places(step["page"], {int(name): room.halves(place) for name, place in step["before"].items()})
            return {"done": "moved back", "page": step["page"], "tiles": [int(name) for name in step["before"]]}
        # By its number, wherever it is now: a tile that went to another page and
        # back, or was deleted and put back, can lie in another slot.
        found = await self._tiles(step["page"])
        slot = {tile["view_id"]: tile["index"] for tile in found}
        used = set(slot.values())

        def empty(wish: int) -> int:
            """A slot nobody has; the one from before if it is free."""
            index = wish if wish not in used else next((n for n in range(self._slots) if n not in used), None)
            if index is None:
                raise DashboardError("that page has no room for it any more")
            used.add(index)
            return index

        if step["do"] == "together":
            after = dict(map(tuple, step["after"]))
            if any(tile is not None and tile not in slot for tile in after.values()):
                raise DashboardError("those tiles were changed on the panel since; they stay as they are")
            # What was not there before goes first, or it would pass for what
            # comes back in its slot.
            kept = {was for index, _, was in step["before"] if was is not None and after.get(index) == was}
            lines = []
            for tile in after.values():
                if tile is not None and tile not in kept:
                    lines.append(("", {"index": slot[tile], "type": 0}))
                    used.discard(slot[tile])
            back = {}
            for index, form, was in step["before"]:
                if form is not None:
                    index = slot[was] if was in kept else empty(index)
                    back[was] = index
                    lines.append(("", {**form, "index": index}))
            now = {tile["index"]: tile["view_id"] for tile in await self._together(step["page"], found, lines, [])}
            ids.update({was: now[index] for was, index in back.items() if now.get(index) not in (None, was)})
            return {"done": "as before", "page": step["page"]}
        tile = step["tile"]
        if tile is not None and tile not in slot:
            raise DashboardError("that tile was changed on the panel since; it stays as it is")
        index = slot[tile] if tile is not None else empty(step["index"])
        if step["do"] == "clear":
            await self._post("/api/tiles", {"folder": step["page"], "index": index, "type": 0})
            return {"done": "removed again", "page": step["page"],
                    "tile": tiles.describe(next(one for one in found if one["view_id"] == tile))}
        if step["do"] == "move":
            answer = await self._post("/api/tiles/move", {"folder": step["page"], "index": index, "to": step["to"],
                                                          "col": f"{step['col']:g}", "row": f"{step['row']:g}"})
            return {"done": "moved back", "page": step["to"], "tile": await self._one(step["to"], answer["index"])}
        form = dict(step["form"])
        gone_page = form.pop("navigate_target", None) if form.get("type") == "4" and tile is None else None
        answer = await self._post("/api/tiles", {**form, "folder": step["page"], "index": index})
        if (was := step.get("was")) and answer.get("view_id") not in (None, was):
            ids[was] = answer["view_id"]
        if gone_page and answer.get("navigate_target"):
            pages[int(gone_page)] = answer["navigate_target"]  # Its page went with it; it got a new one.
        return {"done": "as before", "page": step["page"], "tile": await self._one(step["page"], index)}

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
