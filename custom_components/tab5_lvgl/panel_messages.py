"""Messages on a panel's status card.

A panel that announces the ``messages`` capability gets a notify entity
(notify.py). What is sent to it shows as a row on the panel's status card
with a bell and a count in its head, until somebody dismisses it there or
Home Assistant takes it back. The list lives here in memory, newest first;
the panel keeps only what it was sent last.

MQTT contract (base = the panel base topic, firmware
src/ui/status/panel_message_contract.h):

  {base}/cmnd/messages   Bridge -> panel, QoS0, not retained. Sealed on the
      encrypted command channel (data name "messages") once pairing is
      active. Always the whole list, sent on every change and every connect:
        {"v":1,"op":"messages","new":"<id>","messages":[
          {"id":"<id>","text":"...","age":180,"icon":"washing-machine",
           "color":"4DA3FF"}]}
      "new" names the message that just arrived (the panel announces it) and
      is absent otherwise; "age" is seconds since it arrived; "icon" (an MDI
      name) and "color" (RRGGBB) are optional.
  {base}/stat/messages   panel -> Bridge, not retained:
        {"v":1,"op":"dismiss","id":"<id>"}
        {"v":1,"op":"clear"}
"""

from __future__ import annotations

import json
import secrets
from typing import Any

MESSAGES_PROTOCOL_VERSION = 1
MESSAGES_LEAF = "messages"
# Data name on the encrypted command channel (command_channel.SEALED_DATA).
SEALED_DATA_NAME = "messages"
# hass.data[DOMAIN][...]: entry id -> PanelMessages, kept over a reload.
PANEL_MESSAGES_KEY = "panel_messages"
# Fired when somebody dismissed a message on the panel.
EVENT_MESSAGE_DISMISSED = "tab5_lvgl_message_dismissed"

# The panel's own limits (panel_message_contract.h).
MAX_MESSAGES = 8
MAX_TEXT_BYTES = 120
MAX_ID_CHARS = 32
MAX_ICON_CHARS = 48
MAX_AGE_SECONDS = 30 * 24 * 3600
REQUEST_MAX_PAYLOAD = 128

_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_ICON_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def messages_command_topic(base_topic: str) -> str:
    return f"{base_topic}/cmnd/{MESSAGES_LEAF}"


def messages_status_topic(base_topic: str) -> str:
    return f"{base_topic}/stat/{MESSAGES_LEAF}"


def notify_unique_id(device_id: str) -> str:
    return f"{device_id}_messages"


def cut_utf8(text: str, limit: int) -> str:
    """The longest prefix of text within limit UTF-8 bytes."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", errors="ignore")


def clean_text(message: Any, title: Any = None) -> str:
    """One line for the panel: "Title: message", control characters as spaces."""
    parts = []
    for part in (title, message):
        if not isinstance(part, str):
            continue
        part = " ".join("".join(char if char >= " " else " " for char in part).split())
        if part:
            parts.append(part)
    return cut_utf8(": ".join(parts), MAX_TEXT_BYTES).rstrip()


def valid_message_id(value: Any) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= MAX_ID_CHARS
            and all(char in _ID_CHARS for char in value))


def clean_icon(value: Any) -> str | None:
    """An MDI name without its "mdi:" prefix; None when it is not one."""
    if not isinstance(value, str):
        return None
    name = value.strip().lower()
    if name.startswith("mdi:"):
        name = name[4:]
    if 0 < len(name) <= MAX_ICON_CHARS and all(char in _ICON_CHARS for char in name):
        return name
    return None


def clean_color(value: Any) -> str | None:
    """RRGGBB from "#RRGGBB", "RRGGBB" or [r, g, b]; None when it is none."""
    if isinstance(value, (list, tuple)) and len(value) == 3:
        if all(isinstance(part, int) and not isinstance(part, bool) and 0 <= part <= 255
               for part in value):
            return "".join(f"{part:02X}" for part in value)
        return None
    if not isinstance(value, str):
        return None
    text = value.strip().lstrip("#")
    if len(text) == 6 and all(char in _HEX_CHARS for char in text):
        return text.upper()
    return None


class PanelMessages:
    """One panel's messages, newest first."""

    def __init__(self) -> None:
        self._messages: list[dict[str, Any]] = []

    def add(self, text: str, now: float, message_id: str | None = None,
            icon: str | None = None, color: str | None = None) -> str | None:
        """A new message, or a new text for a known id; None for an empty text."""
        if not text:
            return None
        if not valid_message_id(message_id):
            message_id = secrets.token_hex(6)
        self._messages = [entry for entry in self._messages if entry["id"] != message_id]
        self._messages.insert(0, {"id": message_id, "text": text, "at": now,
                                  "icon": icon, "color": color})
        del self._messages[MAX_MESSAGES:]
        return message_id

    def dismiss(self, message_id: Any) -> bool:
        kept = [entry for entry in self._messages if entry["id"] != message_id]
        changed = len(kept) != len(self._messages)
        self._messages = kept
        return changed

    def clear(self) -> bool:
        changed = bool(self._messages)
        self._messages = []
        return changed

    def count(self) -> int:
        return len(self._messages)

    def ids(self) -> list[str]:
        return [entry["id"] for entry in self._messages]

    def entries(self, now: float) -> list[dict[str, Any]]:
        """The list for the panel, keys in the contract's order."""
        result = []
        for entry in self._messages:
            age = int(max(0.0, min(float(MAX_AGE_SECONDS), now - entry["at"])))
            item: dict[str, Any] = {"id": entry["id"], "text": entry["text"], "age": age}
            if entry["icon"]:
                item["icon"] = entry["icon"]
            if entry["color"]:
                item["color"] = entry["color"]
            result.append(item)
        return result


def build_messages_command(messages: PanelMessages, now: float, new_id: str | None = None) -> str:
    payload: dict[str, Any] = {"v": MESSAGES_PROTOCOL_VERSION, "op": "messages"}
    if new_id is not None and new_id in messages.ids():
        payload["new"] = new_id
    payload["messages"] = messages.entries(now)
    # Raw UTF-8: texts keep their size limit on the panel.
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def parse_request(payload: Any) -> dict[str, Any] | None:
    """A request of the panel's status card; None when invalid."""
    if isinstance(payload, bytes):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(payload, str) or not payload or len(payload) > REQUEST_MAX_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("v") != MESSAGES_PROTOCOL_VERSION:
        return None
    op = data.get("op")
    if op == "clear":
        return {"op": "clear"}
    if op == "dismiss" and valid_message_id(data.get("id")):
        return {"op": "dismiss", "id": data["id"]}
    return None


async def async_publish_messages_command(hass: Any, bridge: Any, paired: bool, base_topic: str,
                                         payload: str, publish) -> bool:
    """Send the list; sealed through the running Bridge when paired.

    Mirrors assist.async_publish_assist_command: a paired panel never gets an
    unencrypted command, so without a running Bridge it is dropped.
    """
    sealed_publish = getattr(bridge, "async_publish_messages_command", None)
    if sealed_publish is not None:
        await sealed_publish(payload)
        return True
    if paired:
        return False
    await publish(hass, messages_command_topic(base_topic), payload, qos=0, retain=False)
    return True
