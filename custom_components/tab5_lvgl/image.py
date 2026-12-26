"""A panel's last screenshot (dashboard_entities.py)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .dashboard_entities import HomeTilesScreenshot
from .dashboard_panel import panel_remotes


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    remote = panel_remotes(hass).get(entry.entry_id)
    if remote is not None:
        async_add_entities([HomeTilesScreenshot(hass, entry, remote)])
