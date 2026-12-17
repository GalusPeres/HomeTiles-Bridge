"""Light entities for Tab5 device settings."""

from __future__ import annotations

import json
from typing import Any, Optional

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory

# MQTT calls also reach panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from .const import TOPIC_DISPLAY_BRIGHTNESS, TOPIC_SCREENSAVER_BRIGHTNESS
from .device_helpers import (
    command_topic,
    entry_base_topic,
    entry_device_id,
    entry_device_info,
    state_topic,
)
from .local_io import (
    LOCAL_IO_LED,
    entry_local_io,
    local_io_announced_entity_id,
    local_io_command_topic,
    local_io_state_topic,
    local_io_unique_id,
    parse_light_payload,
    parse_on_off_payload,
)

MIN_BRIGHTNESS_PERCENT = 1
MAX_BRIGHTNESS_PERCENT = 100
LEGACY_MIN_BRIGHTNESS_RAW = 121
LEGACY_MAX_BRIGHTNESS_RAW = 255


def _legacy_raw_to_percent(raw: int) -> int:
    """Decode the 121..255 protocol used by older firmware."""
    raw = max(LEGACY_MIN_BRIGHTNESS_RAW, min(LEGACY_MAX_BRIGHTNESS_RAW, raw))
    return round(
        MIN_BRIGHTNESS_PERCENT
        + (raw - LEGACY_MIN_BRIGHTNESS_RAW)
        * (MAX_BRIGHTNESS_PERCENT - MIN_BRIGHTNESS_PERCENT)
        / (LEGACY_MAX_BRIGHTNESS_RAW - LEGACY_MIN_BRIGHTNESS_RAW)
    )


def _percent_to_legacy_raw(percent: int) -> int:
    """Encode percent for firmware that still expects 121..255."""
    percent = max(MIN_BRIGHTNESS_PERCENT, min(MAX_BRIGHTNESS_PERCENT, percent))
    return round(
        LEGACY_MIN_BRIGHTNESS_RAW
        + (percent - MIN_BRIGHTNESS_PERCENT)
        * (LEGACY_MAX_BRIGHTNESS_RAW - LEGACY_MIN_BRIGHTNESS_RAW)
        / (MAX_BRIGHTNESS_PERCENT - MIN_BRIGHTNESS_PERCENT)
    )


def _percent_to_ha(percent: int) -> int:
    """Map the firmware's 1..100 percent range to HA's 1..255 range."""
    percent = max(MIN_BRIGHTNESS_PERCENT, min(MAX_BRIGHTNESS_PERCENT, percent))
    return round(
        1
        + (percent - MIN_BRIGHTNESS_PERCENT)
        * 254
        / (MAX_BRIGHTNESS_PERCENT - MIN_BRIGHTNESS_PERCENT)
    )


def _ha_to_percent(value: int) -> int:
    """Map HA's 1..255 brightness range to firmware percent."""
    value = max(1, min(255, value))
    return round(
        MIN_BRIGHTNESS_PERCENT
        + (value - 1)
        * (MAX_BRIGHTNESS_PERCENT - MIN_BRIGHTNESS_PERCENT)
        / 254
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    base_topic = entry_base_topic(entry)
    entities: list[LightEntity] = [
        Tab5DisplayLight(entry, base_topic),
        Tab5ScreensaverBrightnessLight(entry, base_topic),
    ]
    entities.extend(
        HomeTilesPanelStrip(entry, base_topic, descriptor)
        for descriptor in entry_local_io(entry)
        if descriptor["type"] == LOCAL_IO_LED
    )
    async_add_entities(entities)


class HomeTilesPanelStrip(LightEntity):
    """An LED strip on a panel's GPIO. Its effects run on the panel; the
    names are translated here (strings.json), they cost the panel nothing."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "panel_strip"
    _attr_icon = "mdi:led-strip-variant"
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, entry: ConfigEntry, base_topic: str, descriptor: dict) -> None:
        self._device_info = entry_device_info(entry)
        self._attr_unique_id = local_io_unique_id(entry_device_id(entry), descriptor)
        if announced_entity_id := local_io_announced_entity_id(descriptor):
            # See HomeTilesLocalRelay: a suggestion for the registry.
            self.entity_id = announced_entity_id
        self._attr_name = descriptor["name"]
        self._attr_effect_list = descriptor["effects"]
        self._topic_cmd = local_io_command_topic(base_topic, descriptor["id"])
        self._topic_state = local_io_state_topic(base_topic, descriptor["id"])
        self._topic_available = state_topic(base_topic, "connected")
        self._unsubs: list = []
        self._panel_available: Optional[bool] = None
        self._state_available = False
        self._attr_available = False

    @property
    def device_info(self):
        return self._device_info

    def _refresh_available(self) -> None:
        self._attr_available = self._panel_available is not False and self._state_available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_state(msg: mqtt.ReceiveMessage) -> None:
            state = parse_light_payload(msg.payload)
            if state is None:
                if str(msg.payload).strip().lower() in {"unknown", "unavailable"}:
                    self._state_available = False
                    self._refresh_available()
                    self.async_write_ha_state()
                return
            self._attr_is_on = state["on"]
            self._attr_brightness = state.get("brightness", self._attr_brightness)
            self._attr_rgb_color = state.get("rgb_color", self._attr_rgb_color)
            self._attr_effect = state.get("effect", self._attr_effect)
            self._state_available = True
            self._refresh_available()
            self.async_write_ha_state()

        async def _handle_available(msg: mqtt.ReceiveMessage) -> None:
            available = parse_on_off_payload(msg.payload)
            if available is None:
                return
            self._panel_available = available
            self._refresh_available()
            self.async_write_ha_state()

        self._unsubs = [
            await mqtt.async_subscribe(self.hass, self._topic_state, _handle_state),
            await mqtt.async_subscribe(self.hass, self._topic_available, _handle_available),
        ]

    async def async_will_remove_from_hass(self) -> None:
        for unsubscribe in self._unsubs:
            unsubscribe()
        self._unsubs = []
        await super().async_will_remove_from_hass()

    async def _async_send(self, payload: dict[str, Any]) -> None:
        await mqtt.async_publish(
            self.hass, self._topic_cmd, json.dumps(payload, separators=(",", ":")), qos=0, retain=False
        )

    async def async_turn_on(self, **kwargs) -> None:
        payload: dict[str, Any] = {"state": "on"}
        if ATTR_BRIGHTNESS in kwargs:
            payload["brightness"] = max(1, min(255, int(kwargs[ATTR_BRIGHTNESS])))
        if ATTR_RGB_COLOR in kwargs:
            payload["rgb_color"] = [max(0, min(255, int(c))) for c in kwargs[ATTR_RGB_COLOR]]
        if ATTR_EFFECT in kwargs:
            payload["effect"] = str(kwargs[ATTR_EFFECT])
        await self._async_send(payload)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_send({"state": "off"})


class Tab5DisplayLight(LightEntity):
    """Display brightness exposed as a light entity."""

    _attr_has_entity_name = True
    _attr_translation_key = "display_brightness"
    _attr_icon = "mdi:brightness-6"
    # A control like a lamp, no setting (#176, user 2026-12-11): it acts at
    # once, so it sits under Controls.
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(self, entry: ConfigEntry, base_topic: str) -> None:
        self._entry = entry
        self._device_info = entry_device_info(entry)
        self._attr_unique_id = f"{entry_device_id(entry)}_display_brightness_light"
        self._topic_cmd = command_topic(base_topic, TOPIC_DISPLAY_BRIGHTNESS)
        self._topic_state = state_topic(base_topic, TOPIC_DISPLAY_BRIGHTNESS)
        self._unsub_state = None
        self._last_nonzero: Optional[int] = None
        self._legacy_raw_topics = False

    @property
    def device_info(self):
        return self._device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_state(msg: mqtt.ReceiveMessage) -> None:
            value_text = msg.payload.strip()
            try:
                value = int(float(value_text))
            except (TypeError, ValueError):
                return
            self._legacy_raw_topics = value > MAX_BRIGHTNESS_PERCENT
            if self._legacy_raw_topics:
                percent = _legacy_raw_to_percent(value)
            else:
                percent = max(
                    MIN_BRIGHTNESS_PERCENT,
                    min(MAX_BRIGHTNESS_PERCENT, value),
                )
            brightness = _percent_to_ha(percent)
            self._attr_brightness = brightness
            self._attr_is_on = brightness > 0
            if brightness > 0:
                self._last_nonzero = brightness
            self.async_write_ha_state()

        self._unsub_state = await mqtt.async_subscribe(
            self.hass, self._topic_state, _handle_state
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs) -> None:
        brightness = kwargs.get("brightness")
        if brightness is None:
            brightness = self._last_nonzero if self._last_nonzero is not None else 255
        percent = _ha_to_percent(int(brightness))
        command = (
            _percent_to_legacy_raw(percent)
            if self._legacy_raw_topics
            else percent
        )
        await mqtt.async_publish(
            self.hass, self._topic_cmd, str(command), qos=0, retain=False
        )
        self._attr_brightness = _percent_to_ha(percent)
        self._attr_is_on = self._attr_brightness > 0
        if self._attr_brightness > 0:
            self._last_nonzero = self._attr_brightness
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        percent = MIN_BRIGHTNESS_PERCENT
        command = (
            _percent_to_legacy_raw(percent)
            if self._legacy_raw_topics
            else percent
        )
        await mqtt.async_publish(
            self.hass, self._topic_cmd, str(command), qos=0, retain=False
        )
        self._attr_brightness = 0
        self._attr_is_on = False
        self.async_write_ha_state()


class Tab5ScreensaverBrightnessLight(LightEntity):
    """Screensaver brightness exposed as a percentage-backed light entity."""

    _attr_has_entity_name = True
    _attr_translation_key = "screensaver_brightness"
    _attr_icon = "mdi:brightness-4"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(self, entry: ConfigEntry, base_topic: str) -> None:
        self._entry = entry
        self._device_info = entry_device_info(entry)
        self._attr_unique_id = (
            f"{entry_device_id(entry)}_screensaver_brightness_light"
        )
        self._topic_cmd = command_topic(base_topic, TOPIC_SCREENSAVER_BRIGHTNESS)
        self._topic_state = state_topic(base_topic, TOPIC_SCREENSAVER_BRIGHTNESS)
        self._unsub_state = None
        self._last_nonzero: Optional[int] = None

    @property
    def device_info(self):
        return self._device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_state(msg: mqtt.ReceiveMessage) -> None:
            raw_text = msg.payload.strip()
            try:
                percent = int(float(raw_text))
            except (TypeError, ValueError):
                return
            percent = max(
                MIN_BRIGHTNESS_PERCENT,
                min(MAX_BRIGHTNESS_PERCENT, percent),
            )
            brightness = _percent_to_ha(percent)
            self._attr_brightness = brightness
            self._attr_is_on = brightness > 0
            if self._attr_is_on:
                self._last_nonzero = brightness
            self.async_write_ha_state()

        self._unsub_state = await mqtt.async_subscribe(
            self.hass, self._topic_state, _handle_state
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs) -> None:
        brightness = kwargs.get("brightness")
        if brightness is None:
            brightness = self._last_nonzero if self._last_nonzero is not None else 255
        percent = _ha_to_percent(int(brightness))
        await mqtt.async_publish(
            self.hass,
            self._topic_cmd,
            str(percent),
            qos=0,
            retain=False,
        )
        self._attr_brightness = _percent_to_ha(percent)
        self._attr_is_on = self._attr_brightness > 0
        if self._attr_is_on:
            self._last_nonzero = self._attr_brightness
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        percent = MIN_BRIGHTNESS_PERCENT
        await mqtt.async_publish(
            self.hass,
            self._topic_cmd,
            str(percent),
            qos=0,
            retain=False,
        )
        self._attr_brightness = _percent_to_ha(percent)
        self._attr_is_on = False
        self.async_write_ha_state()
