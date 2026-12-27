"""A panel's dashboard in Home Assistant: the connection, the entities a tile
may use, the last changes kept for undo, and the panel's screenshot.

One per panel on the direct link whose firmware announces ``dashboard``. The
rules are in dashboard.py and dashboard_tiles.py; this is what needs Home
Assistant.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import dashboard_settings as settings
from . import dashboard_tiles as tiles
from .const import DOMAIN
from .dashboard import DashboardError, PanelDashboard
from .dashboard_link import DashboardLink, DashboardLinkError, answer_prefix, command_topic
from .device_helpers import entry_device_id
from .entity_search import LIST_DOMAINS
from .link_mqtt import link_broker

_LOGGER = logging.getLogger(__name__)

_NO_ANSWER = {
    "offline": "the panel is not connected",
    "timeout": "the panel did not answer",
    "too_large": "that is too much for one change",
    "invalid": "the panel's answer could not be read",
}
# The image entity's unique id is the panel's with this.
SCREENSHOT_UNIQUE_ID_SUFFIX = "_screenshot"
# As many entities a search answers with.
MOST_FOUND = 40
# Tiles that act on their own (a lock opens): only behind a Web Admin password.
_NEEDS_PASSWORD = ("lock", "alarm_panel")


def undo_store_key(entry_id: str) -> str:
    """Storage of what takes a panel's last changes back."""
    return f"{DOMAIN}.dashboard_undo.{entry_id}"


class PanelRemote:
    """Reads and changes one panel."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, bridge: Any, base_topic: str) -> None:
        self.hass = hass
        self.entry = entry
        self._bridge = bridge
        self._base = base_topic
        self._link = DashboardLink(self._async_publish)
        self._store: Store = Store(hass, 1, undo_store_key(entry.entry_id))
        self.dashboard = PanelDashboard(self._async_request, check_entity=self._async_check_entity,
                                        changed=self._undo_changed)
        self._unsubscribe: Callable[[], None] | None = None
        # The last screenshot and when it was taken.
        self.screenshot: bytes | None = None
        self.screenshot_at = None
        self._listeners: list[Callable[[], None]] = []

    @property
    def name(self) -> str:
        return self.entry.title

    async def async_start(self) -> None:
        kept = await self._store.async_load()
        if isinstance(kept, dict) and isinstance(kept.get("steps"), list):
            self.dashboard.undo_steps = kept["steps"]
        broker = link_broker(self.hass)
        if broker is not None:
            # The broker of the direct link itself: none of this ever comes
            # from or goes to an MQTT broker.
            self._unsubscribe = broker.subscribe(f"{answer_prefix(self._base)}/+", self._answered)

    async def async_stop(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        self._link.fail_all("offline")

    @callback
    def _undo_changed(self, steps: list[dict]) -> None:
        self._store.async_delay_save(lambda: {"steps": steps}, 1)

    # The connection ----------------------------------------------------------

    def _answered(self, topic: str, payload: bytes, _retained: bool) -> None:
        self.hass.loop.call_soon_threadsafe(self._link.answered, topic, payload)

    async def _async_publish(self, text: str) -> bool:
        broker = link_broker(self.hass)
        return bool(broker is not None and broker.publish(command_topic(self._base), text.encode()))

    async def _async_ask(self, method: str, path: str, form: Mapping[str, Any] | None = None,
                         tiles_: list[Mapping[str, Any]] | None = None):
        try:
            return await self._link.request(method, path, form, tiles_)
        except DashboardLinkError as error:
            raise DashboardError(f"{self.name}: {_NO_ANSWER.get(error.code, error.code)}") from None

    async def _async_request(self, method: str, path: str, form: Mapping[str, Any] | None = None,
                             tiles_: list[Mapping[str, Any]] | None = None) -> Any:
        answer = await self._async_ask(method, path, form, tiles_)
        try:
            said = answer.json()
        except DashboardLinkError:
            raise DashboardError(f"{self.name}: {_NO_ANSWER['invalid']}") from None
        if path == "/api/dashboard" and isinstance(said, dict):
            self._link.knows_again = said.get("resend") is True
        if not answer.ok and method == "GET":
            raise DashboardError(f"{self.name}: {said.get('error', answer.status) if isinstance(said, dict) else answer.status}")
        return said

    # Entities ------------------------------------------------------------------

    async def _async_check_entity(self, entity_id: str, name: str) -> str | None:
        bridge = self._bridge
        secured = bool(bridge._panel_secured())
        if name in _NEEDS_PASSWORD and not secured:
            return (f"a {name} tile needs a Web Admin password on {self.name}: on the panel under "
                    "Settings > System > Security")
        if name == "energy":
            known = {entry["v"] for entry in await bridge._energy_search_entries(True)}
            released = {entry["v"] for entry in await bridge._energy_search_entries(secured)}
            if entity_id not in known:
                return (f"{entity_id} is no source of the Energy dashboard; there are: "
                        + (", ".join(sorted(known)) or "none"))
            if entity_id not in released:
                return self._not_released(entity_id)
            return None
        if self.hass.states.get(entity_id) is None:
            return f"{entity_id} is not in Home Assistant"
        if secured:
            return None
        domain = entity_id.split(".", 1)[0]
        lists = [key for key, domains in LIST_DOMAINS.items() if domain in domains]
        if any(entity_id in bridge._released_for_list(key) for key in lists):
            return None
        return self._not_released(entity_id)

    async def async_find_entities(self, query: str = "", type: str | None = None) -> dict[str, Any]:
        """The entities whose name, id, area or device has these words: of one
        tile type, or of all. Only those a tile of this panel may use."""
        if type is not None and type not in tiles.KINDS:
            raise tiles.TileError(f"no tile type {type!r}; there are: " + ", ".join(tiles.catalogue()))
        bridge = self._bridge
        secured = bool(bridge._panel_secured())
        if type == "energy":
            found = await bridge._energy_search_entries(secured)
        else:
            kinds = [tiles.KINDS[type]] if type else [kind for kind in tiles.KINDS.values() if not kind.built_in]
            domains = {domain for kind in kinds for domain in kind.takes}
            if type and not domains:
                raise tiles.TileError(f"a {type} tile takes no entity")
            if secured:
                ids = [state.entity_id for state in self.hass.states.async_all(sorted(domains))]
            else:
                ids = [entity for key, takes in LIST_DOMAINS.items() if domains & set(takes)
                       for entity in bridge._released_for_list(key) if entity.split(".", 1)[0] in domains]
            found = bridge._search_entries(dict.fromkeys(ids))
        words = [word for word in re.split(r"[\W_]+", str(query or "").casefold()) if word]

        def rank(entry: Mapping[str, Any]) -> tuple[int, str]:
            name = str(entry.get("t") or "").casefold()
            own = [word for word in re.split(r"[\W_]+", name) if word]
            return (0 if own == words else 1 if all(word in own for word in words) else 2 if all(word in name for word in words) else 3,
                    name)

        hits = sorted((entry for entry in found if all(
            word in " ".join(str(entry.get(part) or "") for part in ("t", "v", "a", "d")).casefold() for word in words)), key=rank)
        said: dict[str, Any] = {"entities": [self._described(entry) for entry in hits[:MOST_FOUND]]}
        if len(hits) > MOST_FOUND:
            said["more"] = f"{len(hits) - MOST_FOUND} more; say more words or a tile type"
        if not hits and not secured:
            said["note"] = (f"{self.name} has no Web Admin password: only the entities released to it under the HomeTiles "
                            "Bridge are searched")
        return said

    def _described(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """What tells one entity from another. Its state is not part of it."""
        state = self.hass.states.get(entry["v"])
        attributes = getattr(state, "attributes", None) or {}
        said = {"entity": entry["v"], "name": entry.get("t"), "area": entry.get("a"), "device": entry.get("d"),
                "unit": attributes.get("unit_of_measurement"), "kind": attributes.get("device_class")}
        if said["device"] == said["name"]:
            del said["device"]
        return {key: str(value) for key, value in said.items() if value}

    # The panel's own settings ------------------------------------------------------

    def _setting(self, name: str) -> tuple[str, Any] | None:
        """The setting's platform and state, None when this panel does not have it."""
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)
        for platform, suffix in settings.SETTINGS[name].entities:
            entity_id = registry.async_get_entity_id(platform, DOMAIN, entry_device_id(self.entry) + suffix)
            state = self.hass.states.get(entity_id) if entity_id else None
            if state is not None:
                return platform, state
        return None

    def settings(self) -> dict[str, Any]:
        said = {}
        for name, setting in settings.SETTINGS.items():
            if here := self._setting(name):
                platform, state = here
                said[name] = {"value": settings.read(platform, state.state, state.attributes), "about": setting.about,
                              "takes": settings.allowed(platform, state.attributes)}
        return said

    async def async_change_setting(self, name: str, value: Any, context: Any = None) -> dict[str, Any]:
        if name not in settings.SETTINGS or (here := self._setting(name)) is None:
            raise DashboardError(f"{self.name} has no setting {name!r}; there are: " + ", ".join(self.settings()))
        # The same switch on the panel as for its pages.
        await self.dashboard.changes_allowed()
        platform, state = here
        if name == "page_shown" and (page := self._page_named(value, state.attributes)) is not None:
            before = settings.read(platform, state.state, state.attributes)
            shown = await self.dashboard.show_page(page)
            return {"done": "changed", "setting": name, "before": before, "value": shown["name"], "page": shown["page"]}
        action, data = settings.action(name, platform, state.attributes, value)
        before = settings.read(platform, state.state, state.attributes)
        await self.hass.services.async_call(platform, action, {"entity_id": state.entity_id, **data}, blocking=True,
                                            context=context)
        now = self.hass.states.get(state.entity_id)
        return {"done": "changed", "setting": name, "before": before,
                "value": settings.read(platform, now.state, now.attributes) if now else None}

    @staticmethod
    def _page_named(value: Any, attributes: Mapping[str, Any]) -> Any:
        """The page a value of page_shown means, by its long name, short name or
        number; None for the screensaver and a tile's popup. A page opens the
        direct way: the select's own is refused while the panel's list of
        views is new, as after every changed tile."""
        said = str(value).strip()
        for target, label in (attributes.get("view_targets") or {}).items():
            if str(label).casefold() == said.casefold():
                return target.removeprefix("folder:") if target.startswith("folder:") else 0 if target == "home" else None
        # A long name of a tile or a page the list does not have yet.
        long = re.search(r" \[([a-z]+):(\d+)\]$", said)
        if long:
            return long.group(2) if long.group(1) == "f" else None
        return None if said.casefold() == "screensaver" else said

    def _not_released(self, entity_id: str) -> str:
        return (f"{self.name} may not use {entity_id} yet: release it under the HomeTiles Bridge > {self.name} > "
                "Configure, or set a Web Admin password on the panel, then it may use every entity")

    # The screenshot --------------------------------------------------------------

    async def async_take_screenshot(self) -> bytes:
        answer = await self._async_ask("POST", "/api/screenshot")
        if not answer.ok or answer.content_type != "image/jpeg":
            try:
                reason = answer.json().get("error")
            except (DashboardLinkError, AttributeError):
                reason = answer.status
            raise DashboardError(f"{self.name}: no screenshot, {reason}")
        self.screenshot = answer.body
        self.screenshot_at = dt_util.utcnow()
        for listener in list(self._listeners):
            listener()
        return answer.body

    @callback
    def async_listen_screenshot(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)


def panel_remotes(hass: HomeAssistant) -> dict[str, PanelRemote]:
    """Every loaded panel whose dashboard can be read, by its entry's id."""
    entries = hass.data.get(DOMAIN, {}).get("entries", {})
    return {entry_id: remote for entry_id, bridge in entries.items()
            if (remote := getattr(bridge, "dashboard_remote", None)) is not None}


def find_panel(hass: HomeAssistant, said: Any = None) -> PanelRemote:
    """A panel by its device, its entry or its name; without one the only one."""
    remotes = panel_remotes(hass)
    if not remotes:
        raise DashboardError("no panel can be set up from Home Assistant: it needs the direct connection and firmware "
                             "v0.9.14 or newer")
    if said in (None, ""):
        if len(remotes) == 1:
            return next(iter(remotes.values()))
        raise DashboardError("say which panel: " + ", ".join(remote.name for remote in remotes.values()))
    from homeassistant.helpers import device_registry as dr

    device = dr.async_get(hass).async_get(str(said))
    wanted = str(said).strip().casefold()
    for entry_id, remote in remotes.items():
        if said == entry_id or (device is not None and entry_id in device.config_entries):
            return remote
    named = [remote for remote in remotes.values() if wanted in (remote.name.casefold(), _device_name(hass, remote).casefold())]
    if len(named) == 1:
        return named[0]
    raise DashboardError(f"there is no panel {said!r}; there are: " + ", ".join(remote.name for remote in remotes.values()))


def _device_name(hass: HomeAssistant, remote: PanelRemote) -> str:
    """The name the user gave the panel's device, if any."""
    from homeassistant.helpers import device_registry as dr

    for device in dr.async_entries_for_config_entry(dr.async_get(hass), remote.entry.entry_id):
        if device.name_by_user:
            return device.name_by_user
    return remote.name


async def async_require_admin(hass: HomeAssistant, context: Any) -> None:
    """Changes come from an administrator, or from Home Assistant itself (an
    automation), which has no user."""
    user_id = getattr(context, "user_id", None)
    if user_id is None:
        return
    user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_admin:
        raise Unauthorized(context=context)


def as_home_assistant_error(error: tiles.TileError) -> HomeAssistantError:
    text = str(error)
    return HomeAssistantError(text[:1].upper() + text[1:])
