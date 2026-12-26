"""The screenshot of a panel: a button that takes one and the image that
keeps it until the next. Panels on the direct link whose firmware announces
``dashboard`` (dashboard_panel.py).
"""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory

from .dashboard_panel import SCREENSHOT_UNIQUE_ID_SUFFIX, PanelRemote, as_home_assistant_error
from .dashboard_tiles import TileError
from .device_helpers import entry_device_id, entry_device_info


class HomeTilesScreenshotButton(ButtonEntity):
    """Takes a picture of what the panel shows."""

    _attr_has_entity_name = True
    _attr_translation_key = "screenshot"
    _attr_icon = "mdi:monitor-screenshot"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry, remote: PanelRemote) -> None:
        self._remote = remote
        self._attr_device_info = entry_device_info(entry)
        self._attr_unique_id = f"{entry_device_id(entry)}_take_screenshot"

    async def async_press(self) -> None:
        try:
            await self._remote.async_take_screenshot()
        except TileError as error:
            raise as_home_assistant_error(error) from None


class HomeTilesScreenshot(ImageEntity):
    """What the panel showed when the last screenshot was taken."""

    _attr_has_entity_name = True
    _attr_translation_key = "screenshot"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, remote: PanelRemote) -> None:
        super().__init__(hass)
        self._remote = remote
        self._attr_device_info = entry_device_info(entry)
        self._attr_unique_id = f"{entry_device_id(entry)}{SCREENSHOT_UNIQUE_ID_SUFFIX}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._remote.async_listen_screenshot(self._taken))

    @callback
    def _taken(self) -> None:
        self._attr_image_last_updated = self._remote.screenshot_at
        self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        return self._remote.screenshot
