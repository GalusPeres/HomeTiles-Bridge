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
      name) and "color" (RRGGBB) are optional. "src" says where it came from
      when that is not the panel's notify entity: "ha" (one of Home
      Assistant's own notifications) or "rule" (one of the panel's rules);
      "quiet":true asks the panel not to sound for it.
  {base}/stat/messages   panel -> Bridge, not retained:
        {"v":1,"op":"dismiss","id":"<id>"}
        {"v":1,"op":"clear"}
        {"v":1,"op":"config","ha":true,"rules":2}
        {"v":1,"op":"rule","n":0,"entity":"binary_sensor.window",
         "when":"is","value":"on","for":600,"text":"Window open",
         "icon":"window-open","color":"F59E0B","quiet":true}
      "config" is what the panel's Web Admin page asks for, sent on every
      connect and every change: "ha" also shows Home Assistant's own
      notifications (persistent_notification) on this panel; "rules" says how
      many "rule" requests follow (n = 0 .. rules - 1) and drops every rule
      the panel had before. A rule shows its text while its entity's state
      "is" / is "not" the value, or lies "above" / "below" the number, for at
      least "for" seconds; its message goes when that ends.
"""

from __future__ import annotations

import hashlib
import json
import re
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
# A rule carries its text.
CONFIG_MAX_PAYLOAD = 640
MAX_RULES = 8
MAX_RULE_VALUE_CHARS = 32
MAX_RULE_DELAY_S = 24 * 3600
MAX_ENTITY_CHARS = 128
RULE_CONDITIONS = ("is", "not", "above", "below")
SOURCE_HA = "ha"
SOURCE_RULE = "rule"
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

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
            icon: str | None = None, color: str | None = None,
            source: str | None = None, quiet: bool = False, fill: bool = False) -> str | None:
        """A new message, or a new text for a known id; None for an empty text."""
        if not text:
            return None
        if not valid_message_id(message_id):
            message_id = secrets.token_hex(6)
        self._messages = [entry for entry in self._messages if entry["id"] != message_id]
        self._messages.insert(0, {"id": message_id, "text": text, "at": now,
                                  "icon": icon, "color": color,
                                  "src": source if source in (SOURCE_HA, SOURCE_RULE) else None,
                                  "quiet": bool(quiet),
                                  # Its row filled with its color, like a filled tile.
                                  "fill": bool(fill) and bool(color)})
        del self._messages[MAX_MESSAGES:]
        return message_id

    def drop_source(self, source: str) -> bool:
        """Every message of one source goes (the panel no longer asks for it)."""
        kept = [entry for entry in self._messages if entry.get("src") != source]
        changed = len(kept) != len(self._messages)
        self._messages = kept
        return changed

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
            if entry.get("src"):
                item["src"] = entry["src"]
            if entry.get("quiet"):
                item["quiet"] = True
            if entry.get("fill"):
                item["fill"] = True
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
    if not isinstance(payload, str) or not payload or len(payload) > CONFIG_MAX_PAYLOAD:
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("v") != MESSAGES_PROTOCOL_VERSION:
        return None
    op = data.get("op")
    if op == "config":
        rules = data.get("rules", 0)
        if isinstance(data.get("ha"), bool) and _is_int(rules) and 0 <= rules <= MAX_RULES:
            return {"op": "config", "ha": data["ha"], "rules": rules}
        return None
    if op == "rule":
        rule = clean_rule(data)
        return None if rule is None else {"op": "rule", "rule": rule}
    if len(payload) > REQUEST_MAX_PAYLOAD:
        return None
    if op == "clear":
        return {"op": "clear"}
    if op == "dismiss" and valid_message_id(data.get("id")):
        return {"op": "dismiss", "id": data["id"]}
    return None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def valid_entity_id(value: Any) -> bool:
    return (isinstance(value, str) and len(value) <= MAX_ENTITY_CHARS
            and _ENTITY_ID.match(value) is not None)


def clean_rule(data: Any) -> dict[str, Any] | None:
    """One rule of the panel's Web Admin page; None when it is not one."""
    if not isinstance(data, dict):
        return None
    index = data.get("n")
    when = data.get("when")
    value = data.get("value")
    delay = data.get("for", 0)
    if not _is_int(index) or not 0 <= index < MAX_RULES:
        return None
    if not valid_entity_id(data.get("entity")) or when not in RULE_CONDITIONS:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_RULE_VALUE_CHARS:
        return None
    value = value.strip()
    if when in ("above", "below") and _number(value) is None:
        return None
    if not _is_int(delay) or not 0 <= delay <= MAX_RULE_DELAY_S:
        return None
    text = clean_text(data.get("text"))
    if not text:
        return None
    return {"n": index, "entity": data["entity"], "when": when, "value": value,
            "for": delay, "text": text, "icon": clean_icon(data.get("icon")),
            "color": clean_color(data.get("color")), "quiet": data.get("quiet") is True,
            "fill": data.get("fill") is True}


def _number(value: Any) -> float | None:
    try:
        number = float(str(value).strip().replace(",", "."))
    except ValueError:
        return None
    return number if number == number and abs(number) != float("inf") else None


def rule_matches(rule: dict[str, Any], state: Any) -> bool:
    """True while the entity's state meets the rule; never for a state that
    is missing, unknown or unavailable."""
    if not isinstance(state, str) or state in ("", "unknown", "unavailable"):
        return False
    when = rule["when"]
    if when in ("above", "below"):
        number = _number(state)
        limit = _number(rule["value"])
        if number is None or limit is None:
            return False
        return number > limit if when == "above" else number < limit
    same = state.strip().casefold() == rule["value"].casefold()
    return same if when == "is" else not same


def rule_message_id(index: int) -> str:
    return f"rule_{index}"


def ha_message_id(notification_id: Any) -> str:
    """A message id for one of Home Assistant's notifications, whose own ids
    may hold any character."""
    digest = hashlib.sha1(str(notification_id).encode("utf-8")).hexdigest()
    return f"ha_{digest[:20]}"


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
