"""The speakers a panel's sounds play on.

The panel's Web Admin page "Audio" (firmware src/audio/audio_out.h) lists
them: the panel's own speaker and up to four Home Assistant media players,
each with its volume. Every sound goes there: Assist's spoken answers (the
satellite reads the list, assist_satellite.py), the timer alarm and the
message sound (the panel asks for a chime), the page's Listen button.

MQTT contract (base = the panel base topic, firmware
src/audio/audio_out_contract.h):

  {base}/stat/sound   panel -> Bridge, QoS 0, not retained:
      {"v":1,"op":"speakers","panel":true,"duck":30,
       "speakers":[{"entity":"media_player.living_room","volume":40}]}
          on every connect and after every change. "panel":false: Assist's
          answers no longer play on the panel itself. "duck" (optional,
          100 without it): while Assist listens and answers, the speakers of
          the list that play music go to this percent of their volume and
          back to it afterwards.
      {"v":1,"op":"chime","chime":3,"repeats":2,"volume":75}
          a built-in chime (chime_audio.py id) `repeats` times on every
          media player of the list, at the speaker's volume times "volume"
          percent. The panel plays its own part itself. A timer adds
          "boost":150 (100..200, user 2026-12-13): louder than the other
          sounds, at most the speaker's full volume.
      {"v":1,"op":"test","entity":"media_player.living_room","volume":40}
          the Listen button: the test chime once on this media player.

A panel that never sent its list (firmware before the Audio page) keeps the
old way: answers on the panel, no media player.

Pure: no Home Assistant imports. The caller checks that the panel may use a
media player (the panel's Web Admin password, else a released one) and plays.
"""

from __future__ import annotations

import io
import json
import re
import wave
from urllib.parse import quote
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Optional

SOUND_LEAF = "sound"
PROTOCOL_VERSION = 1
MAX_SPEAKERS = 4
MAX_REPEATS = 4
# A timer chime's boost on the speakers' volume (firmware audio_out
# kNoBoost..kMaxBoost).
MIN_BOOST = 100
MAX_BOOST = 200
MAX_PAYLOAD_BYTES = 1024
# The Listen button's sound: marimba (firmware audio_out::kTestChime).
TEST_CHIME = 3
# The built-in chimes (chime_audio.py): timer and message sounds, then the
# wake word's short sounds.
CHIME_COUNT = 8
# Requests a panel may send in a window: a ringing timer asks about every
# few seconds, Listen when tapped. More is dropped.
LIMIT_COUNT = 8
LIMIT_WINDOW_S = 10.0
_ENTITY = re.compile(r"media_player\.[a-z0-9_]{1,80}\Z")


def sound_status_topic(base: str) -> str:
    return f"{base}/stat/{SOUND_LEAF}"


def valid_entity(entity: Any) -> bool:
    return isinstance(entity, str) and _ENTITY.match(entity) is not None


@dataclass(frozen=True)
class Speaker:
    entity: str
    volume: int  # percent
    # The Audio page's switches (user 2026-12-12; the fourth 2026-12-13):
    # message and timer sounds, Assist's answers, lowering while those play
    # or Assist listens, and the wake word's sound. A panel without them
    # sends none: on; without the wake switch it follows Assist.
    notify: bool = True
    assist: bool = True
    lower: bool = True
    wake: bool = True


@dataclass
class SoundTargets:
    """What the panel's last "speakers" request said."""

    # The panel's own speaker plays the message and timer sounds.
    panel: bool = True
    speakers: tuple[Speaker, ...] = ()
    # The panel sent a list (firmware with the Audio page).
    announced: bool = False
    # Percent of their volume the lowering speakers play music at while a
    # sound plays or Assist runs.
    duck: int = 100
    # The panel's own speaker plays Assist's answers; its own music is
    # lowered too; it plays the wake word's sound (the panel plays that
    # itself, this is the panel's choice as it sent it).
    panel_assist: bool = True
    panel_lower: bool = False
    panel_wake: bool = True

    def with_role(self, role: str) -> tuple[Speaker, ...]:
        """The media players with this switch on (notify, assist, lower,
        wake)."""
        return tuple(speaker for speaker in self.speakers if getattr(speaker, role))

    def volume_of(self, entity: str) -> Optional[int]:
        for speaker in self.speakers:
            if speaker.entity == entity:
                return speaker.volume
        return None

    def released(self, may_play: Callable[[str], bool]) -> tuple["SoundTargets", list[str]]:
        """The list with only the speakers the panel may play on, everything
        else as the panel sent it (its own speaker, the music's percent while
        Assist runs), and the refused entities."""
        allowed = tuple(speaker for speaker in self.speakers if may_play(speaker.entity))
        refused = [speaker.entity for speaker in self.speakers if speaker not in allowed]
        return replace(self, speakers=allowed), refused


# Which speakers a chime plays on: the message and timer sounds, or the
# wake word's sound ("assist" on the wire since 0.9.11b9; its own switch
# since the fourth one, user 2026-12-13).
CHIME_ROLES = ("notify", "assist")
CHIME_SWITCH = {"notify": "notify", "assist": "wake"}


def _roles(item: Mapping[str, Any], prefix: str, default: bool) -> Optional[tuple[bool, bool, bool, bool]]:
    """(notify, assist, lower, wake) from `prefix`notify/assist/lower/wake; a
    missing one is `default`, a missing wake follows assist (firmware with
    three switches), anything but a boolean makes it invalid."""
    out = []
    for role in ("notify", "assist", "lower"):
        value = item.get(prefix + role, default)
        if type(value) is not bool:
            return None
        out.append(value)
    wake = item.get(prefix + "wake", out[1])
    if type(wake) is not bool:
        return None
    return out[0], out[1], out[2], wake


def _percent(value: Any) -> Optional[int]:
    if type(value) is not int or not 0 <= value <= 100:
        return None
    return value


def parse_request(payload: Any) -> Optional[dict[str, Any]]:
    """A valid request as a dict, else None."""
    if isinstance(payload, (bytes, bytearray)):
        if len(payload) > MAX_PAYLOAD_BYTES:
            return None
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(payload, str):
        if len(payload) > MAX_PAYLOAD_BYTES:
            return None
        try:
            payload = json.loads(payload)
        except ValueError:
            return None
    if not isinstance(payload, dict) or payload.get("v") != PROTOCOL_VERSION:
        return None
    op = payload.get("op")
    if op == "speakers":
        panel = payload.get("panel")
        speakers = payload.get("speakers")
        if type(panel) is not bool or not isinstance(speakers, list) or len(speakers) > MAX_SPEAKERS:
            return None
        parsed: list[Speaker] = []
        for item in speakers:
            if not isinstance(item, dict):
                return None
            entity = item.get("entity")
            volume = _percent(item.get("volume"))
            roles = _roles(item, "", True)
            if (not valid_entity(entity) or volume is None or roles is None
                    or any(s.entity == entity for s in parsed)):
                return None
            parsed.append(Speaker(entity, volume, *roles))
        duck = payload.get("duck", 100)
        if _percent(duck) is None:
            return None
        # Firmware without the switches sends "panel" alone: the panel then
        # answers too and its music is not lowered.
        own = _roles(payload, "panel_", panel)
        if own is None:
            return None
        notify, assist, lower, wake = own
        if "panel_lower" not in payload:
            lower = False
        return {"op": op, "targets": SoundTargets(notify, tuple(parsed), True, duck, assist, lower, wake)}
    if op == "chime":
        chime = payload.get("chime")
        repeats = payload.get("repeats")
        volume = _percent(payload.get("volume"))
        role = payload.get("role", "notify")
        boost = payload.get("boost", MIN_BOOST)
        if (type(chime) is not int or not 0 <= chime < CHIME_COUNT or type(repeats) is not int
                or not 1 <= repeats <= MAX_REPEATS or volume is None or role not in CHIME_ROLES
                or type(boost) is not int or not MIN_BOOST <= boost <= MAX_BOOST):
            return None
        return {"op": op, "chime": chime, "repeats": repeats, "volume": volume, "role": role, "boost": boost}
    if op == "duck_test":
        return {"op": op}
    if op == "test":
        entity = payload.get("entity")
        volume = _percent(payload.get("volume"))
        if not valid_entity(entity) or volume is None:
            return None
        return {"op": op, "entity": entity, "volume": volume}
    return None


def speakers_store_data(payload: Any) -> Optional[dict[str, str]]:
    """What Tab5Bridge keeps of a "speakers" request: its text, checked like
    on arrival; None for anything else."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(payload, str):
        return None
    request = parse_request(payload)
    if request is None or request["op"] != "speakers":
        return None
    return {"request": payload}


def stored_speakers(data: Any) -> Optional[SoundTargets]:
    """The panel's last speaker list from what Tab5Bridge kept, as the panel
    sent it (the release check comes after); None without a valid one.

    After a restart of Home Assistant the panel can connect and send its list
    before its entry listens, and the list would be lost until the next
    change on the Audio page (user 2026-12-13).
    """
    if not isinstance(data, Mapping):
        return None
    request = parse_request(data.get("request"))
    if request is None or request["op"] != "speakers":
        return None
    return request["targets"]


def chime_level(speaker_volume: int, sound_volume: int, boost: int = MIN_BOOST) -> int:
    """A chime's level on a media player in percent: the speaker's volume
    times the sound's own (the message or timer volume) times a timer's
    boost, at most full volume."""
    boost = max(MIN_BOOST, min(MAX_BOOST, boost))
    level = max(0, min(100, speaker_volume)) * max(0, min(100, sound_volume)) * boost / 10000.0
    return min(100, round(level))


def speaker_level(speaker_volume: int) -> int:
    """An answer's or the test's level on a media player in percent."""
    return max(0, min(100, int(speaker_volume)))


def play_media_data(entity: str, url: str, level: int, announce: bool,
                    platform: str = "sonos") -> dict[str, Any]:
    """media_player.play_media service data for one sound. "announce" plays
    it over what is playing: the player lowers its music and restores it to
    the same level afterwards. The announcement's own level goes where the
    player's integration takes it: Sonos "extra.volume" in percent (its
    docs' `volume: 20`), Squeezebox "extra.announce_volume" 0..1; others play
    it at their own volume. The player's own volume is never changed."""
    data: dict[str, Any] = {
        "entity_id": entity,
        "media_content_id": url,
        "media_content_type": "music",
    }
    if announce:
        data["announce"] = True
        if platform == "sonos":
            data["extra"] = {"volume": level}
        elif platform == "squeezebox":
            data["extra"] = {"announce_volume": round(level / 100.0, 2)}
    return data


def play_call(platform: str, entity: str, url: str, level: int, announce: bool) -> tuple[str, str, dict[str, Any]]:
    """The service for one sound on a media player of this integration:
    Music Assistant's own announcement (it pauses and resumes the music and
    takes "announce_volume" in percent), else media_player.play_media."""
    if platform == "music_assistant":
        return "music_assistant", "play_announcement", {
            "entity_id": entity, "url": url, "announce_volume": level}
    return "media_player", "play_media", play_media_data(entity, url, level, announce, platform)


@dataclass
class RequestLimiter:
    """At most LIMIT_COUNT requests per LIMIT_WINDOW_S seconds."""

    count: int = LIMIT_COUNT
    window_s: float = LIMIT_WINDOW_S
    _times: list[float] = field(default_factory=list)

    def allow(self, now: float) -> bool:
        self._times = [t for t in self._times if now - t < self.window_s]
        if len(self._times) >= self.count:
            return False
        self._times.append(now)
        return True


def chime_name(chime: int, repeats: int) -> str:
    """The file name the Bridge serves a chime under."""
    return f"chime-{chime}-{repeats}.wav"


# Where the Bridge serves the files (sound_view.py).
API_ROOT = "/api/tab5_lvgl"


def chime_path(chime: int, repeats: int) -> str:
    return f"{API_ROOT}/chime/{chime_name(chime, repeats)}"


def own_sound_path(name: str) -> str:
    """One of the user's own timer sounds (voice_timers.py)."""
    return f"{API_ROOT}/sound/{quote(name)}"


_CHIME_NAME = re.compile(r"chime-([0-9])-([0-9])\.wav\Z")


def parse_chime_name(name: str) -> Optional[tuple[int, int]]:
    match = _CHIME_NAME.match(name or "")
    if not match:
        return None
    chime, repeats = int(match.group(1)), int(match.group(2))
    if not 0 <= chime < CHIME_COUNT or not 1 <= repeats <= MAX_REPEATS:
        return None
    return chime, repeats


# Without a length: a spoken answer of this many seconds.
DEFAULT_ANSWER_SECONDS = 6.0
MAX_ANSWER_SECONDS = 120.0


def audio_seconds(extension: str, data: bytes) -> float:
    """How long a spoken answer plays (blocking): from a WAV header, else
    mutagen (Home Assistant's TTS requirement), else a 128 kbit/s guess."""
    seconds = 0.0
    if (extension or "").lower().lstrip(".") == "wav":
        try:
            with wave.open(io.BytesIO(data), "rb") as wav:
                seconds = wav.getnframes() / float(wav.getframerate() or 1)
        except (wave.Error, EOFError):
            seconds = 0.0
    if seconds <= 0.0:
        try:
            import mutagen  # noqa: PLC0415 - present where Home Assistant runs
            info = getattr(mutagen.File(io.BytesIO(data)), "info", None)
            seconds = float(getattr(info, "length", 0.0) or 0.0)
        except Exception:  # noqa: BLE001 - any unreadable file falls back
            seconds = 0.0
    if seconds <= 0.0:
        seconds = len(data or b"") / 16000.0 if data else DEFAULT_ANSWER_SECONDS
    return max(0.5, min(MAX_ANSWER_SECONDS, seconds))


# Assist's music ducking (sound_targets "duck"): a lowered volume within this
# of the one set counts as untouched, so the restore never overrides a
# volume somebody changed meanwhile.
DUCK_TOLERANCE = 0.02
# A run that never ends restores the music after this.
DUCK_MAX_S = 90.0


def duck_volume(state: Optional[str], volume: Any, duck: int) -> Optional[tuple[float, float]]:
    """(saved, lowered) for a speaker that plays music, else None: only a
    playing player with a known volume is lowered, and only when it gets
    quieter."""
    if state != "playing" or isinstance(volume, bool) or not isinstance(volume, (int, float)):
        return None
    if not 0 <= duck < 100 or not 0.0 < float(volume) <= 1.0:
        return None
    lowered = round(float(volume) * duck / 100.0, 3)
    if lowered >= float(volume):
        return None
    return float(volume), lowered


def restore_due(current: Any, lowered: float) -> bool:
    """The speaker still plays at the lowered volume: put it back."""
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        return False
    return abs(float(current) - lowered) <= DUCK_TOLERANCE
