"""Push buttons and rotary encoders wired to a HomeTiles panel.

The panel reports what was done with them (press, double press, long press,
turn left, turn right with its steps), automations decide what it does. An
event is sent once and never retained, so nothing repeats after a restart.
"""

from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

# MQTT calls also reach panels on the direct link (link_mqtt.py).
from . import link_mqtt as mqtt
from .device_helpers import (
    entry_base_topic,
    entry_device_id,
    entry_device_info,
    state_topic,
)
from .local_io import (
    LOCAL_DEVICE_TYPES,
    LOCAL_IO_BUTTON,
    entry_local_io,
    local_device_event_types,
    local_io_announced_entity_id,
    local_io_state_topic,
    local_io_unique_id,
    parse_input_event,
    parse_on_off_payload,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    base_topic = entry_base_topic(entry)
    async_add_entities(
        HomeTilesPanelInput(entry, base_topic, descriptor)
        for descriptor in entry_local_io(entry)
        if descriptor["type"] in LOCAL_DEVICE_TYPES
    )


class HomeTilesPanelInput(EventEntity):
    """A push button or a rotary encoder on a panel's GPIOs."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "panel_input"

    def __init__(
        self, entry: ConfigEntry, base_topic: str, descriptor: dict
    ) -> None:
        button = descriptor["type"] == LOCAL_IO_BUTTON
        self._device_info = entry_device_info(entry)
        self._attr_unique_id = local_io_unique_id(entry_device_id(entry), descriptor)
        if announced_entity_id := local_io_announced_entity_id(descriptor):
            # See HomeTilesLocalRelay: a suggestion for the registry.
            self.entity_id = announced_entity_id
        self._attr_name = descriptor["name"]
        self._attr_icon = "mdi:gesture-tap-button" if button else "mdi:knob"
        self._attr_device_class = EventDeviceClass.BUTTON if button else None
        self._attr_event_types = local_device_event_types(descriptor)
        self._topic_event = local_io_state_topic(base_topic, descriptor["id"])
        self._topic_available = state_topic(base_topic, "connected")
        self._unsub_event = None
        self._unsub_available = None

    @property
    def device_info(self):
        return self._device_info

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def _handle_event(msg: mqtt.ReceiveMessage) -> None:
            if msg.retain:
                return
            event = parse_input_event(msg.payload, self._attr_event_types)
            if event is None:
                return
            self._trigger_event(*event)
            self.async_write_ha_state()

        async def _handle_available(msg: mqtt.ReceiveMessage) -> None:
            available = parse_on_off_payload(msg.payload)
            if available is None:
                return
            self._attr_available = available
            self.async_write_ha_state()

        self._unsub_event = await mqtt.async_subscribe(
            self.hass, self._topic_event, _handle_event
        )
        self._unsub_available = await mqtt.async_subscribe(
            self.hass, self._topic_available, _handle_available
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_event:
            self._unsub_event()
            self._unsub_event = None
        if self._unsub_available:
            self._unsub_available()
            self._unsub_available = None
        await super().async_will_remove_from_hass()
