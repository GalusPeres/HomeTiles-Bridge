"""Helpers for Tab5 device entities."""

from __future__ import annotations

from typing import Any, Dict, Mapping

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import (
    CONF_BASE_TOPIC,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_MANUFACTURER,
    CONF_MODEL,
    DEFAULT_BASE,
    DOMAIN,
)


# The Bridge's own config entry holds what belongs to no panel (camera_sources.py).
BRIDGE_ENTRY_KEY = "hometiles_bridge_entry"


def is_bridge_entry(entry: Any) -> bool:
  data = getattr(entry, "data", None)
  return isinstance(data, Mapping) and data.get(BRIDGE_ENTRY_KEY) is True


def panel_entries(hass: Any) -> list:
  """This integration's entries that are panels."""
  return [entry for entry in hass.config_entries.async_entries(DOMAIN) if not is_bridge_entry(entry)]


def _merged_entry_data(entry: ConfigEntry) -> Dict[str, Any]:
    data = dict(entry.data or {})
    if entry.options:
        data.update(entry.options)
    return data


def normalise_topic(value: str | None, default: str) -> str:
    result = (value or "").strip() or default
    while result.endswith("/"):
        result = result[:-1]
    return result or default


def entry_base_topic(entry: ConfigEntry) -> str:
    data = _merged_entry_data(entry)
    return normalise_topic(data.get(CONF_BASE_TOPIC), DEFAULT_BASE)


def entry_device_id(entry: ConfigEntry) -> str:
    data = _merged_entry_data(entry)
    return data.get(CONF_DEVICE_ID) or entry.entry_id


def entry_device_name(entry: ConfigEntry) -> str:
    data = _merged_entry_data(entry)
    custom_name = data.get(CONF_DEVICE_NAME)
    if custom_name:
        return custom_name
    device_id = data.get(CONF_DEVICE_ID)
    if device_id:
        suffix = str(device_id)[-4:].upper()
        return f"Panel {suffix}"
    return "HomeTiles Panel"


def entry_device_fields(entry: ConfigEntry) -> Dict[str, Any]:
    """The panel's device as plain values, for the device registry.

    Manufacturer and model are only there once the panel has told them. Code
    that needs a single value takes it from here: a DeviceInfo is not read like
    a dict (Home Assistant 2026.12 warns about it, 2027.12 stops supporting it).
    """
    data = _merged_entry_data(entry)
    fields: Dict[str, Any] = {
        "identifiers": {(DOMAIN, entry_device_id(entry))},
        "name": entry_device_name(entry),
    }
    for key, conf in (("manufacturer", CONF_MANUFACTURER), ("model", CONF_MODEL)):
        value = data.get(conf)
        if value:
            fields[key] = value
    return fields


def entry_device_info(entry: ConfigEntry) -> DeviceInfo:
    fields = entry_device_fields(entry)
    return DeviceInfo(
        identifiers=fields["identifiers"],
        name=fields["name"],
        manufacturer=fields.get("manufacturer"),
        model=fields.get("model"),
    )


def command_topic(base_topic: str, leaf: str) -> str:
    return f"{base_topic}/cmnd/{leaf}"


def state_topic(base_topic: str, leaf: str) -> str:
    return f"{base_topic}/stat/{leaf}"


def sensor_topic(base_topic: str, leaf: str) -> str:
    return f"{base_topic}/sensor/{leaf}"
