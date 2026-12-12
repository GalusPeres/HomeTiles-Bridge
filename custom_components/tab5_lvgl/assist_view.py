"""What the panel's Assist card shows (firmware src/ui/assist/assist_card.h).

The card opens on the panel by itself as soon as its microphone records for
Assist; the Bridge adds what only Home Assistant knows: the pipeline's name,
what speech-to-text heard, the answer's text, and when the run is over.

MQTT contract, {base}/cmnd/assist, Bridge -> panel, QoS 0, not retained;
sealed on the encrypted command channel (data name "assist") once paired:
  {"v":1,"op":"view","state":"run","pipeline":"Home Assistant"}
      a run started; "pipeline" is the chosen assistant's name.
  {"v":1,"op":"view","state":"heard","text":"Set a timer for five minutes"}
      what speech-to-text heard.
  {"v":1,"op":"view","state":"answer","text":"Timer set for 5 minutes."}
      the answer's text, shown while it is spoken.
  {"v":1,"op":"view","state":"end"}
      the run ended and its answer was spoken: the card closes.

Pure: no Home Assistant imports.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

VIEW_PROTOCOL_VERSION = 1
VIEW_STATES = ("run", "heard", "answer", "end")
# The card shows a line of what was heard and two of the answer; longer text
# is cut at a word with an ellipsis (firmware kMaxViewTextBytes 400).
MAX_TEXT_CHARS = 240
MAX_PIPELINE_CHARS = 48


def clip(text: Any, limit: int) -> str:
    """One line of plain text, at most `limit` characters, cut at a word."""
    if not isinstance(text, str):
        return ""
    plain = " ".join(text.split())
    if len(plain) <= limit:
        return plain
    cut = plain[:limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,.;:") + "…"


def build_view_command(state: str, text: Optional[str] = None, pipeline: Optional[str] = None) -> str:
    if state not in VIEW_STATES:
        raise ValueError("invalid view state")
    payload: dict[str, Any] = {"v": VIEW_PROTOCOL_VERSION, "op": "view", "state": state}
    if state == "run" and pipeline:
        name = clip(pipeline, MAX_PIPELINE_CHARS)
        if name:
            payload["pipeline"] = name
    if state in ("heard", "answer"):
        payload["text"] = clip(text, MAX_TEXT_CHARS)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def heard_text(data: Optional[Mapping[str, Any]]) -> str:
    """STT_END: {"stt_output": {"text": ...}}."""
    output = (data or {}).get("stt_output") or {}
    return clip(output.get("text") if isinstance(output, Mapping) else None, MAX_TEXT_CHARS)


def answer_text(data: Optional[Mapping[str, Any]]) -> str:
    """INTENT_END: the response's plain speech."""
    try:
        speech = data["intent_output"]["response"]["speech"]  # type: ignore[index]
        plain = speech.get("plain") or {}
        return clip(plain.get("speech"), MAX_TEXT_CHARS)
    except (KeyError, TypeError, AttributeError):
        return ""
