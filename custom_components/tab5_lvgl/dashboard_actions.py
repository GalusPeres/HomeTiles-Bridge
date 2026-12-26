"""Home Assistant's actions for a panel's dashboard, for automations, scripts
and the developer tools. They do what the assistant's tools do (dashboard_llm.py).
"""

from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from . import dashboard_tiles as tiles
from .const import DOMAIN
from .dashboard_panel import as_home_assistant_error, async_require_admin, find_panel

_PANEL = {vol.Optional("panel"): cv.string}
_PAIR = vol.All(cv.ensure_list, [vol.Coerce(float)], vol.Length(min=2, max=2))
_PAGE = vol.Any(cv.positive_int, cv.string)


async def _get(remote: Any, data: dict) -> dict:
    return await (remote.dashboard.read_page(data["page"]) if "page" in data else remote.dashboard.overview())


async def _set(remote: Any, data: dict) -> dict:
    return await remote.dashboard.set_tile(
        tile=data.get("tile"), page=data.get("page"), type=data.get("type"), entity_id=data.get("entity"),
        **{key: data.get(key) for key in ("title", "icon", "position", "size", "options", "colors")})


async def _move(remote: Any, data: dict) -> dict:
    return await remote.dashboard.move_tile(data["tile"], to_page=data.get("to_page"), position=data.get("position"))


async def _delete(remote: Any, data: dict) -> dict:
    return await remote.dashboard.delete_tile(data["tile"])


async def _undo(remote: Any, _data: dict) -> dict:
    return await remote.dashboard.undo()


async def _export(remote: Any, _data: dict) -> dict:
    return await remote.dashboard.export(dt_util.utcnow().isoformat())


async def _import(remote: Any, data: dict) -> dict:
    backup = data["dashboard"]
    if isinstance(backup, str):
        try:
            backup = json.loads(backup)
        except ValueError:
            raise tiles.TileError("dashboard: this is no JSON") from None
    return await remote.dashboard.import_backup(backup)


# name -> (what it does, its fields, whether it changes the panel)
ACTIONS: dict[str, tuple[Callable, dict, bool]] = {
    "get_dashboard": (_get, {vol.Optional("page"): _PAGE}, False),
    "set_tile": (_set, {
        vol.Optional("tile"): cv.positive_int, vol.Optional("page"): _PAGE, vol.Optional("type"): cv.string,
        vol.Optional("entity"): cv.string, vol.Optional("title"): cv.string, vol.Optional("icon"): cv.string,
        vol.Optional("position"): _PAIR, vol.Optional("size"): _PAIR, vol.Optional("options"): dict,
        vol.Optional("colors"): dict}, True),
    "move_tile": (_move, {vol.Required("tile"): cv.positive_int, vol.Optional("to_page"): _PAGE,
                          vol.Optional("position"): _PAIR}, True),
    "delete_tile": (_delete, {vol.Required("tile"): cv.positive_int}, True),
    "undo_dashboard_change": (_undo, {}, True),
    "export_dashboard": (_export, {}, False),
    "import_dashboard": (_import, {vol.Required("dashboard"): vol.Any(dict, cv.string)}, True),
}


def async_register_dashboard_actions(hass: HomeAssistant) -> None:
    for name, (run, fields, changes) in ACTIONS.items():
        if hass.services.has_service(DOMAIN, name):
            continue

        async def handle(call: ServiceCall, run: Callable = run, changes: bool = changes) -> dict | None:
            if changes:
                await async_require_admin(hass, call.context)
            try:
                said = await run(find_panel(hass, call.data.get("panel")), dict(call.data))
            except tiles.TileError as error:
                raise as_home_assistant_error(error) from None
            return said if call.return_response else None

        hass.services.async_register(DOMAIN, name, handle, schema=vol.Schema({**_PANEL, **fields}),
                                     supports_response=SupportsResponse.OPTIONAL if changes else SupportsResponse.ONLY)
