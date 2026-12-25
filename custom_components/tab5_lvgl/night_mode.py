"""The panel's night mode in Home Assistant (firmware capability "night_mode").

Between two times of day the display is dimmer or off while nobody touches it;
a touch brightens it for a while. The panel keeps its settings as one retained
JSON object on {base}/stat/night_mode and takes any of its fields on
{base}/cmnd/night_mode, so the six entities share one topic:

  {"mode":"dim","start":"22:00","end":"07:00","brightness":5,
   "touch_brightness":40,"after":30}
"""

from __future__ import annotations

from datetime import time
import json
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import EntityCategory

# MQTT calls also reach panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from .const import TOPIC_NIGHT_MODE
from .device_helpers import command_topic, entry_device_id, entry_device_info, state_topic

# What the display does at night, as the panel names it.
NIGHT_MODES = ["normal", "dim", "off"]
# The panel's steps for the time after a touch, the sleep select's option keys.
NIGHT_AFTER_SECONDS = {
    "5s": 5, "15s": 15, "30s": 30, "60s": 60,
    "5min": 300, "15min": 900, "30min": 1800, "60min": 3600,
}


def parse_night_state(payload: Any) -> dict[str, Any] | None:
    """The panel's settings with Home Assistant's types, None when unreadable."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("mode") not in NIGHT_MODES:
        return None
    result: dict[str, Any] = {"mode": data["mode"]}
    for key in ("start", "end"):
        try:
            result[key] = time.fromisoformat(data.get(key))
        except (TypeError, ValueError):
            return None
    for key in ("brightness", "touch_brightness"):
        value = data.get(key)
        if type(value) is not int or not 1 <= value <= 100:
            return None
        result[key] = value
    after = {seconds: option for option, seconds in NIGHT_AFTER_SECONDS.items()}
    if data.get("after") not in after:
        return None
    result["after"] = after[data["after"]]
    return result


class NightModeEntity:
    """One field of the night mode; its platform class shows and sets it."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, base_topic: str, field: str, key: str, icon: str) -> None:
        self._field = field
        self._attr_device_info = entry_device_info(entry)
        self._attr_unique_id = f"{entry_device_id(entry)}_{key}"
        self._attr_translation_key = key
        self._attr_icon = icon
        self._topic_cmd = command_topic(base_topic, TOPIC_NIGHT_MODE)
        self._topic_state = state_topic(base_topic, TOPIC_NIGHT_MODE)
        self._unsub_state = None

    def _show(self, value: Any) -> None:
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_state(msg: mqtt.ReceiveMessage) -> None:
            state = parse_night_state(msg.payload)
            if state is None:
                return
            self._show(state[self._field])
            self.async_write_ha_state()

        self._unsub_state = await mqtt.async_subscribe(self.hass, self._topic_state, _handle_state)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await super().async_will_remove_from_hass()

    async def _send(self, value: Any) -> None:
        """Change only this field; the panel answers with all of them."""
        payload = json.dumps({self._field: value}, separators=(",", ":"))
        await mqtt.async_publish(self.hass, self._topic_cmd, payload, qos=0, retain=False)
