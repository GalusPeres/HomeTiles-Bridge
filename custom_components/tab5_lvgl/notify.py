"""Messages for a HomeTiles panel's status card.

One notify entity per panel that announces the ``messages`` capability
(panel_messages.py holds the contract). ``notify.send_message`` puts a row on
the panel's status card; ``tab5_lvgl.send_message`` does the same with an
icon, a color and an id of its own, and ``tab5_lvgl.dismiss_message`` takes
one or all of them back. A message somebody dismisses on the panel fires
``tab5_lvgl_message_dismissed``.
"""

from __future__ import annotations

import asyncio
import logging
from time import monotonic

import voluptuous as vol

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform

# MQTT calls also reach panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from . import panel_messages
from .capabilities import merged_capabilities_data, supports
from .command_channel import entry_pairing_key
from .const import DOMAIN
from .device_helpers import entry_base_topic, entry_device_id, entry_device_info, state_topic
from .local_camera import RateLimitedWarnings, parse_connected

_LOGGER = logging.getLogger(__name__)

_WARNING_INTERVAL_S = 300.0
# The list goes to a panel this long after it connected: the panel
# subscribes to its commands right after that.
MESSAGES_CONNECT_DELAY_S = 3.0

SERVICE_SEND_MESSAGE = "send_message"
SERVICE_DISMISS_MESSAGE = "dismiss_message"
ATTR_MESSAGE = "message"
ATTR_TITLE = "title"
ATTR_MESSAGE_ID = "message_id"
ATTR_ICON = "icon"
ATTR_COLOR = "color"

SEND_MESSAGE_SCHEMA = {
    vol.Required(ATTR_MESSAGE): cv.string,
    vol.Optional(ATTR_TITLE): cv.string,
    vol.Optional(ATTR_MESSAGE_ID): cv.string,
    vol.Optional(ATTR_ICON): cv.string,
    vol.Optional(ATTR_COLOR): vol.Any(cv.string, [vol.Coerce(int)]),
}
DISMISS_MESSAGE_SCHEMA = {vol.Optional(ATTR_MESSAGE_ID): cv.string}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    # Only panels whose firmware shows messages announce the capability.
    if not supports(merged_capabilities_data(entry), "messages"):
        return
    async_add_entities([HomeTilesMessagesNotify(hass, entry, entry_base_topic(entry))])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SEND_MESSAGE, SEND_MESSAGE_SCHEMA, "async_send_panel_message")
    platform.async_register_entity_service(
        SERVICE_DISMISS_MESSAGE, DISMISS_MESSAGE_SCHEMA, "async_dismiss_panel_message")


class HomeTilesMessagesNotify(NotifyEntity):
    """The panel's message list; Home Assistant's notify target for it."""

    _attr_has_entity_name = True
    _attr_translation_key = "messages"
    _attr_icon = "mdi:bell-outline"
    _attr_should_poll = False
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, base_topic: str) -> None:
        self._entry_id = entry.entry_id
        self._paired = entry_pairing_key(entry) is not None
        self._attr_device_info = entry_device_info(entry)
        self._device_id = entry_device_id(entry)
        self._attr_unique_id = panel_messages.notify_unique_id(self._device_id)
        self._base = base_topic
        # Kept over a reload of the entry; a Home Assistant restart empties it.
        stores = hass.data.setdefault(DOMAIN, {}).setdefault(
            panel_messages.PANEL_MESSAGES_KEY, {})
        self._messages = stores.setdefault(self._entry_id, panel_messages.PanelMessages())
        self._panel_online: bool | None = None
        self._connect_task: asyncio.Task | None = None
        self._warnings = RateLimitedWarnings(_WARNING_INTERVAL_S)
        self._subscriptions = []

    @property
    def extra_state_attributes(self) -> dict:
        return {"messages": self._messages.count()}

    # Home Assistant -> panel ---------------------------------------------

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        await self.async_send_panel_message(message, title)

    async def async_send_panel_message(self, message: str, title: str | None = None,
                                       message_id: str | None = None, icon: str | None = None,
                                       color=None) -> None:
        new_id = self._messages.add(
            panel_messages.clean_text(message, title), monotonic(), message_id,
            panel_messages.clean_icon(icon), panel_messages.clean_color(color))
        if new_id is None:
            return
        self.async_write_ha_state()
        await self._async_send_list(new_id)

    async def async_dismiss_panel_message(self, message_id: str | None = None) -> None:
        changed = self._messages.clear() if message_id is None else self._messages.dismiss(message_id)
        if changed:
            self.async_write_ha_state()
            await self._async_send_list()

    async def _async_send_list(self, new_id: str | None = None) -> bool:
        if self._panel_online is not True:
            return False  # Sent on the next connect.
        payload = panel_messages.build_messages_command(self._messages, monotonic(), new_id)
        try:
            sent = await panel_messages.async_publish_messages_command(
                self.hass, self._bridge(), self._paired, self._base, payload, mqtt.async_publish)
        except Exception:  # noqa: BLE001 - the next change or connect sends again
            _LOGGER.debug("HomeTiles messages for %s not sent", self._base, exc_info=True)
            sent = False
        if not sent and self._warnings.allow("messages_not_sent", monotonic()):
            _LOGGER.warning("HomeTiles messages for %s not sent: panel not connected", self._base)
        return sent

    def _bridge(self):
        data = getattr(self.hass, "data", None)
        domain = data.get(DOMAIN, {}) if isinstance(data, dict) else {}
        return domain.get("entries", {}).get(self._entry_id)

    @callback
    def _schedule_list(self) -> None:
        # One pending send per panel; a newer connect replaces it.
        if self._connect_task is not None:
            self._connect_task.cancel()
        self._connect_task = self.hass.async_create_background_task(
            self._async_send_after_connect(), f"hometiles_messages_{self._entry_id}")

    async def _async_send_after_connect(self) -> None:
        await asyncio.sleep(MESSAGES_CONNECT_DELAY_S)
        await self._async_send_list()

    # Panel -> Home Assistant ---------------------------------------------

    async def _async_handle_request(self, request: dict) -> None:
        if request["op"] == "clear":
            dismissed = self._messages.ids()
            self._messages.clear()
        else:
            dismissed = [request["id"]] if self._messages.dismiss(request["id"]) else []
        if dismissed:
            self.async_write_ha_state()
            for message_id in dismissed:
                self.hass.bus.async_fire(panel_messages.EVENT_MESSAGE_DISMISSED, {
                    "entity_id": self.entity_id, "message_id": message_id})
        # Always answered with the list as it is now: a panel that asked for
        # a message Home Assistant already took back drops it as well.
        await self._async_send_list()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def handle_connected(msg: mqtt.ReceiveMessage) -> None:
            online = parse_connected(msg.payload)
            if online is None:
                return
            self._panel_online = online
            if online:
                # A panel keeps its messages in RAM: send them on every
                # connect, also one that restarted before its offline
                # message arrived.
                self._schedule_list()

        async def handle_request(msg: mqtt.ReceiveMessage) -> None:
            request = panel_messages.parse_request(msg.payload)
            if request is None:
                if self._warnings.allow("invalid_messages_request", monotonic()):
                    _LOGGER.warning("HomeTiles messages request ignored for %s: invalid payload",
                                    self._base)
                return
            await self._async_handle_request(request)

        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, state_topic(self._base, "connected"), handle_connected, qos=0))
        self._subscriptions.append(await mqtt.async_subscribe(
            self.hass, panel_messages.messages_status_topic(self._base), handle_request, qos=0))

    async def async_will_remove_from_hass(self) -> None:
        if self._connect_task is not None:
            self._connect_task.cancel()
            self._connect_task = None
        for unsubscribe in self._subscriptions:
            unsubscribe()
        self._subscriptions = []
        await super().async_will_remove_from_hass()
