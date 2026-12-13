"""The panel's built-in chimes as WAV files, for media players.

A panel's sounds may play on Home Assistant media players (the firmware's Web
Admin page "Audio", sound_targets.py). The panel generates its chimes while
they play (firmware src/audio/timer_chime.h); a media player needs a file, so
this module renders the same chimes the same way: each chime is a short note
table, every note sums a few sine partials with a 6 ms attack, an exponential
decay and a 25 ms release, read from a 256-entry sine table with linear
interpolation, scaled by the chime's level. The tables below must stay equal
to timer_chime.h (ids, notes, tones, levels); the tests compare them.

Pure Python, no Home Assistant imports.
"""

from __future__ import annotations

import io
import math
import struct
import wave
from functools import lru_cache

SAMPLE_RATE = 22050
ATTACK_MS = 6.0
RELEASE_MS = 25.0
# The ring pattern: a chime, this gap, the chime again.
REPEAT_GAP_MS = 250
MAX_REPEATS = 4
# Silence before a chime on a media player: Sonos ramps from its own volume
# to the announcement's level once the clip starts, so a chime without it
# began quiet and grew louder while it played (user 2026-12-12, speaker at
# 8 %, message sound at 50 %). The ramp ends in this silence; a whole second
# lowered the music noticeably before the chime came (user 2026-12-12).
LEAD_MS = 500

# Tones: (partials as (ratio, weight), decay_ms; 0 = no decay).
_PURE = (((1.0, 1.0), (2.0, 0.12)), 380)
_BEEP = (((1.0, 1.0), (2.0, 0.08)), 250)
_SOFT_BELL = (((1.0, 1.0), (2.76, 0.25), (5.4, 0.08)), 700)
_MARIMBA = (((1.0, 1.0), (4.0, 0.1)), 220)
_BELL = (((1.0, 1.0), (2.0, 0.35), (3.0, 0.12)), 420)
_WAKE_TWO = (((1.0, 1.0), (2.0, 0.1)), 160)
_WAKE_PING = (((1.0, 1.0), (2.0, 0.2), (3.0, 0.06)), 120)
_WAKE_THREE = (((1.0, 1.0), (2.0, 0.1)), 120)

# Chimes in the order of their stable ids (timer_chime.h): the timer and
# message sounds (voice_timer sound ids 0..4), then the wake word's short
# sounds (5..7, user 2026-12-13): (id, tone, notes as (hz, start_ms,
# length_ms, gain), level).
CHIMES = (
    ("rising_three", _PURE,
     ((1046.5, 0, 500, 0.8), (1318.5, 180, 500, 0.8), (1568.0, 360, 900, 0.85)), 0.333),
    ("kitchen_beep", _BEEP,
     ((1046.5, 0, 130, 0.55), (1046.5, 210, 130, 0.55), (1046.5, 420, 130, 0.55),
      (1046.5, 630, 130, 0.55)), 0.97),
    ("soft_bell", _SOFT_BELL, ((880.0, 0, 1800, 0.9),), 0.565),
    ("marimba", _MARIMBA,
     ((523.3, 0, 350, 0.9), (659.3, 120, 350, 0.9), (784.0, 240, 350, 0.9),
      (1046.5, 360, 600, 0.9)), 0.335),
    ("westminster", _BELL,
     ((659.3, 0, 600, 0.85), (523.3, 450, 600, 0.85), (587.3, 900, 600, 0.85),
      (392.0, 1350, 1200, 0.9)), 0.552),
    ("wake_two", _WAKE_TWO, ((784.0, 0, 120, 0.85), (1174.7, 95, 190, 0.9)), 0.465),
    ("wake_ping", _WAKE_PING, ((1318.5, 0, 260, 0.9),), 0.709),
    ("wake_three", _WAKE_THREE,
     ((1046.5, 0, 90, 0.8), (1318.5, 70, 90, 0.8), (1568.0, 140, 170, 0.85)), 0.556),
)
CHIME_COUNT = len(CHIMES)

_SINE = [math.sin(6.28318530718 * i / 256.0) for i in range(257)]


def _sine(phase: float) -> float:
    x = phase * 256.0
    i = int(x)
    if i < 0:
        i = 0
    if i > 255:
        i = 255
    return _SINE[i] + (_SINE[i + 1] - _SINE[i]) * (x - i)


def _frames(ms: float, rate: int) -> int:
    return int(rate * ms / 1000.0 + 0.5)


def length_ms(chime: int) -> int:
    """One chime's length in ms (its last note's end); 0 for an unknown id."""
    if not 0 <= chime < CHIME_COUNT:
        return 0
    return max(start + length for _, start, length, _ in CHIMES[chime][2])


def render(chime: int, repeats: int = 1, rate: int = SAMPLE_RATE) -> list[int]:
    """The chime's 16-bit mono samples, `repeats` times with the ring gap."""
    if not 0 <= chime < CHIME_COUNT or not 1 <= repeats <= MAX_REPEATS:
        raise ValueError("invalid chime")
    _, (partials, decay_ms), notes, level = CHIMES[chime]
    chime_frames = _frames(length_ms(chime), rate)
    gap_frames = _frames(REPEAT_GAP_MS, rate)
    attack = max(1, _frames(ATTACK_MS, rate))
    release = max(1, _frames(RELEASE_MS, rate))
    norm_total = sum(weight for _, weight in partials)
    norm = 1.0 / norm_total if norm_total > 0 else 1.0
    decay_step = math.exp(-1000.0 / (rate * decay_ms)) if decay_ms > 0 else 1.0
    out: list[int] = []
    for repeat in range(repeats):
        voices = []
        for hz, start_ms, note_ms, gain in notes:
            voices.append({
                "start": _frames(start_ms, rate), "count": _frames(note_ms, rate), "gain": gain,
                "env": 1.0, "phase": [0.0] * len(partials),
                "step": [hz * ratio / rate for ratio, _ in partials],
            })
        for frame in range(chime_frames):
            mix = 0.0
            for voice in voices:
                start = voice["start"]
                count = voice["count"]
                if frame < start or frame >= start + count:
                    continue
                k = frame - start
                env = voice["env"]
                if k < attack:
                    env *= k / attack
                if k + release > count:
                    env *= (count - k) / release
                voice["env"] *= decay_step
                s = 0.0
                phases = voice["phase"]
                steps = voice["step"]
                for p, (_, weight) in enumerate(partials):
                    if steps[p] >= 0.5:  # above the Nyquist limit
                        continue
                    s += _sine(phases[p]) * weight
                    phases[p] += steps[p]
                    if phases[p] >= 1.0:
                        phases[p] -= 1.0
                mix += s * norm * env * voice["gain"]
            value = max(-1.0, min(1.0, mix * level))
            out.append(int(round(value * 32767.0)))
        if repeat + 1 < repeats:
            out.extend([0] * gap_frames)
    return out


@lru_cache(maxsize=CHIME_COUNT * MAX_REPEATS)
def chime_wav(chime: int, repeats: int = 1) -> bytes:
    """The chime as a WAV file (16-bit PCM, mono, 22.05 kHz), after LEAD_MS
    of silence."""
    samples = [0] * _frames(LEAD_MS, SAMPLE_RATE) + render(chime, repeats)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buffer.getvalue()


def wav_seconds(chime: int, repeats: int = 1) -> float:
    """How long the file plays, its silence included."""
    return (LEAD_MS + length_ms(chime) * repeats + REPEAT_GAP_MS * (repeats - 1)) / 1000.0
