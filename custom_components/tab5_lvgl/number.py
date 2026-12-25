"""Number entities for Tab5 device settings."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory

# MQTT calls also reach panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from .capabilities import merged_capabilities_data, supports
from .const import TOPIC_DISPLAY_BRIGHTNESS
from .device_helpers import (
    command_topic,
    entry_base_topic,
    entry_device_info,
    entry_device_id,
    state_topic,
)
from .night_mode import NightModeEntity
from .local_io import (
    LOCAL_IO_LED,
    entry_local_io,
    local_io_announced_entity_id,
    local_io_command_topic,
    local_io_state_topic,
    local_io_unique_id,
    parse_light_payload,
)

MIN_BRIGHTNESS_PERCENT = 1
MAX_BRIGHTNESS_PERCENT = 100
LEGACY_MIN_BRIGHTNESS_RAW = 121
LEGACY_MAX_BRIGHTNESS_RAW = 255


def _legacy_raw_to_percent(raw: int) -> int:
    raw = max(LEGACY_MIN_BRIGHTNESS_RAW, min(LEGACY_MAX_BRIGHTNESS_RAW, raw))
    return round(
        MIN_BRIGHTNESS_PERCENT
        + (raw - LEGACY_MIN_BRIGHTNESS_RAW)
        * (MAX_BRIGHTNESS_PERCENT - MIN_BRIGHTNESS_PERCENT)
        / (LEGACY_MAX_BRIGHTNESS_RAW - LEGACY_MIN_BRIGHTNESS_RAW)
    )


def _percent_to_legacy_raw(percent: int) -> int:
    percent = max(MIN_BRIGHTNESS_PERCENT, min(MAX_BRIGHTNESS_PERCENT, percent))
    return round(
        LEGACY_MIN_BRIGHTNESS_RAW
        + (percent - MIN_BRIGHTNESS_PERCENT)
        * (LEGACY_MAX_BRIGHTNESS_RAW - LEGACY_MIN_BRIGHTNESS_RAW)
        / (MAX_BRIGHTNESS_PERCENT - MIN_BRIGHTNESS_PERCENT)
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    # Forwarded only with the panel's Assist (ASSIST_PLATFORMS): the Timer
    # volume. Display brightness is the light platform's; this number class
    # stays for reference and is not created.
    capabilities = merged_capabilities_data(entry)
    entities: list[NumberEntity] = []
    # Also a panel without a microphone that keeps timers (timer_host.py);
    # none for a panel that keeps it on its Audio page (user 2026-12-13).
    if ((supports(capabilities, "audio_input") or supports(capabilities, "timers"))
            and not supports(capabilities, "timer_settings")):
        from .timer_volume_number import HomeTilesTimerVolumeNumber

        entities.append(HomeTilesTimerVolumeNumber(entry))
    # The effect speed of each LED strip on the panel's GPIOs.
    base_topic = entry_base_topic(entry)
    entities.extend(
        HomeTilesStripSpeed(entry, base_topic, descriptor)
        for descriptor in entry_local_io(entry)
        if descriptor["type"] == LOCAL_IO_LED
    )
    # The night mode's brightness, and the one after a touch.
    if supports(capabilities, "night_mode"):
        entities.append(HomeTilesNightBrightness(
            entry, base_topic, "brightness", "night_brightness", "mdi:brightness-4"))
        entities.append(HomeTilesNightBrightness(
            entry, base_topic, "touch_brightness", "night_touch_brightness", "mdi:brightness-6"))
    async_add_entities(entities)


class HomeTilesNightBrightness(NightModeEntity, NumberEntity):
    """A brightness of the panel's night mode (night_mode.py)."""

    _attr_native_min_value = MIN_BRIGHTNESS_PERCENT
    _attr_native_max_value = MAX_BRIGHTNESS_PERCENT
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "%"
    _attr_mode = NumberMode.SLIDER

    def _show(self, value: int) -> None:
        self._attr_native_value = value

    async def async_set_native_value(self, value: float) -> None:
        await self._send(max(MIN_BRIGHTNESS_PERCENT, min(MAX_BRIGHTNESS_PERCENT, round(value))))


class HomeTilesStripSpeed(NumberEntity):
    """How fast an LED strip's effect runs: 50 % is its own pace, 1 % a
    fifth of it, 100 % five times."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "strip_speed"
    _attr_icon = "mdi:speedometer"
    _attr_native_min_value = 1
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "%"
    _attr_mode = NumberMode.SLIDER

    def __init__(self, entry: ConfigEntry, base_topic: str, descriptor: dict) -> None:
        self._device_info = entry_device_info(entry)
        self._attr_unique_id = f"{local_io_unique_id(entry_device_id(entry), descriptor)}_speed"
        self._attr_translation_placeholders = {"name": descriptor["name"]}
        if announced_entity_id := local_io_announced_entity_id(descriptor):
            self.entity_id = f"number.{announced_entity_id.split('.', 1)[1]}_speed"
        self._topic_cmd = local_io_command_topic(base_topic, descriptor["id"])
        self._topic_state = local_io_state_topic(base_topic, descriptor["id"])
        self._unsub_state = None

    @property
    def device_info(self):
        return self._device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_state(msg: mqtt.ReceiveMessage) -> None:
            state = parse_light_payload(msg.payload)
            if state is None or "speed" not in state:
                return
            self._attr_native_value = state["speed"]
            self.async_write_ha_state()

        self._unsub_state = await mqtt.async_subscribe(self.hass, self._topic_state, _handle_state)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await super().async_will_remove_from_hass()

    async def async_set_native_value(self, value: float) -> None:
        speed = max(1, min(100, round(value)))
        await mqtt.async_publish(
            self.hass, self._topic_cmd, json.dumps({"speed": speed}, separators=(",", ":")), qos=0, retain=False
        )


class Tab5BrightnessNumber(NumberEntity):
    """Display brightness control."""

    _attr_has_entity_name = True
    _attr_translation_key = "display_brightness"
    _attr_icon = "mdi:brightness-6"
    _attr_native_min_value = MIN_BRIGHTNESS_PERCENT
    _attr_native_max_value = MAX_BRIGHTNESS_PERCENT
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry, base_topic: str) -> None:
        self._entry = entry
        self._device_info = entry_device_info(entry)
        self._attr_unique_id = f"{entry_device_id(entry)}_display_brightness"
        self._topic_cmd = command_topic(base_topic, TOPIC_DISPLAY_BRIGHTNESS)
        self._topic_state = state_topic(base_topic, TOPIC_DISPLAY_BRIGHTNESS)
        self._unsub_state = None
        self._legacy_raw_topics = False

    @property
    def device_info(self):
        return self._device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_state(msg: mqtt.ReceiveMessage) -> None:
            raw = msg.payload.strip()
            try:
                value = int(float(raw))
            except (TypeError, ValueError):
                return
            self._legacy_raw_topics = value > MAX_BRIGHTNESS_PERCENT
            if self._legacy_raw_topics:
                value = _legacy_raw_to_percent(value)
            else:
                value = max(
                    MIN_BRIGHTNESS_PERCENT,
                    min(MAX_BRIGHTNESS_PERCENT, value),
                )
            self._attr_native_value = value
            self.async_write_ha_state()

        self._unsub_state = await mqtt.async_subscribe(
            self.hass, self._topic_state, _handle_state
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_state:
            self._unsub_state()
            self._unsub_state = None
        await super().async_will_remove_from_hass()

    async def async_set_native_value(self, value: float) -> None:
        value_int = int(round(value))
        value_int = max(
            MIN_BRIGHTNESS_PERCENT,
            min(MAX_BRIGHTNESS_PERCENT, value_int),
        )
        command = (
            _percent_to_legacy_raw(value_int)
            if self._legacy_raw_topics
            else value_int
        )
        await mqtt.async_publish(
            self.hass, self._topic_cmd, str(command), qos=0, retain=False
        )
        self._attr_native_value = value_int
        self.async_write_ha_state()
