"""HomeTiles as a set of tools for an assistant (Claude, ChatGPT, Home
Assistant's own): it reads and changes the panels' pages.

Home Assistant offers every registered set over its Model Context Protocol
integration (at /api/mcp/hometiles, and in the main URL), to administrators.
What the tools do is in dashboard.py; their words are in dashboard_guide.py.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, llm, selector

from . import dashboard_guide as guide
from . import dashboard_tiles as tiles
from .const import DOMAIN
from .dashboard_panel import (
    SCREENSHOT_UNIQUE_ID_SUFFIX,
    PanelRemote,
    as_home_assistant_error,
    async_require_admin,
    find_panel,
    panel_remotes,
)

_LOGGER = logging.getLogger(__name__)

API_ID = "hometiles"
API_NAME = "HomeTiles"
SCREENSHOT_VALID = timedelta(minutes=10)

# Home Assistant 2026 describes tools with probatio, earlier versions with
# voluptuous: whichever its own helper uses.
vol = getattr(llm, "probatio", None) or llm.vol


def _parameters(names: dict[str, str], required: tuple[str, ...] = ()) -> Any:
    kinds = {"tile": vol.Coerce(int), "position": [vol.Coerce(float)], "size": [vol.Coerce(float)],
             "options": selector.ObjectSelector(), "colors": selector.ObjectSelector(), "places": selector.ObjectSelector(),
             "tiles": [selector.ObjectSelector()], "replace": bool}
    return vol.Schema({(vol.Required if name in required else vol.Optional)(name, description=about): kinds.get(name, str)
                       for name, about in names.items()})


async def _list_panels(hass: HomeAssistant, _args: dict) -> dict:
    said = []
    for remote in panel_remotes(hass).values():
        try:
            said.append({"panel": remote.name, **await remote.dashboard.overview()})
        except tiles.TileError as error:
            said.append({"panel": remote.name, "problem": str(error)})
    if not said:
        find_panel(hass)  # Says what a panel needs.
    return {"panels": said}


async def _read_page(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.read_page(args.get("page"))


async def _tile_types(_hass: HomeAssistant, args: dict) -> dict:
    said = tiles.catalogue(args.get("type") or None)
    return said if args.get("type") else {"types": said}


async def _set_tile(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.set_tile(
        tile=args.get("tile"), page=args.get("page"), type=args.get("type") or None,
        entity_id=args.get("entity"), **{key: args.get(key) for key in (
            "title", "icon", "position", "size", "options", "colors")})


async def _move_tile(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.move_tile(
        args["tile"], to_page=args.get("to_page"), position=args.get("position"))


async def _delete_tile(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.delete_tile(args["tile"])


async def _undo(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.undo()


async def _arrange_page(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.arrange_page(args["places"], page=args.get("page"))


async def _fill_page(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).dashboard.fill_page(
        args["tiles"], page=args.get("page"), replace=args.get("replace", False))


async def _find_entities(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).async_find_entities(args.get("query") or "", args.get("type") or None)


async def _panel_settings(hass: HomeAssistant, args: dict) -> dict:
    return find_panel(hass, args.get("panel")).settings()


async def _change_setting(hass: HomeAssistant, args: dict) -> dict:
    return await find_panel(hass, args.get("panel")).async_change_setting(args["setting"], args["value"])


async def _screenshot(hass: HomeAssistant, args: dict) -> dict:
    remote = find_panel(hass, args.get("panel"))
    shown = await remote.dashboard.show_page(args["page"]) if args.get("page") else {}
    picture = await remote.async_take_screenshot()
    address = screenshot_address(hass, remote)
    return {**shown, "bytes": len(picture), **({"address": address, "valid_minutes": int(SCREENSHOT_VALID.total_seconds() // 60)}
                                      if address else {"problem": "the screenshot entity is switched off in Home Assistant"})}


def screenshot_address(hass: HomeAssistant, remote: PanelRemote) -> str | None:
    """The image entity's address, signed so that it opens without a login: at
    the address the assistant uses for Home Assistant itself. The one Home
    Assistant names can be the one from outside, where a guard before it
    refused the picture (user 2026-12-27)."""
    from homeassistant.components.http.auth import async_sign_path
    from homeassistant.helpers.http import current_request
    from homeassistant.helpers.network import NoURLAvailableError, get_url

    registry = er.async_get(hass)
    entity = next((item.entity_id for item in er.async_entries_for_config_entry(registry, remote.entry.entry_id)
                   if item.domain == "image" and item.unique_id.endswith(SCREENSHOT_UNIQUE_ID_SUFFIX)
                   and not item.disabled), None)
    if entity is None:
        return None
    path = async_sign_path(hass, f"/api/image_proxy/{entity}", SCREENSHOT_VALID)
    if (request := current_request.get()) is not None:
        return f"{request.url.origin()}{path}"
    try:
        return get_url(hass, prefer_external=False) + path
    except NoURLAvailableError:
        return path


_CALLS: dict[str, tuple[Callable, tuple[str, ...]]] = {
    "hometiles__list_panels": (_list_panels, ()),
    "hometiles__read_page": (_read_page, ()),
    "hometiles__tile_types": (_tile_types, ()),
    "hometiles__set_tile": (_set_tile, ()),
    "hometiles__fill_page": (_fill_page, ("tiles",)),
    "hometiles__move_tile": (_move_tile, ("tile",)),
    "hometiles__arrange_page": (_arrange_page, ("places",)),
    "hometiles__delete_tile": (_delete_tile, ("tile",)),
    "hometiles__undo": (_undo, ()),
    "hometiles__find_entities": (_find_entities, ()),
    "hometiles__panel_settings": (_panel_settings, ()),
    "hometiles__change_setting": (_change_setting, ("setting", "value")),
    "hometiles__screenshot": (_screenshot, ()),
}


def _opened(args: dict[str, Any]) -> dict[str, Any]:
    """The arguments as a model may send them: Home Assistant hands them on
    unchecked, and some write a list or an object as text, or a null for what
    they leave out."""
    said = {}
    for name, value in args.items():
        if value is None:
            continue
        if name in ("position", "size", "options", "colors", "places", "tiles", "replace") and isinstance(value, str):
            try:
                value = json.loads(value.lower() if name == "replace" else value)
            except ValueError:
                raise tiles.TileError(f"{name}: {value!r} is no JSON") from None
        elif name in ("page", "to_page", "panel", "value") and not isinstance(value, str):
            value = str(value)
        said[name] = value
    return said


class DashboardTool(llm.Tool):
    """One tool: dashboard_guide.py says what it is, _CALLS what it does."""

    integration = DOMAIN

    def __init__(self, name: str) -> None:
        self.title, self.description, names, changes = guide.TOOLS[name]
        self.name = name
        self._call, required = _CALLS[name]
        self.parameters = _parameters(names, required)
        annotations = getattr(llm, "ToolAnnotations", None)
        if annotations is not None:
            self.annotations = annotations(read_only=not changes, destructive=changes, idempotent=not changes,
                                           open_world=False)
        self._changes = changes

    def _changing(self, args: dict[str, Any]) -> bool:
        """A screenshot of a page that is not shown turns the panel to it."""
        return self._changes or (self.name == "hometiles__screenshot" and bool(args.get("page")))

    async def async_call(self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext) -> Any:
        if self._changing(tool_input.tool_args):
            await async_require_admin(hass, llm_context.context)
        try:
            said = await self._call(hass, self.parameters(_opened(tool_input.tool_args)))
        except vol.Invalid as error:
            raise HomeAssistantError(f"{self.name}: {error}") from None
        except tiles.TileError as error:
            # Home Assistant tells the model; the text says what is allowed.
            raise as_home_assistant_error(error) from None
        result = getattr(llm, "ToolResult", None)
        return result(data=said) if result is not None else said


class HomeTilesAPI(llm.API):
    """The set of tools."""

    async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
        return llm.APIInstance(
            api=self, api_prompt=guide.PROMPT, llm_context=llm_context, tools=[DashboardTool(name) for name in _CALLS],
            custom_serializer=getattr(llm, "selector_serializer", None) or getattr(llm, "_selector_serializer", None),
        )


def async_register_dashboard_api(hass: HomeAssistant) -> None:
    """Once per Home Assistant. Administrators only, where it can be asked for."""
    if any(api.id == API_ID for api in llm.async_get_apis(hass)):
        return
    try:
        api = HomeTilesAPI(hass=hass, id=API_ID, name=API_NAME, requires_admin=True)
    except TypeError:  # Home Assistant before 2026: its MCP server asks itself.
        api = HomeTilesAPI(hass=hass, id=API_ID, name=API_NAME)
    llm.async_register_api(hass, api)
