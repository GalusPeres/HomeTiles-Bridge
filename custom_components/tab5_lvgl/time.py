"""Time entities: when the panel's night mode starts and ends (night_mode.py)."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .device_helpers import entry_base_topic
from .night_mode import NightModeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    # Forwarded only for panels that announce the night mode (__init__.py).
    base_topic = entry_base_topic(entry)
    async_add_entities([
        HomeTilesNightTime(entry, base_topic, "start", "night_start", "mdi:clock-start"),
        HomeTilesNightTime(entry, base_topic, "end", "night_end", "mdi:clock-end"),
    ])


class HomeTilesNightTime(NightModeEntity, TimeEntity):
    """The night mode's start or end, to the minute."""

    def _show(self, value: time) -> None:
        self._attr_native_value = value

    async def async_set_value(self, value: time) -> None:
        await self._send(value.strftime("%H:%M"))
