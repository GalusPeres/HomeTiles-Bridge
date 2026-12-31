"""Short-lived JPEG-frame video streams for the HomeTiles camera popup."""

from __future__ import annotations

import asyncio
from io import BytesIO
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field, replace
import logging
import os
import re
import secrets
import socket
import struct
import time
from typing import Any, Awaitable, Callable, Final, NamedTuple

from types import SimpleNamespace

from homeassistant.components.camera import async_get_image, async_get_stream_source
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.core import HomeAssistant

from .audio_stream import AUDIO_STREAM_REQUEST_PREFIX, AudioStreamManager
from .local_camera_stream import (
  LIVE_FRAME_WAIT_S,
  STREAM_FPS as LIVE_STREAM_FPS,
  LocalCameraUploadRegistry,
  is_upload_handshake,
)
from .listen_ports import ports_to_try
from .server_close import async_close_server

_LOGGER = logging.getLogger(__name__)

CAMERA_STREAM_TCP_PORT_FIRST: Final = 8124
CAMERA_STREAM_TCP_PORT_LAST: Final = 8131
CAMERA_STREAM_WIDTH: Final = 752
CAMERA_STREAM_HEIGHT: Final = 424
# Rate for a request without "fps" (firmware before 30 FPS asked for 24).
CAMERA_STREAM_FPS: Final = 24
# Highest rate a panel may ask for. Frames are thinned to the requested rate
# before scaling, so 30 costs the Bridge little; firmware since b134 asks for
# 30 and falls back to 24 when an older Bridge rejects it.
CAMERA_STREAM_MAX_FPS: Final = 30
CAMERA_STREAM_MIN_WIDTH: Final = 320
CAMERA_STREAM_MIN_HEIGHT: Final = 180
CAMERA_STREAM_MAX_PIXELS: Final = CAMERA_STREAM_WIDTH * CAMERA_STREAM_HEIGHT
# Full screen (#65): frames in the panel's own framebuffer size and
# orientation, which its JPEG decoder writes straight into the framebuffer.
# Both sides a multiple of 16 so a 4:2:0 frame decodes to exactly that size.
CAMERA_FULL_MIN_SIDE: Final = 320
CAMERA_FULL_MAX_SIDE: Final = 1280
CAMERA_FULL_MAX_PIXELS: Final = 1280 * 800
CAMERA_VIEWS: Final = ("popup", "full")
# contain: the whole picture with black bars to exactly width x height (the
# P4 decodes straight into its framebuffer); inside: the whole picture only,
# within width x height, the panel draws the black around it (the ESP32-S3
# decodes in software, and the bars were almost half of a 480 x 480 frame).
CAMERA_FULL_FITS: Final = ("contain", "cover", "inside")
# Chunks that may travel before the oldest is acknowledged. A panel asks for
# more than one (full screen, #65: one chunk held the V2 at 9.4 Mbit/s, two
# at 11.9 Mbit/s); every other stream keeps one, the protection of the P4's
# network memory it was built with.
CAMERA_STREAM_MAX_WINDOW: Final = 4
# A shared pipeline keeps running this long after its last panel left, so a
# panel switching between the popup and the full screen (or opening the
# camera again) joins a running FFmpeg instead of waiting for a new one and
# the camera's first frame (about a second).
CAMERA_PIPELINE_LINGER_SECONDS: Final = 30.0
# A panel that joins a running pipeline gets its newest frame at once, unless
# the source paused for longer than this.
CAMERA_JOIN_FRAME_MAX_AGE_SECONDS: Final = 0.5
# Clockwise turn -> FFmpeg filters (transpose=1 is 90 clockwise).
CAMERA_TURN_FILTERS: Final = {
  0: (),
  90: ("transpose=1",),
  180: ("hflip", "vflip"),
  270: ("transpose=2",),
}
# Still-image cameras are fetched back to back with one request in flight,
# never faster than this rate and never faster than the camera answers.
CAMERA_STILL_MAX_FPS: Final = 10
# While the next still image (or live frame) is pending, the previous frame is
# written again at this interval so FFmpeg keeps emitting output.
CAMERA_STILL_REPEAT_SECONDS: Final = 0.5
# After a failed still image the next request waits at least this long, so the
# failure limit still spans several seconds for a camera that fails fast.
CAMERA_STILL_RETRY_SECONDS: Final = 0.5
# A camera with a history looks this often for the frame its panel picked.
CAMERA_PICK_POLL_SECONDS: Final = 0.02
# A history sends a picture only when it changed: FFmpeg's output holds each frame
# back and the feeder writes it twice, so every step of Play came out as two or three
# JPEGs, the old one first. Unchanged, one now and then: a panel that could not show
# a frame right then (its presentation may skip one) gets it again soon.
CAMERA_HISTORY_KEEPALIVE_SECONDS: Final = 2.0
# A history's new frame is written twice, so FFmpeg holds nothing back: repeats are
# only needed for that second chance.
CAMERA_HISTORY_REPEAT_SECONDS: Final = 1.0
# How often a camera is still asked while a frame of its history is shown.
CAMERA_PICKED_REFRESH_SECONDS: Final = 30.0
# A still camera's own shape within the panel's box (async_create_session).
CAMERA_BOX_MAX_HEIGHT: Final = 720
CAMERA_BOX_MIN_HEIGHT: Final = 60
# FFmpeg's MJPEG scale is inverse: a larger value produces smaller frames.
# Direct streams must stay below roughly five acknowledged 8 KiB blocks at
# 24 FPS; still-image cameras retain the previous higher JPEG quality.
CAMERA_STREAM_JPEG_QUALITY: Final = 11
CAMERA_STILL_JPEG_QUALITY: Final = 7
# A panel may name its own JPEG quality in this FFmpeg range (2 best, 31
# smallest): the ESP32-S3 decodes few small frames and is far from its network
# limit, where 11 looked blocky (7 KB frames, b328). Without it the two
# values above apply.
CAMERA_JPEG_QUALITY_MIN: Final = 2
CAMERA_JPEG_QUALITY_MAX: Final = 31


class HeldPictures(NamedTuple):
  """A video's pictures, compressed by what is in them (held_pictures): each at
  `quality`, and more, down to `worst`, where they would be larger than
  `max_bytes` on average."""

  quality: int
  max_bytes: int
  worst: int


# One quality for all made calm pictures coarser than they had to be and those
# with much in them so large that they came late. Measured with FFmpeg 8.1, a
# calm and a moving scene in KB, all at 11: 752x424 15 and 38, 1280x720 31 and
# 85. A P4 shows 30 pictures a second up to about 55 KB each, 25 at 70 KB and 19
# at 84 KB (user log 2026-12-25).
CAMERA_HELD_POPUP: Final = HeldPictures(8, 40 * 1024, 18)
CAMERA_HELD_FULL: Final = HeldPictures(9, 54 * 1024, 20)
# The ESP32-S3 decodes in software: 15 pictures a second at 8 KB, 12 at 12 KB.
# Below that a moving picture gets visibly blocky.
CAMERA_HELD_SOFTWARE: Final = HeldPictures(11, 12 * 1024, 20)
# That is for 480x270. An 800x480 or 1024x600 panel shows its full screen in its
# own size since v0.9.14, 2.8 and 4.6 times as many pixels: at most twice as much
# for them, a KB costs it a millisecond of decoding beside 70 to 110 for the pixels.
CAMERA_HELD_SOFTWARE_PIXELS: Final = 480 * 270
CAMERA_HELD_SOFTWARE_MOST: Final = 2.0
# FFmpeg's own rate control does it, with every picture compressed once as
# before: 3.0 instead of 2.4 ms for a full screen here. (v0.9.12b3 had every
# picture that was too large compressed again and again, up to 31 ms; a
# Home Assistant in a VM fell behind.) It counts in pictures but is told bits a second,
# by the frame rate it believes the source to have. For a camera that says none
# this is a guess, 25 or 50 or 90000, which differs by version, so the Bridge
# learns it from what FFmpeg reports about its output; a camera's first stream
# runs at one quality as before. The most it takes a second:
CAMERA_HELD_MAX_BITS: Final = 2_000_000_000
# So many pictures in a row at `worst` though they are small: the rate was wrong.
CAMERA_HELD_WRONG_RATE_FRAMES: Final = 30
# Kept over a restart of Home Assistant: until v0.9.14b17 each camera's first
# video after one ran without any limit, 17 KB a picture on an ESP32-S3 that shows
# 18 of them a second and 24 of 10 KB (user log 2026-12-31).
CAMERA_RATES_STORE_KEY: Final = "tab5_lvgl.camera_rates"
CAMERA_RATES_SAVE_DELAY_S: Final = 10
CAMERA_RATES_MAX: Final = 200
# "Stream #0:0: Video: mjpeg, ..., q=2-31, 200 kb/s, 25 fps, 25 tbn"
CAMERA_OUTPUT_RATE: Final = re.compile(r"Stream #\d+:\d+.*Video: mjpeg.*?[ ,]([\d.]+)(k?) fps\b")
CAMERA_SESSION_TTL_SECONDS: Final = 30.0
CAMERA_IMAGE_FAILURE_LIMIT: Final = 10
# A Camera tile whose popup and full screen show a picture every so many
# seconds in place of the video (HomeTiles #215): the tile's own bounds
# (images.py), and how soon a picture that did not come is tried again.
CAMERA_STILL_EVERY_MIN_S: Final = 3
CAMERA_STILL_EVERY_MAX_S: Final = 60
CAMERA_STILL_EVERY_RETRY_S: Final = 10
# After a popup stream the camera's panel ended: the "stopped" notice follows
# the TCP close, so the popup does not end on a connection error.
CAMERA_PANEL_END_STATUS_DELAY_S: Final = 0.5
CAMERA_MAX_JPEG_BYTES: Final = 256 * 1024
CAMERA_STREAM_TRANSPORT: Final = "tcp-ack-v1"
CAMERA_STREAM_FRAMING: Final = "ack-jpeg-v1"
CAMERA_BRIDGE_PROTOCOL_VERSION: Final = 1
CAMERA_STREAM_CHUNK_BYTES: Final = 8 * 1024
# Chunk sizes a panel may ask for (b320: 32 KB with two in flight; one 8 KB
# chunk at a time held a Guition V2 at 12 Mbit/s of the 28 it receives).
CAMERA_STREAM_CHUNK_SIZES: Final = (8 * 1024, 16 * 1024, 32 * 1024)
CAMERA_STREAM_HANDSHAKE_TIMEOUT_SECONDS: Final = 5.0
# A panel that acknowledges nothing for this long is gone, the same limit as
# the direct link's (link_protocol.IDLE_TIMEOUT_S). Wi-Fi stalls of several
# seconds happen: with 5 s the Bridge closed the stream during such a stall
# and the popup ended for good (#116).
CAMERA_STREAM_ACK_TIMEOUT_SECONDS: Final = 45.0
CAMERA_STREAM_DIAGNOSTIC_INTERVAL_SECONDS: Final = 5.0
# A direct stream is decoded on this many threads, next to the one thread
# that scales and encodes. A 1440p60 stream ran at 0.9x real time in a Home
# Assistant VM with everything on one thread. Frame threading delays the
# output by (threads - 1) source frames.
CAMERA_STREAM_DECODE_THREADS: Final = 4
# FFmpeg that falls this far behind a live stream is restarted at the live
# position. Otherwise the delay keeps growing until the stream server drops
# data for the slow reader, which smears the H.264 picture.
CAMERA_STREAM_MAX_LAG_SECONDS: Final = 1.0
# Keys of FFmpeg's -progress blocks on stderr (plus stream_<i>_<j>_q).
CAMERA_FFMPEG_PROGRESS_KEYS: Final = frozenset({
  "frame", "fps", "bitrate", "total_size", "out_time_us", "out_time_ms",
  "out_time", "dup_frames", "drop_frames", "speed", "progress",
})
CAMERA_STREAM_REQUEST_PREFIX: Final = "HTCAM/1 "
CAMERA_STREAM_HELLO_MAGIC: Final = b"HTC1"
CAMERA_STREAM_FRAME_MAGIC: Final = b"HTF1"
CAMERA_STREAM_ACK_MAGIC: Final = b"HTA1"
CAMERA_STREAM_MESSAGE_FRAME: Final = 1
CAMERA_STREAM_MESSAGE_FLUSH: Final = 2
CAMERA_STREAM_MESSAGE_END: Final = 3
CAMERA_STREAM_HELLO_STRUCT: Final = struct.Struct(">4sHH")
CAMERA_STREAM_FRAME_STRUCT: Final = struct.Struct(">4sB3xII")
CAMERA_STREAM_ACK_STRUCT: Final = struct.Struct(">4sII")


class JpegFrameParser:
  """Reassemble FFmpeg's arbitrary stdout chunks into complete JPEG frames."""

  def __init__(self) -> None:
    self._buffer = bytearray()

  def feed(self, data: bytes) -> list[bytes]:
    """Return every complete SOI/EOI-delimited JPEG frame in *data*."""
    if data:
      self._buffer.extend(data)

    frames: list[bytes] = []
    while self._buffer:
      start = self._buffer.find(b"\xff\xd8")
      if start < 0:
        if len(self._buffer) > CAMERA_MAX_JPEG_BYTES:
          raise ValueError("jpeg_start_missing")
        if len(self._buffer) > 1:
          del self._buffer[:-1]
        break
      if start:
        del self._buffer[:start]
      finish = self._buffer.find(b"\xff\xd9", 2)
      if finish < 0:
        if len(self._buffer) > CAMERA_MAX_JPEG_BYTES:
          raise ValueError("jpeg_frame_too_large")
        break
      finish += 2
      if finish > CAMERA_MAX_JPEG_BYTES:
        raise ValueError("jpeg_frame_too_large")
      frames.append(bytes(self._buffer[:finish]))
      del self._buffer[:finish]
    return frames


def jpeg_quality_of(jpeg: bytes) -> int | None:
  """The quality FFmpeg used (-q:v), from the picture's quantization table."""
  start = jpeg.find(b"\xff\xdb", 0, 1024)
  if start < 0 or len(jpeg) < start + 7:
    return None
  # Its MPEG-1 matrix times the quality / 8; the second entry there is 16.
  return jpeg[start + 6] // 2


class CameraStreamLagGuard:
  """Tell when FFmpeg decodes a live stream slower than real time.

  Compares FFmpeg's output clock (-progress out_time) with the wall clock.
  A pause without new frames is the source pausing, not decoding lag, so it
  is not counted. Whenever FFmpeg runs ahead, for example while it catches
  up after such a pause, the comparison starts again from there.
  """

  def __init__(self, max_lag_seconds: float) -> None:
    self._max_lag = max_lag_seconds
    self._base_now: float | None = None
    self._base_out = 0.0
    self._last_now = 0.0
    self._last_frame = 0
    self.lag_seconds = 0.0

  def update(self, frame: int, out_time_seconds: float, now: float) -> bool:
    """Record one progress report; True once the lag exceeds the limit."""
    if frame <= 0:
      return False
    if self._base_now is None:
      self._base_now = now
      self._base_out = out_time_seconds
    elif frame == self._last_frame:
      self._base_now += now - self._last_now
    self._last_now = now
    self._last_frame = frame
    lag = (now - self._base_now) - (out_time_seconds - self._base_out)
    if lag < 0:
      self._base_now = now
      self._base_out = out_time_seconds
      lag = 0.0
    self.lag_seconds = lag
    return lag > self._max_lag


@dataclass(frozen=True, slots=True)
class OtherView:
  """The view a tap on the panel's video leads to: popup or full screen.

  A direct stream's FFmpeg delivers its frames beside the shown ones, so the
  tap finds them running. Until v0.9.12b2 it started a second FFmpeg, and the
  panel stayed black for the second or two until the camera's next key frame.
  """

  width: int
  height: int
  view: str
  rotate: int
  fit: str


@dataclass(slots=True)
class CameraStreamSession:
  """A single-use stream session created through MQTT."""

  token: str
  device_id: str
  entity_id: str
  source: str | None
  first_image: bytes | None
  width: int
  height: int
  fps: int
  expires_at: float
  stop_event: asyncio.Event
  # Live upload of another HomeTiles panel's camera (LocalCameraLiveStream).
  # The popup counts as one of its viewers while the TCP stream runs.
  live: Any = None
  # Newest still image fed to FFmpeg; an FFmpeg restart resumes from it
  # instead of the snapshot taken when the popup opened.
  latest_image: bytes | None = None
  # Only a picture every so many seconds, also of a camera with a stream.
  still_every: int | None = None
  still_rate_logged: bool = False
  # Set when the camera's panel ended the live session on its display; the
  # popup then gets a neutral "stopped" (on_panel_end) after its stream closed.
  ended_by_panel: bool = False
  on_panel_end: Callable[[], Awaitable[None]] | None = None
  # Full screen (#65): "full" frames are width x height as the panel scans
  # them, the picture placed upright (contain: whole with black bars, cover:
  # filled) and then turned clockwise by `rotate`.
  view: str = "popup"
  rotate: int = 0
  fit: str = "cover"
  window: int = 1
  chunk_bytes: int = CAMERA_STREAM_CHUNK_BYTES
  # The panel's JPEG quality (FFmpeg -q:v), None for the Bridge's own.
  jpeg_quality: int | None = None
  # The panel's other view of this camera, a tap away.
  also: OtherView | None = None
  # It decodes in software (ESP32-S3): only such a panel asks for a full screen
  # without bars.
  software_decoder: bool = False
  # A camera with a history (rain_radar.py): the frame its panel picked is
  # shown instead of the camera's own until the panel picks "now" again.
  has_history: bool = False
  picked_frame: bytes | None = None
  # FFmpeg's image2pipe holds a frame until the next one begins, so a picked
  # frame is written twice to show at once (measured: 4 ms instead of up to
  # CAMERA_STILL_REPEAT_SECONDS).
  flush_next_frame: bool = False


def _view_filters(session: Any, scale_flags: str) -> str:
  """FFmpeg's filters from the camera's frame to the one a view shows."""
  video_filters: list[str] = []
  width, height = upright_size(session)
  if getattr(session, "fit", "cover") == "inside":
    # The whole picture, as large as it fits, without bars.
    video_filters.append(
      f"scale={width}:{height}:"
      "force_original_aspect_ratio=decrease:force_divisible_by=2:"
      f"out_color_matrix=bt601:out_range=full{scale_flags}"
    )
  elif getattr(session, "fit", "cover") == "contain":
    # The whole picture, black bars where its shape differs.
    video_filters.extend([
      (
        f"scale={width}:{height}:"
        "force_original_aspect_ratio=decrease:force_divisible_by=2:"
        f"out_color_matrix=bt601:out_range=full{scale_flags}"
      ),
      f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black",
    ])
  else:
    video_filters.extend([
      (
        f"scale={width}:{height}:"
        "force_original_aspect_ratio=increase:"
        f"out_color_matrix=bt601:out_range=full{scale_flags}"
      ),
      f"crop={width}:{height}",
    ])
  if getattr(session, "view", "popup") == "full":
    # Into the panel's own orientation: no turn on the panel at all.
    video_filters.extend(CAMERA_TURN_FILTERS[session.rotate])
  video_filters.append("setsar=1")
  return ",".join(video_filters)


def held_pictures(session: Any) -> HeldPictures | None:
  """How this view's pictures are held to a size; None: all at one quality, as
  the panel names it or as a panel of which too little is known gets them."""
  if getattr(session, "source", None) is None or getattr(session, "jpeg_quality", None):
    return None
  if getattr(session, "software_decoder", False):
    return _held_in_software(session)
  if (
    getattr(session, "window", 1) < CAMERA_STREAM_MAX_WINDOW
    or getattr(session, "chunk_bytes", CAMERA_STREAM_CHUNK_BYTES) < CAMERA_STREAM_CHUNK_SIZES[-1]
  ):
    return None
  return CAMERA_HELD_FULL if getattr(session, "view", "popup") == "full" else CAMERA_HELD_POPUP


def _held_in_software(session: Any) -> HeldPictures:
  """The ESP32-S3's pictures: the size it can take, larger for a larger panel."""
  if getattr(session, "view", "popup") != "full":
    return CAMERA_HELD_SOFTWARE
  # A 16:9 picture within the panel, as FFmpeg fits it.
  width, height = upright_size(session)
  pixels = min(width * width * 9 // 16, height * height * 16 // 9)
  share = min(max(pixels / CAMERA_HELD_SOFTWARE_PIXELS, 1.0), CAMERA_HELD_SOFTWARE_MOST)
  return CAMERA_HELD_SOFTWARE._replace(max_bytes=int(CAMERA_HELD_SOFTWARE.max_bytes * share))


def upright_size(session: Any) -> tuple[int, int]:
  """The picture's size before the full-screen turn (the popup's as sent)."""
  if getattr(session, "view", "popup") == "full" and getattr(session, "rotate", 0) in (90, 270):
    return session.height, session.width
  return session.width, session.height


async def async_next_key_frame(hass: HomeAssistant, entity_id: str, timeout: float) -> bytes | None:
  """The next picture of a camera whose stills come from its stream; None for
  every other camera, and when none came."""
  try:
    from homeassistant.components.camera import helper
  except ImportError:
    return None
  from homeassistant.components import camera as component

  find = getattr(helper, "get_camera_from_entity_id", None)
  take = getattr(helper, "async_get_stream_image", None) or getattr(component, "async_get_stream_image", None)
  if find is None or take is None:
    return None
  try:
    camera = find(hass, entity_id)
    if not getattr(camera, "use_stream_for_stills", False):
      return None
    async with asyncio.timeout(timeout):
      return await take(camera, wait_for_next_keyframe=True)
  except Exception as err:  # noqa: BLE001 - depends on the camera
    _LOGGER.debug("HomeTiles camera %s: no new key frame: %s", entity_id, err)
    return None


@dataclass(slots=True)
class CameraFrameSendMetrics:
  """Timing collected while one JPEG is sent and acknowledged."""

  chunks: int
  drain_seconds: float
  ack_wait_seconds: float
  max_ack_wait_seconds: float
  transport_seconds: float


@dataclass(slots=True)
class CameraStreamDiagnostics:
  """Low-overhead counters that locate the active camera bottleneck."""

  entity_id: str
  started_at: float = field(default_factory=time.monotonic)
  last_report_at: float = field(init=False)
  parsed_frames: int = 0
  parsed_bytes: int = 0
  dropped_frames: int = 0
  sent_frames: int = 0
  sent_bytes: int = 0
  ack_chunks: int = 0
  drain_seconds: float = 0.0
  ack_wait_seconds: float = 0.0
  transport_seconds: float = 0.0
  interval_max_ack_wait_seconds: float = 0.0
  interval_max_transport_seconds: float = 0.0
  first_parsed_ms: float | None = None
  first_sent_ms: float | None = None
  _reported_parsed_frames: int = 0
  _reported_parsed_bytes: int = 0
  _reported_dropped_frames: int = 0
  _reported_sent_frames: int = 0
  _reported_sent_bytes: int = 0
  _reported_ack_chunks: int = 0
  _reported_drain_seconds: float = 0.0
  _reported_ack_wait_seconds: float = 0.0
  _reported_transport_seconds: float = 0.0

  def __post_init__(self) -> None:
    self.last_report_at = self.started_at

  def note_parsed(self, jpeg: bytes) -> None:
    """Record one complete JPEG emitted by FFmpeg."""
    if self.first_parsed_ms is None:
      self.first_parsed_ms = (
        time.monotonic() - self.started_at
      ) * 1000.0
    self.parsed_frames += 1
    self.parsed_bytes += len(jpeg)

  def note_dropped(self) -> None:
    """Record one FFmpeg frame superseded in the latest-frame queue."""
    self.dropped_frames += 1

  def note_sent(
    self,
    jpeg: bytes,
    metrics: CameraFrameSendMetrics,
  ) -> None:
    """Record one complete, receiver-acknowledged JPEG."""
    if self.first_sent_ms is None:
      self.first_sent_ms = (
        time.monotonic() - self.started_at
      ) * 1000.0
    self.sent_frames += 1
    self.sent_bytes += len(jpeg)
    self.ack_chunks += metrics.chunks
    self.drain_seconds += metrics.drain_seconds
    self.ack_wait_seconds += metrics.ack_wait_seconds
    self.transport_seconds += metrics.transport_seconds
    self.interval_max_ack_wait_seconds = max(
      self.interval_max_ack_wait_seconds,
      metrics.max_ack_wait_seconds,
    )
    self.interval_max_transport_seconds = max(
      self.interval_max_transport_seconds,
      metrics.transport_seconds,
    )

  def maybe_log(self, *, force: bool = False) -> None:
    """Log one interval snapshot without changing stream behaviour."""
    now = time.monotonic()
    elapsed = now - self.last_report_at
    if (
      not force
      and elapsed < CAMERA_STREAM_DIAGNOSTIC_INTERVAL_SECONDS
    ):
      return
    if elapsed <= 0:
      return

    parsed = self.parsed_frames - self._reported_parsed_frames
    parsed_bytes = self.parsed_bytes - self._reported_parsed_bytes
    dropped = self.dropped_frames - self._reported_dropped_frames
    sent = self.sent_frames - self._reported_sent_frames
    sent_bytes = self.sent_bytes - self._reported_sent_bytes
    ack_chunks = self.ack_chunks - self._reported_ack_chunks
    drain_seconds = self.drain_seconds - self._reported_drain_seconds
    ack_wait_seconds = (
      self.ack_wait_seconds - self._reported_ack_wait_seconds
    )
    transport_seconds = (
      self.transport_seconds - self._reported_transport_seconds
    )

    _LOGGER.info(
      "[CameraDiag] %s interval=%.2fs ffmpeg=%.1f fps "
      "sent=%.1f fps drop=%d jpeg=%.1f KiB wire=%.2f Mbit/s "
      "tx=%.1f ms/frame "
      "drain=%.1f ms/frame ack=%.2f ms/chunk chunks=%.1f/frame "
      "max_ack=%.1f ms max_tx=%.1f ms",
      self.entity_id,
      elapsed,
      parsed / elapsed,
      sent / elapsed,
      dropped,
      parsed_bytes / parsed / 1024.0 if parsed else 0.0,
      sent_bytes * 8.0 / elapsed / 1_000_000.0,
      transport_seconds * 1000.0 / sent if sent else 0.0,
      drain_seconds * 1000.0 / sent if sent else 0.0,
      ack_wait_seconds * 1000.0 / ack_chunks if ack_chunks else 0.0,
      ack_chunks / sent if sent else 0.0,
      self.interval_max_ack_wait_seconds * 1000.0,
      self.interval_max_transport_seconds * 1000.0,
    )

    self.last_report_at = now
    self._reported_parsed_frames = self.parsed_frames
    self._reported_parsed_bytes = self.parsed_bytes
    self._reported_dropped_frames = self.dropped_frames
    self._reported_sent_frames = self.sent_frames
    self._reported_sent_bytes = self.sent_bytes
    self._reported_ack_chunks = self.ack_chunks
    self._reported_drain_seconds = self.drain_seconds
    self._reported_ack_wait_seconds = self.ack_wait_seconds
    self._reported_transport_seconds = self.transport_seconds
    self.interval_max_ack_wait_seconds = 0.0
    self.interval_max_transport_seconds = 0.0


# Handed to the viewers of a shared stream when its FFmpeg restarts; each
# viewer tells its panel with a flush message, as a single stream did.
_STREAM_RESTARTED: Final = object()


class CameraStreamViewer:
  """One panel's place in a shared camera stream: only its newest frame."""

  def __init__(self, diagnostics: CameraStreamDiagnostics) -> None:
    self.frames: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
    self.diagnostics = diagnostics
    self.closed = False

  def offer(self, item: Any) -> None:
    """Keep only the newest item: a slow panel skips frames, never lags."""
    if self.closed:
      return
    if self.frames.full():
      with suppress(asyncio.QueueEmpty):
        if isinstance(self.frames.get_nowait(), bytes):
          self.diagnostics.note_dropped()
    self.frames.put_nowait(item)

  def close(self) -> None:
    """End this viewer's stream; nothing queued after this is delivered."""
    if self.closed:
      return
    self.offer(None)
    self.closed = True


class CameraStreamBroadcast:
  """One FFmpeg pipeline for every panel showing the same direct stream.

  Panels asking for the same camera at the same size and rate share one
  RTSP connection and one decode instead of one per panel. Every viewer
  keeps only its newest frame and sends at its own acknowledged pace. The
  pipeline restarts at the live position when it falls behind or the
  source ends, and stops when its last viewer leaves.
  """

  def __init__(
    self,
    manager: CameraStreamManager,
    key: tuple[Any, ...],
    session: CameraStreamSession,
    ffmpeg_binary: str,
    jpeg_quality: int,
  ) -> None:
    self._manager = manager
    self.key = key
    # The first viewer's session: source, entity, size and rate are the key.
    self._session = session
    self._ffmpeg_binary = ffmpeg_binary
    self._jpeg_quality = jpeg_quality
    # The frame rate the running FFmpeg was told its picture sizes by; None:
    # every picture at one quality.
    self._rate: float | None = None
    # FFmpeg gave no picture that way (an option it does not know?).
    self._one_quality = False
    self._worst_in_a_row = 0
    self.viewers: list[CameraStreamViewer] = []
    self._stop = asyncio.Event()
    self._process: asyncio.subprocess.Process | None = None
    self.task: asyncio.Task[None] | None = None
    # The other view's frames come out of the same FFmpeg (OtherView): of the
    # two only the runner has a task and a process, and `outputs` names both.
    self.runner: CameraStreamBroadcast = self
    self.outputs: list[CameraStreamBroadcast] = [self]
    # The newest frame and when it came, for a panel that joins.
    self._newest: tuple[bytes, float] | None = None
    # The stop after the last panel left (CAMERA_PIPELINE_LINGER_SECONDS).
    self._linger: asyncio.TimerHandle | None = None

  def hold(self) -> None:
    """A panel joined: a pending stop after the last one no longer applies."""
    if self._linger is not None:
      self._linger.cancel()
      self._linger = None

  @property
  def lingering(self) -> bool:
    return self._linger is not None

  @property
  def watched(self) -> bool:
    """A panel shows this stream or the one from the same FFmpeg."""
    return any(output.viewers for output in self.runner.outputs)

  def newest_frame(self) -> bytes | None:
    """The newest frame, unless the source has paused since."""
    if self._newest is None:
      return None
    jpeg, came_at = self._newest
    if time.monotonic() - came_at > CAMERA_JOIN_FRAME_MAX_AGE_SECONDS:
      return None
    return jpeg

  def deliver_too(self, other: CameraStreamBroadcast) -> None:
    """Deliver the other view's frames as well, before start()."""
    other.runner = self
    self.outputs.append(other)

  def _drop_spare_output(self) -> None:
    """Too much for this host, or it cannot start this way: only the view that
    is shown, as before v0.9.12b2. Two that are shown both stay."""
    if len(self.outputs) < 2:
      return
    spare = next((o for o in reversed(self.outputs) if not o.viewers), None)
    if spare is None:
      return
    self.outputs.remove(spare)
    self._manager.forget_broadcast(spare)
    _LOGGER.info(
      "HomeTiles camera %s goes on without its other view kept ready",
      self._session.entity_id,
    )

  def _watch_rate(self, jpeg: bytes) -> None:
    """FFmpeg takes the source for one of far more pictures a second than it was
    told by and gives each hardly any room: again without that."""
    runner = self.runner
    held = held_pictures(self._session) if runner._rate else None
    if held is None:
      return
    if len(jpeg) >= held.max_bytes // 2 or (jpeg_quality_of(jpeg) or 0) < held.worst:
      self._worst_in_a_row = 0
      return
    self._worst_in_a_row += 1
    if self._worst_in_a_row < CAMERA_HELD_WRONG_RATE_FRAMES:
      return
    self._worst_in_a_row = 0
    self._manager.note_frame_rate(self._session.entity_id, None)
    if runner._process is not None and runner._process.returncode is None:
      runner._process.terminate()

  def linger(self, seconds: float, expired: Callable[[], None]) -> None:
    """Keep running without panels for `seconds`, then call `expired`."""
    self.hold()
    self._linger = asyncio.get_running_loop().call_later(seconds, expired)

  def start(self) -> None:
    self.task = self._manager.hass.async_create_task(
      self._async_run(),
      f"HomeTiles camera shared stream {self._session.entity_id}",
    )

  def stop(self) -> None:
    """Stop the pipeline; its task terminates FFmpeg and closes viewers."""
    self.hold()
    self._stop.set()
    process = self._process
    if process is not None and process.returncode is None:
      process.terminate()

  async def _async_read_frames(self, stdout: Any) -> int:
    """Hand every complete JPEG to all current viewers."""
    parser = JpegFrameParser()
    frames = 0
    while (
      not self.runner._stop.is_set()
      and (chunk := await stdout.read(16 * 1024))
    ):
      for jpeg in parser.feed(chunk):
        frames += 1
        self._watch_rate(jpeg)
        self._newest = (jpeg, time.monotonic())
        for viewer in list(self.viewers):
          viewer.diagnostics.note_parsed(jpeg)
          viewer.offer(jpeg)
    return frames

  async def _async_read_second(
    self,
    output: CameraStreamBroadcast,
    pipe: SecondPipe,
    process: asyncio.subprocess.Process,
  ) -> bool:
    """Read the other view for as long as FFmpeg runs. False: it could not be
    read; FFmpeg would wait for it and hold the shown view up, so it ends."""
    try:
      await output._async_read_frames(await pipe.async_reader())
      # FFmpeg closes both outputs together, a moment before it is gone.
      await asyncio.wait_for(process.wait(), timeout=5.0)
      return True
    except Exception as err:  # noqa: BLE001 - whatever it is, the shown view goes on
      _LOGGER.warning(
        "HomeTiles camera %s: the other view cannot be read (%r)",
        self._session.entity_id,
        err,
      )
      if process.returncode is None:
        process.terminate()
      return False

  async def _async_run(self) -> None:
    session = self._session
    connection = self._manager.tcp_connection
    reconnect_attempt = 0
    lag_restarts = 0
    try:
      while not self._stop.is_set():
        process: asyncio.subprocess.Process | None = None
        stderr_task: asyncio.Task[float | None] | None = None
        frames = 0
        lag_seconds: float | None = None
        shown, *second = self.outputs
        self._rate = None if self._one_quality else self._manager.frame_rate(session.entity_id)
        second_pipe: SecondPipe | None = None
        second_reader: asyncio.Task[bool] | None = None
        second_ok = True
        try:
          if second:
            second_pipe = SecondPipe()
          process = await asyncio.create_subprocess_exec(
            *connection._ffmpeg_command(
              self._ffmpeg_binary,
              shown._session,
              self._jpeg_quality,
              second[0]._session if second else None,
              second_pipe.url if second_pipe else None,
              rate=self._rate,
            ),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **(second_pipe.spawn_options if second_pipe else {}),
          )
          self._process = process
          if self._stop.is_set():
            break
          stderr_task = self._manager.hass.async_create_task(
            connection._async_log_ffmpeg_stderr(
              session, process, False, watch_lag=True
            ),
            f"HomeTiles camera FFmpeg log {session.entity_id}",
          )
          if second_pipe:
            second_reader = self._manager.hass.async_create_task(
              self._async_read_second(second[0], second_pipe, process),
              f"HomeTiles camera other view {session.entity_id}",
            )
          frames = await shown._async_read_frames(process.stdout)
        except asyncio.CancelledError:
          raise
        except Exception:
          _LOGGER.exception(
            "HomeTiles camera source process failed (%s)",
            session.entity_id,
          )
        finally:
          if process and process.returncode is None:
            process.terminate()
            try:
              await asyncio.wait_for(process.wait(), timeout=2.0)
            except TimeoutError:
              process.kill()
              await process.wait()
          if stderr_task:
            with suppress(asyncio.CancelledError):
              lag_seconds = await stderr_task
          if second_reader is not None:
            if second_reader.done():
              second_ok = second_reader.result()
            else:
              second_reader.cancel()
              with suppress(asyncio.CancelledError):
                await second_reader
          if second_pipe is not None:
            second_pipe.close()
          self._process = None

        if self._stop.is_set():
          break
        if lag_seconds is not None or not frames or not second_ok:
          self._one_quality = self._one_quality or not frames
          self._drop_spare_output()
        reconnect_attempt = (
          0 if frames else min(reconnect_attempt + 1, 4)
        )
        retry_delay = min(2.0, 0.25 * (2 ** reconnect_attempt))
        if lag_seconds is not None:
          lag_restarts += 1
          # Once per stream as a warning; a host that stays too slow would
          # otherwise repeat it every few seconds.
          (_LOGGER.warning if lag_restarts == 1 else _LOGGER.debug)(
            "HomeTiles camera %s fell %.1fs behind the live stream; "
            "restarting at the live position (%d in this stream)",
            session.entity_id,
            lag_seconds,
            lag_restarts,
          )
        else:
          _LOGGER.warning(
            "HomeTiles camera source ended; reconnecting %s in %.2fs",
            session.entity_id,
            retry_delay,
          )
        for output in self.outputs:
          for viewer in list(output.viewers):
            viewer.offer(_STREAM_RESTARTED)
        try:
          await asyncio.wait_for(self._stop.wait(), timeout=retry_delay)
        except TimeoutError:
          pass
    finally:
      for output in self.outputs:
        self._manager.forget_broadcast(output)
        for viewer in list(output.viewers):
          viewer.close()


class SecondPipe:
  """FFmpeg's second output: a pipe beside its stdout."""

  def __init__(self) -> None:
    self._read_fd, self._write_fd = os.pipe()
    self._transport: asyncio.BaseTransport | None = None

  @property
  def url(self) -> str:
    return f"pipe:{self._write_fd}"

  @property
  def spawn_options(self) -> dict[str, Any]:
    return {"pass_fds": (self._write_fd,)}

  async def async_reader(self) -> asyncio.StreamReader:
    """Read it, once FFmpeg has its end: without ours it ends with FFmpeg."""
    self._close_fd("_write_fd")
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    pipe = os.fdopen(self._read_fd, "rb", 0)
    self._read_fd = -1  # The transport closes it.
    self._transport, _ = await loop.connect_read_pipe(
      lambda: asyncio.StreamReaderProtocol(reader), pipe
    )
    return reader

  def close(self) -> None:
    self._close_fd("_write_fd")
    self._close_fd("_read_fd")
    if self._transport is not None:
      self._transport.close()
      self._transport = None

  def _close_fd(self, name: str) -> None:
    fd = getattr(self, name)
    if fd >= 0:
      setattr(self, name, -1)
      with suppress(OSError):
        os.close(fd)


class TileVideoStream:
  """A Camera tile's place in a shared camera stream (tile_video.VideoSource)."""

  def __init__(self, manager: CameraStreamManager, session: CameraStreamSession, linger: float) -> None:
    self._manager = manager
    self._linger = linger
    self._broadcast, self._viewer = manager.join_broadcast(
      session,
      get_ffmpeg_manager(manager.hass).binary,
      session.jpeg_quality or CAMERA_STREAM_JPEG_QUALITY,
      CameraStreamDiagnostics(session.entity_id),
    )

  async def next(self) -> bytes | None:
    """The newest picture not taken yet; None once the stream ended."""
    while True:
      item = await self._viewer.frames.get()
      if item is _STREAM_RESTARTED:
        continue
      return item

  def close(self) -> None:
    self._manager.leave_broadcast(self._broadcast, self._viewer, self._linger)


class CameraStreamManager:
  """Own HomeTiles camera sessions and their FFmpeg processes."""

  def __init__(self, hass: HomeAssistant) -> None:
    self.hass = hass
    self._sessions: dict[str, CameraStreamSession] = {}
    # An image entity's picture as JPEG: (its bytes, the JPEG), see _async_get_still.
    self._image_jpegs: dict[str, tuple[bytes, bytes]] = {}
    self._device_tokens: dict[str, str] = {}
    # The newest session of each panel, also after its token was taken.
    self._panel_sessions: dict[str, CameraStreamSession] = {}
    self._processes: dict[str, asyncio.subprocess.Process] = {}
    self._stop_events: dict[str, asyncio.Event] = {}
    self._lock = asyncio.Lock()
    self._tcp_server: asyncio.AbstractServer | None = None
    self._tcp_port: int | None = None
    self._tcp_connection = CameraStreamConnection(self)
    # Uploads from a panel's own camera share this listener (reverse
    # direction, see local_camera_stream.py).
    self.local_camera_uploads = LocalCameraUploadRegistry()
    # Clips for the panels' speakers share it too (audio_stream.py).
    self.audio_streams = AudioStreamManager(hass)
    # HomeTiles panel cameras with a live upload, one entry per entity.
    self._live_cameras: list[Any] = []
    # Running direct streams shared by every panel with the same camera,
    # size, rate and JPEG quality.
    self._broadcasts: dict[tuple[Any, ...], CameraStreamBroadcast] = {}
    # What FFmpeg takes each camera's frame rate for (CAMERA_HELD_MAX_BITS);
    # None: it cannot be told by it.
    self._frame_rates: dict[str, float | None] = {}
    # Called when one of them changes (the setup saves them).
    self.on_frame_rates: Callable[[], None] | None = None

  def load_frame_rates(self, stored: Any) -> None:
    """The rates of the last run; what this one was told already stays."""
    if not isinstance(stored, dict):
      return
    for entity_id, rate in list(stored.items())[:CAMERA_RATES_MAX]:
      if (
        isinstance(entity_id, str)
        and isinstance(rate, (int, float))
        and not isinstance(rate, bool)
        and 0 < rate < CAMERA_HELD_MAX_BITS
      ):
        self._frame_rates.setdefault(entity_id, float(rate))

  def known_frame_rates(self) -> dict[str, float]:
    """What is worth keeping. A camera that cannot be told by its rate is tried
    again after a restart."""
    known = {entity_id: rate for entity_id, rate in self._frame_rates.items() if rate}
    return dict(list(known.items())[-CAMERA_RATES_MAX:])

  @property
  def tcp_connection(self) -> CameraStreamConnection:
    return self._tcp_connection

  def frame_rate(self, entity_id: str) -> float | None:
    """The rate FFmpeg believes this camera has, None while it is not known."""
    return self._frame_rates.get(entity_id)

  def note_frame_rate(self, entity_id: str, rate: float | None) -> None:
    """What FFmpeg said about its output; None: told by it, it went wrong."""
    known = self._frame_rates.get(entity_id, 0.0)
    if known is None or known == rate:
      return
    self._frame_rates[entity_id] = rate
    _LOGGER.info(
      "HomeTiles camera %s: pictures by their content %s",
      entity_id,
      f"from the next start on ({rate:g} FPS)" if rate else "off, its frame rate is not known",
    )
    if self.on_frame_rates is not None:
      self.on_frame_rates()

  @staticmethod
  def _broadcast_key(session: CameraStreamSession, jpeg_quality: int) -> tuple[Any, ...]:
    return (
      session.entity_id,
      session.source,
      session.width,
      session.height,
      session.fps,
      jpeg_quality,
      held_pictures(session),
      getattr(session, "view", "popup"),
      getattr(session, "rotate", 0),
      getattr(session, "fit", "cover"),
    )

  def _running_broadcast(
    self, session: CameraStreamSession, ffmpeg_binary: str, jpeg_quality: int
  ) -> CameraStreamBroadcast:
    """The running stream of this camera and view, started if there is none."""
    key = self._broadcast_key(session, jpeg_quality)
    broadcast = self._broadcasts.get(key)
    if broadcast is not None:
      return broadcast
    broadcast = CameraStreamBroadcast(
      self, key, session, ffmpeg_binary, jpeg_quality
    )
    self._broadcasts[key] = broadcast
    also = getattr(session, "also", None)
    if also is not None:
      other = replace(
        session,
        width=also.width,
        height=also.height,
        view=also.view,
        rotate=also.rotate,
        fit=also.fit,
        also=None,
      )
      other_key = self._broadcast_key(other, jpeg_quality)
      if other_key not in self._broadcasts:
        other_view = CameraStreamBroadcast(
          self, other_key, other, ffmpeg_binary, jpeg_quality
        )
        broadcast.deliver_too(other_view)
        self._broadcasts[other_key] = other_view
    broadcast.start()
    return broadcast

  def start_ahead(self, session: CameraStreamSession) -> None:
    """Start a direct stream while its panel is still being told the address:
    by the time it has connected, FFmpeg is on its way to the first frame."""
    if session.source is None:
      return
    broadcast = self._running_broadcast(
      session,
      get_ffmpeg_manager(self.hass).binary,
      session.jpeg_quality or CAMERA_STREAM_JPEG_QUALITY,
    )
    if not broadcast.watched and not broadcast.runner.lingering:
      # A panel that never comes does not keep it running.
      broadcast.runner.linger(
        CAMERA_SESSION_TTL_SECONDS, lambda: self._end_linger(broadcast.runner)
      )

  def join_broadcast(
    self,
    session: CameraStreamSession,
    ffmpeg_binary: str,
    jpeg_quality: int,
    diagnostics: CameraStreamDiagnostics,
  ) -> tuple[CameraStreamBroadcast, CameraStreamViewer]:
    """Add a panel to the running stream of its camera, or start one."""
    broadcast = self._running_broadcast(session, ffmpeg_binary, jpeg_quality)
    broadcast.runner.hold()
    viewer = CameraStreamViewer(diagnostics)
    broadcast.viewers.append(viewer)
    if (newest := broadcast.newest_frame()) is not None:
      viewer.offer(newest)
    return broadcast, viewer

  async def async_tile_video(
    self, entity_id: str, width: int, height: int, fps: int, fit: str, jpeg_quality: int, linger: float
  ) -> TileVideoStream | None:
    """A Camera tile's video (tile_video.py) from the camera's shared stream in
    the tile's size; None for a camera without a stream."""
    source: str | None = None
    try:
      async with asyncio.timeout(10):
        source = await async_get_stream_source(self.hass, entity_id)
    except Exception as err:  # noqa: BLE001 - a still-image camera can reject this
      _LOGGER.debug("HomeTiles camera %s has no stream for a tile: %s", entity_id, err)
    if not source:
      return None
    session = CameraStreamSession(
      token="",
      device_id="",
      entity_id=entity_id,
      source=source,
      first_image=None,
      width=width,
      height=height,
      fps=fps,
      expires_at=float("inf"),
      stop_event=asyncio.Event(),
      fit=fit,
      jpeg_quality=jpeg_quality,
    )
    return TileVideoStream(self, session, linger)

  def leave_broadcast(
    self, broadcast: CameraStreamBroadcast, viewer: CameraStreamViewer, linger: float | None = None
  ) -> None:
    """Remove a panel; after the last one the pipeline lingers, then stops."""
    viewer.close()
    with suppress(ValueError):
      broadcast.viewers.remove(viewer)
    if broadcast.watched:
      return
    runner = broadcast.runner
    if linger is None:
      linger = CAMERA_PIPELINE_LINGER_SECONDS
    if linger > 0 and self._broadcasts.get(broadcast.key) is broadcast:
      runner.linger(linger, lambda: self._end_linger(runner))
      return
    self._stop_broadcast(runner)

  def _stop_broadcast(self, runner: CameraStreamBroadcast) -> None:
    """End one FFmpeg and what it delivers; the next panel starts a new one."""
    for output in runner.outputs:
      self.forget_broadcast(output)
    runner.stop()

  def _end_linger(self, broadcast: CameraStreamBroadcast) -> None:
    """The linger ran out: stop the pipeline unless a panel came back."""
    broadcast._linger = None
    if broadcast.watched:
      return
    self._stop_broadcast(broadcast)

  def forget_broadcast(self, broadcast: CameraStreamBroadcast) -> None:
    """Let the next panel start a new pipeline instead of a stopping one."""
    if self._broadcasts.get(broadcast.key) is broadcast:
      del self._broadcasts[broadcast.key]

  def register_live_camera(self, camera: Any) -> Callable[[], None]:
    """Let popup sessions find a panel camera's live stream by entity id."""
    if camera not in self._live_cameras:
      self._live_cameras.append(camera)

    def unregister() -> None:
      with suppress(ValueError):
        self._live_cameras.remove(camera)

    return unregister

  def live_camera_stream(self, entity_id: str) -> Any:
    """Return the open live stream of a registered panel camera, if any."""
    for camera in self._live_cameras:
      if getattr(camera, "entity_id", None) != entity_id:
        continue
      live = getattr(camera, "live_stream", None)
      if live is not None and not live.closed:
        return live
    return None

  async def async_start_tcp_server(self, fixed_port: int = 0) -> None:
    """Start the LAN-only acknowledged TCP endpoint used by the display.

    The first free port of the range, or only the fixed one (listen_ports.py).
    """
    if self._tcp_server is not None:
      return

    last_error: OSError | None = None
    for port in ports_to_try(fixed_port, CAMERA_STREAM_TCP_PORT_FIRST, CAMERA_STREAM_TCP_PORT_LAST):
      try:
        server = await asyncio.start_server(
          self._tcp_connection.async_handle,
          "0.0.0.0",
          port,
          start_serving=True,
        )
      except OSError as err:
        last_error = err
        continue
      self._tcp_server = server
      self._tcp_port = port
      _LOGGER.info(
        "HomeTiles camera acknowledged TCP server listening on port %d",
        port,
      )
      return

    if fixed_port:
      raise OSError(f"The fixed HomeTiles camera TCP port {fixed_port} is not free") from last_error
    raise OSError(
      "No free HomeTiles camera TCP port in range "
      f"{CAMERA_STREAM_TCP_PORT_FIRST}-{CAMERA_STREAM_TCP_PORT_LAST}"
    ) from last_error

  @property
  def tcp_port(self) -> int | None:
    """Return the active LAN camera listener port."""
    return self._tcp_port

  def stream_url(self, host: str, token: str) -> str:
    """Build a local acknowledged-TCP URL using HA's actual LAN address."""
    if self._tcp_port is None:
      raise ValueError("camera_tcp_server_unavailable")
    if not host:
      raise ValueError("home_assistant_url_unavailable")
    if ":" in host:
      host = f"[{host}]"
    return f"tcp://{host}:{self._tcp_port}/{token}"

  async def async_shutdown(self) -> None:
    """Stop all camera work and close the auxiliary TCP listener."""
    async with self._lock:
      device_ids = (
        set(self._device_tokens)
        | set(self._processes)
        | set(self._stop_events)
      )
    for device_id in device_ids:
      await self.async_stop_device(device_id)
    broadcasts = list(self._broadcasts.values())
    self._broadcasts.clear()
    for broadcast in broadcasts:
      for viewer in list(broadcast.viewers):
        viewer.close()
      broadcast.runner.stop()
    for broadcast in broadcasts:
      if broadcast.runner.task is not None:
        with suppress(asyncio.CancelledError, Exception):
          await broadcast.runner.task
    self.local_camera_uploads.close_all()
    await self.audio_streams.async_shutdown()
    if self._tcp_server is not None:
      server = self._tcp_server
      self._tcp_server = None
      self._tcp_port = None
      await async_close_server(server, "camera")

  async def _async_get_still_of_now(self, entity_id: str, timeout: int) -> Any:
    """A camera's still, not older than the request.

    Home Assistant takes the still of a camera that has only a stream from that
    stream's last key frame. With a minute between two pictures the stream has
    ended meanwhile, and the frame is the one from the time before: this waits
    for the next one, and takes what there is when none comes.
    """
    content = await async_next_key_frame(self.hass, entity_id, timeout)
    if content:
      return SimpleNamespace(content=content)
    return await self._async_get_still(entity_id, timeout)

  async def _async_get_still(self, entity_id: str, timeout: int) -> Any:
    """A camera's still, or an image entity's picture as a JPEG.

    An image entity's popup plays like a still camera. FFmpeg's image pipe reads
    JPEGs only and such a picture is often a PNG, so it is converted once per
    picture, not per request.
    """
    if not entity_id.startswith("image."):
      return await async_get_image(self.hass, entity_id, timeout=timeout)
    from homeassistant.components.image import async_get_image as async_get_picture

    from .webcam_source import to_jpeg

    picture = await async_get_picture(self.hass, entity_id, timeout=timeout)
    content = bytes(picture.content) if picture.content else b""
    if not content or content[:2] == b"\xff\xd8":
      return picture
    known = self._image_jpegs.get(entity_id)
    if known is None or known[0] != content:
      known = (content, await self.hass.async_add_executor_job(to_jpeg, content))
      self._image_jpegs.pop(entity_id, None)
      self._image_jpegs[entity_id] = known
      while len(self._image_jpegs) > 4:
        self._image_jpegs.pop(next(iter(self._image_jpegs)))
    return SimpleNamespace(content=known[1])

  async def async_create_session(
    self,
    device_id: str,
    entity_id: str,
    width: int = CAMERA_STREAM_WIDTH,
    height: int = CAMERA_STREAM_HEIGHT,
    fps: int = CAMERA_STREAM_FPS,
    view: str | None = None,
    rotate: Any = 0,
    fit: str | None = None,
    window: Any = None,
    chunk: Any = None,
    quality: Any = None,
    box: Any = None,
    also: Any = None,
    still: Any = None,
  ) -> CameraStreamSession:
    """Resolve a direct stream or a still-image camera into a video session.

    box: the panel's popup can show a still camera's picture in its own shape
    within this size, so nothing is cut and no bars are sent; "ready" tells the
    size. Direct streams keep the requested frame.

    also: the panel's other view (_other_view), kept ready for a direct stream.

    still: only a picture every so many seconds, as a camera without a stream
    is shown, for a tile that asks for it. A camera that has no picture plays
    its stream.
    """
    view, rotate, fit = self._validate_view(view, rotate, fit)
    window = self._validate_window(window)
    chunk_bytes = self._validate_chunk(chunk)
    jpeg_quality = self._validate_quality(quality)
    width, height, fps = self._validate_stream_request(width, height, fps, view)
    still_every = self._validate_still(still)
    first_image: bytes | None = None
    if still_every is not None:
      first_image = await self._async_first_still(entity_id)
      if first_image is None:
        _LOGGER.info("HomeTiles camera %s gives no still image; its stream is shown", entity_id)
        still_every = None

    source: str | None = None
    if still_every is None:
      try:
        async with asyncio.timeout(10):
          source = await async_get_stream_source(self.hass, entity_id)
      except Exception as err:  # A still-image camera can legitimately reject this.
        _LOGGER.debug(
          "HomeTiles camera %s has no direct stream source: %s",
          entity_id,
          err,
        )

    live: Any = None
    if still_every is not None:
      fps = min(fps, CAMERA_STILL_MAX_FPS)
      if view == "popup":
        width, height = self._fit_into_box(first_image, box, width, height)
    elif not source:
      try:
        # No width/height: Home Assistant would rescale the JPEG on its event
        # loop for every fetch; FFmpeg scales and crops in its own process.
        image = await self._async_get_still(entity_id, 10)
        first_image = bytes(image.content) if image.content else None
      except Exception as err:
        _LOGGER.debug(
          "HomeTiles camera %s did not provide a still image: %s",
          entity_id,
          err,
        )
      if not first_image:
        raise ValueError("camera_image_unavailable")
      live = self.live_camera_stream(entity_id)
      # A panel camera's live upload runs at its own stream rate; every
      # other still-image camera is bounded by the adaptive still rate.
      fps = min(
        fps, LIVE_STREAM_FPS if live is not None else CAMERA_STILL_MAX_FPS
      )
      if view == "popup" and live is None:
        width, height = self._fit_into_box(first_image, box, width, height)

    other_view = self._other_view(also, view, fps)
    await self.async_stop_device(device_id)
    token = secrets.token_urlsafe(24)
    stop_event = asyncio.Event()
    session = CameraStreamSession(
      token=token,
      device_id=device_id,
      entity_id=entity_id,
      source=source,
      first_image=first_image,
      width=width,
      height=height,
      fps=fps,
      expires_at=time.monotonic() + CAMERA_SESSION_TTL_SECONDS,
      stop_event=stop_event,
      live=live,
      still_every=still_every,
      view=view,
      rotate=rotate,
      fit=fit,
      window=window,
      chunk_bytes=chunk_bytes,
      jpeg_quality=jpeg_quality,
      also=other_view,
      software_decoder="inside" in (fit, other_view.fit if other_view else None),
    )
    self.start_ahead(session)
    async with self._lock:
      self._drop_expired_sessions_locked()
      self._sessions[token] = session
      self._device_tokens[device_id] = token
      self._panel_sessions[device_id] = session
      self._stop_events[device_id] = stop_event
    return session

  @staticmethod
  def _fit_into_box(image: bytes, box: Any, width: int, height: int) -> tuple[int, int]:
    """The picture's own shape within the panel's box: width a multiple of 8, as
    the P4 decoder needs, and an even height; the requested frame without a box."""
    if not isinstance(box, (list, tuple)) or len(box) != 2:
      return width, height
    box_w, box_h = box
    if (isinstance(box_w, bool) or isinstance(box_h, bool) or not isinstance(box_w, int) or not isinstance(box_h, int)
        or box_w != width or not height <= box_h <= CAMERA_BOX_MAX_HEIGHT):
      return width, height
    try:
      from PIL import Image

      with Image.open(BytesIO(image)) as picture:
        image_w, image_h = picture.size
    except Exception:  # A picture Pillow cannot read still goes through FFmpeg.
      return width, height
    if image_w <= 0 or image_h <= 0:
      return width, height
    scale = min(box_w / image_w, box_h / image_h)
    fit_w = max(CAMERA_STREAM_MIN_WIDTH, int(image_w * scale + 0.5) & ~7)
    fit_h = max(CAMERA_BOX_MIN_HEIGHT, int(image_h * scale + 0.5) & ~1)
    return min(fit_w, box_w), min(fit_h, box_h)

  @staticmethod
  def _validate_view(view: Any, rotate: Any, fit: Any) -> tuple[str, int, str]:
    """The popup frame, or a full-screen frame turned and placed as asked."""
    view = str(view or "popup").strip().lower()
    if view not in CAMERA_VIEWS:
      raise ValueError("camera_invalid_stream_request")
    if view == "popup":
      return "popup", 0, "cover"
    try:
      rotate = int(rotate)
    except (TypeError, ValueError) as err:
      raise ValueError("camera_invalid_stream_request") from err
    fit = str(fit or "contain").strip().lower()
    if rotate not in CAMERA_TURN_FILTERS or fit not in CAMERA_FULL_FITS:
      raise ValueError("camera_invalid_stream_request")
    return view, rotate, fit

  @classmethod
  def _other_view(cls, also: Any, view: str, fps: int) -> OtherView | None:
    """[width, height] of the popup or [width, height, turn, fit] of the full
    screen; what makes no sense is left aside, the asked view matters."""
    if not isinstance(also, (list, tuple)) or len(also) not in (2, 4):
      return None
    try:
      other, rotate, fit = cls._validate_view(
        "full" if len(also) == 4 else "popup", *(also[2:] or (0, None))
      )
      if other == view:
        return None
      width, height, _ = cls._validate_stream_request(also[0], also[1], fps, other)
    except ValueError:
      return None
    return OtherView(width, height, other, rotate, fit)

  @staticmethod
  def _validate_window(window: Any) -> int:
    """Chunks in flight the panel asked for: 1 unless it asks for more."""
    if window is None:
      return 1
    try:
      window = int(window)
    except (TypeError, ValueError) as err:
      raise ValueError("camera_invalid_stream_request") from err
    if window < 1 or window > CAMERA_STREAM_MAX_WINDOW:
      raise ValueError("camera_invalid_stream_request")
    return window

  @staticmethod
  def _validate_chunk(chunk: Any) -> int:
    """The chunk size the panel asked for: 8 KB unless it asks for more."""
    if chunk is None:
      return CAMERA_STREAM_CHUNK_BYTES
    try:
      chunk = int(chunk)
    except (TypeError, ValueError) as err:
      raise ValueError("camera_invalid_stream_request") from err
    if chunk not in CAMERA_STREAM_CHUNK_SIZES:
      raise ValueError("camera_invalid_stream_request")
    return chunk

  async def _async_first_still(self, entity_id: str) -> bytes | None:
    """The picture a view of stills opens with: at once the one there is, also
    an older one (the feeder asks for the next right away), else the first of
    the camera's stream."""
    for get in (self._async_get_still, self._async_get_still_of_now):
      try:
        image = await get(entity_id, 10)
      except Exception as err:  # noqa: BLE001 - depends on the camera
        _LOGGER.debug("HomeTiles camera %s did not provide a still image: %s", entity_id, err)
        continue
      if image is not None and image.content:
        return bytes(image.content)
    return None

  @staticmethod
  def _validate_still(still: Any) -> int | None:
    """The seconds between two pictures the panel asked for, None for the video."""
    if still is None:
      return None
    if (isinstance(still, bool) or not isinstance(still, int)
        or not CAMERA_STILL_EVERY_MIN_S <= still <= CAMERA_STILL_EVERY_MAX_S):
      raise ValueError("camera_invalid_stream_request")
    return still

  @staticmethod
  def _validate_quality(quality: Any) -> int | None:
    """The JPEG quality the panel asked for, None for the Bridge's own."""
    if quality is None:
      return None
    if isinstance(quality, bool):
      raise ValueError("camera_invalid_stream_request")
    try:
      quality = int(quality)
    except (TypeError, ValueError) as err:
      raise ValueError("camera_invalid_stream_request") from err
    if quality < CAMERA_JPEG_QUALITY_MIN or quality > CAMERA_JPEG_QUALITY_MAX:
      raise ValueError("camera_invalid_stream_request")
    return quality

  @staticmethod
  def _validate_stream_request(
    width: int, height: int, fps: int, view: str = "popup"
  ) -> tuple[int, int, int]:
    """Validate a P4 popup format without relying on a device model name."""
    try:
      width = int(width)
      height = int(height)
      fps = int(fps)
    except (TypeError, ValueError) as err:
      raise ValueError("camera_invalid_stream_request") from err

    if view == "full":
      size_ok = (
        CAMERA_FULL_MIN_SIDE <= width <= CAMERA_FULL_MAX_SIDE
        and CAMERA_FULL_MIN_SIDE <= height <= CAMERA_FULL_MAX_SIDE
        and width % 16 == 0
        and height % 16 == 0
        and width * height <= CAMERA_FULL_MAX_PIXELS
      )
    else:
      size_ok = (
        CAMERA_STREAM_MIN_WIDTH <= width <= CAMERA_STREAM_WIDTH
        and CAMERA_STREAM_MIN_HEIGHT <= height <= CAMERA_STREAM_HEIGHT
        and width % 2 == 0
        and height % 2 == 0
        and width * height <= CAMERA_STREAM_MAX_PIXELS
        and abs(width * 9 - height * 16) <= 16
      )
    if not size_ok or fps < 1 or fps > CAMERA_STREAM_MAX_FPS:
      raise ValueError("camera_invalid_stream_request")
    return width, height, fps

  def pick_frame(self, device_id: str, entity_id: str, frame: bytes | None) -> bool:
    """Show this frame of the camera's history on the panel's running stream;
    None goes back to the camera's newest picture."""
    session = self._panel_sessions.get(device_id)
    if session is None or session.entity_id != entity_id or not session.has_history:
      return False
    session.picked_frame = frame
    session.flush_next_frame = True
    return True

  async def async_stop_device(self, device_id: str) -> None:
    """Revoke a pending session and terminate its active FFmpeg process."""
    process: asyncio.subprocess.Process | None = None
    stop_event: asyncio.Event | None = None
    async with self._lock:
      token = self._device_tokens.pop(device_id, None)
      if token:
        self._sessions.pop(token, None)
      self._panel_sessions.pop(device_id, None)
      process = self._processes.pop(device_id, None)
      stop_event = self._stop_events.pop(device_id, None)
    if stop_event:
      stop_event.set()
    if process and process.returncode is None:
      process.terminate()
      try:
        await asyncio.wait_for(process.wait(), timeout=2.0)
      except TimeoutError:
        process.kill()
        await process.wait()

  async def async_take_session(self, token: str) -> CameraStreamSession | None:
    """Consume a session token so it cannot be reused."""
    async with self._lock:
      self._drop_expired_sessions_locked()
      session = self._sessions.pop(token, None)
      if session and self._device_tokens.get(session.device_id) == token:
        self._device_tokens.pop(session.device_id, None)
      return session

  async def async_register_process(
    self, device_id: str, process: asyncio.subprocess.Process
  ) -> None:
    """Register the active process after terminating a stale one."""
    stale: asyncio.subprocess.Process | None = None
    async with self._lock:
      stale = self._processes.get(device_id)
      self._processes[device_id] = process
    if stale and stale is not process and stale.returncode is None:
      stale.terminate()

  async def async_forget_process(
    self, device_id: str, process: asyncio.subprocess.Process
  ) -> None:
    """Forget a process only if it is still the current one."""
    async with self._lock:
      if self._processes.get(device_id) is process:
        self._processes.pop(device_id, None)

  async def async_forget_stop_event(
    self, device_id: str, stop_event: asyncio.Event
  ) -> None:
    """Forget a completed TCP client without touching a newer session."""
    async with self._lock:
      if self._stop_events.get(device_id) is stop_event:
        self._stop_events.pop(device_id, None)

  def _drop_expired_sessions_locked(self) -> None:
    now = time.monotonic()
    expired = [
      token for token, session in self._sessions.items()
      if session.expires_at <= now
    ]
    for token in expired:
      session = self._sessions.pop(token)
      if self._device_tokens.get(session.device_id) == token:
        self._device_tokens.pop(session.device_id, None)
      if self._stop_events.get(session.device_id) is session.stop_event:
        self._stop_events.pop(session.device_id, None)
      session.stop_event.set()


class CameraStreamConnection:
  """Serve JPEG frames with receiver-controlled 8 KiB flow control."""

  def __init__(self, manager: CameraStreamManager) -> None:
    self._manager = manager

  async def async_handle(
    self,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
  ) -> None:
    """Authenticate one single-use camera connection and run its stream."""
    peer = writer.get_extra_info("peername")
    session: CameraStreamSession | None = None
    try:
      raw_request = await asyncio.wait_for(
        reader.readline(),
        timeout=CAMERA_STREAM_HANDSHAKE_TIMEOUT_SECONDS,
      )
      if len(raw_request) > 256 or not raw_request.endswith(b"\n"):
        raise ValueError("camera_invalid_handshake")
      request = raw_request.decode("ascii", errors="strict").strip()
      if is_upload_handshake(request):
        # A panel uploading its own camera; the registry validates the
        # session/token and runs the acknowledged receive loop.
        await self._manager.local_camera_uploads.async_handle_upload(
          request,
          reader,
          writer,
          peer,
        )
        return
      if request.startswith(AUDIO_STREAM_REQUEST_PREFIX):
        # A panel's speaker fetching its clip as PCM.
        await self._manager.audio_streams.async_handle(
          request,
          reader,
          writer,
          peer,
        )
        return
      if not request.startswith(CAMERA_STREAM_REQUEST_PREFIX):
        raise ValueError("camera_invalid_handshake")
      token = request[len(CAMERA_STREAM_REQUEST_PREFIX):].strip()
      if not token or any(char.isspace() for char in token):
        raise ValueError("camera_invalid_handshake")

      session = await self._manager.async_take_session(token)
      if session is None:
        writer.write(CAMERA_STREAM_HELLO_STRUCT.pack(
          CAMERA_STREAM_HELLO_MAGIC,
          1,
          CAMERA_STREAM_CHUNK_BYTES,
        ))
        await writer.drain()
        return

      transport_socket = writer.get_extra_info("socket")
      if transport_socket is not None:
        with suppress(OSError):
          transport_socket.setsockopt(
            socket.IPPROTO_TCP,
            socket.TCP_NODELAY,
            1,
          )
        with suppress(OSError):
          # Room for every chunk in flight: an 8 KB buffer under four 8 KB
          # chunks made each write wait for the previous one (b318).
          transport_socket.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_SNDBUF,
            getattr(session, "chunk_bytes", CAMERA_STREAM_CHUNK_BYTES)
            * max(1, getattr(session, "window", 1)),
          )

      writer.write(CAMERA_STREAM_HELLO_STRUCT.pack(
        CAMERA_STREAM_HELLO_MAGIC,
        0,
        getattr(session, "chunk_bytes", CAMERA_STREAM_CHUNK_BYTES),
      ))
      await writer.drain()
      await self._async_stream(session, reader, writer)
    except (
      asyncio.IncompleteReadError,
      ConnectionResetError,
      BrokenPipeError,
      asyncio.TimeoutError,
    ):
      _LOGGER.debug(
        "HomeTiles camera TCP client disconnected during handshake/stream (%s)",
        peer,
      )
    except UnicodeError:
      _LOGGER.warning("HomeTiles camera invalid TCP handshake from %s", peer)
    except ValueError as err:
      _LOGGER.warning(
        "HomeTiles camera rejected TCP handshake from %s: %s",
        peer,
        err,
      )
    except asyncio.CancelledError:
      raise
    except Exception:
      _LOGGER.exception("HomeTiles camera TCP connection failed (%s)", peer)
    finally:
      if session is not None and not session.stop_event.is_set():
        session.stop_event.set()
        await self._manager.async_forget_stop_event(
          session.device_id,
          session.stop_event,
        )
      writer.close()
      with suppress(BrokenPipeError, ConnectionResetError):
        await writer.wait_closed()

  @staticmethod
  async def _async_send_control(
    writer: asyncio.StreamWriter,
    message_type: int,
    sequence: int,
  ) -> None:
    writer.write(CAMERA_STREAM_FRAME_STRUCT.pack(
      CAMERA_STREAM_FRAME_MAGIC,
      message_type,
      sequence,
      0,
    ))
    await writer.drain()

  @staticmethod
  async def _async_send_frame(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    sequence: int,
    jpeg: bytes,
    window: int = 1,
    chunk_bytes: int = CAMERA_STREAM_CHUNK_BYTES,
    pending: deque[tuple[int, int]] | None = None,
  ) -> CameraFrameSendMetrics:
    """Send one JPEG with at most `window` unacknowledged chunks.

    With the connection's `pending` queue the next frame starts while this
    frame's last chunks are still unacknowledged, instead of one idle round
    trip per frame; without it the frame ends fully acknowledged.
    """
    transport_started = time.monotonic()
    drain_seconds = 0.0
    ack_wait_seconds = 0.0
    max_ack_wait_seconds = 0.0
    chunks = 0
    writer.write(CAMERA_STREAM_FRAME_STRUCT.pack(
      CAMERA_STREAM_FRAME_MAGIC,
      CAMERA_STREAM_MESSAGE_FRAME,
      sequence,
      len(jpeg),
    ))
    drain_started = time.monotonic()
    await writer.drain()
    drain_seconds += time.monotonic() - drain_started

    frame_only = pending is None
    # (sequence, chunk end) sent and not acknowledged yet, oldest first.
    queue: deque[tuple[int, int]] = deque() if pending is None else pending
    sent = 0
    while sent < len(jpeg) or (frame_only and queue):
      if sent < len(jpeg) and len(queue) < window:
        chunk_end = min(len(jpeg), sent + chunk_bytes)
        writer.write(jpeg[sent:chunk_end])
        drain_started = time.monotonic()
        await writer.drain()
        drain_seconds += time.monotonic() - drain_started
        queue.append((sequence, chunk_end))
        sent = chunk_end
        chunks += 1
        continue
      ack_started = time.monotonic()
      raw_ack = await asyncio.wait_for(
        reader.readexactly(CAMERA_STREAM_ACK_STRUCT.size),
        timeout=CAMERA_STREAM_ACK_TIMEOUT_SECONDS,
      )
      ack_elapsed = time.monotonic() - ack_started
      ack_wait_seconds += ack_elapsed
      max_ack_wait_seconds = max(
        max_ack_wait_seconds,
        ack_elapsed,
      )
      magic, ack_sequence, ack_bytes = CAMERA_STREAM_ACK_STRUCT.unpack(
        raw_ack
      )
      expected_sequence, expected_bytes = queue[0]
      if (
        magic != CAMERA_STREAM_ACK_MAGIC
        or ack_sequence != expected_sequence
        or ack_bytes != expected_bytes
      ):
        raise ValueError("camera_invalid_ack")
      queue.popleft()
    return CameraFrameSendMetrics(
      chunks=chunks,
      drain_seconds=drain_seconds,
      ack_wait_seconds=ack_wait_seconds,
      max_ack_wait_seconds=max_ack_wait_seconds,
      transport_seconds=time.monotonic() - transport_started,
    )

  async def _async_feed_camera_images(
    self,
    session: CameraStreamSession,
    process: asyncio.subprocess.Process,
  ) -> None:
    """Feed HA still images to FFmpeg for cameras without stream_source().

    Exactly one image request is in flight at a time. The next one starts as
    soon as the previous one answers, at most at the session rate (bounded by
    CAMERA_STILL_MAX_FPS), so a fast camera reaches that rate while a slow
    one (BambuLab snapshots take seconds) keeps its own pace. Each new image
    is written once; while a request is pending, the previous frame is
    repeated every CAMERA_STILL_REPEAT_SECONDS so FFmpeg keeps emitting.
    """
    if process.stdin is None or session.first_image is None:
      return

    # After an FFmpeg restart, resume from the newest still image instead of
    # the snapshot taken when the popup opened.
    frame = session.latest_image or session.first_image
    # A history's first picture at once: FFmpeg would hold it for the first
    # repeat (measured: 23 ms instead of 505 ms).
    if session.has_history:
      session.flush_next_frame = True
    request_interval = 1.0 / max(1, min(session.fps, CAMERA_STILL_MAX_FPS))
    still_every = getattr(session, "still_every", None)
    if still_every is not None:
      request_interval = float(still_every)
    failures = 0
    image_task: asyncio.Task | None = None
    request_started = 0.0
    next_request_at = time.monotonic()
    measure_started = next_request_at
    completed = 0
    new_frames = 0
    failed = 0
    fetch_seconds = 0.0
    try:
      while process.returncode is None:
        process.stdin.write(frame)
        if session.flush_next_frame:
          session.flush_next_frame = False
          process.stdin.write(frame)
        await process.stdin.drain()
        repeat_at = time.monotonic() + (
          CAMERA_HISTORY_REPEAT_SECONDS if session.has_history else CAMERA_STILL_REPEAT_SECONDS
        )

        new_frame: bytes | None = None
        while new_frame is None and process.returncode is None:
          now = time.monotonic()
          picked = session.picked_frame
          if picked is not None and picked != frame:
            new_frame = picked
            break
          # Back on the newest picture: at once, not after the slow rhythm below.
          if picked is None and next_request_at > now + request_interval:
            next_request_at = now
          # While a frame of the history is shown the camera is still asked now
          # and then, so new frames reach the time bar; the answer is not shown.
          if image_task is None and now >= next_request_at and (picked is None or session.has_history):
            request_started = now
            next_request_at = now + (request_interval if picked is None else CAMERA_PICKED_REFRESH_SECONDS)
            # Full-size image on purpose, see async_create_session: up to
            # 10 fetches per second must not rescale on the event loop.
            image_task = self._manager.hass.async_create_task(
              self._manager._async_get_still(session.entity_id, 5) if still_every is None
              else self._manager._async_get_still_of_now(session.entity_id, 10),
              f"HomeTiles camera refresh {session.entity_id}",
            )
          # Without a request ahead (a picked frame) only the repeat wakes it.
          wake_at = repeat_at if image_task is not None else min(repeat_at, next_request_at)
          timeout = wake_at - time.monotonic()
          if session.has_history:
            timeout = min(timeout, CAMERA_PICK_POLL_SECONDS)
          if image_task is not None:
            if timeout > 0:
              await asyncio.wait((image_task,), timeout=timeout)
          elif timeout > 0:
            await asyncio.sleep(timeout)

          if image_task is not None and image_task.done():
            task, image_task = image_task, None
            completed += 1
            fetch_seconds += time.monotonic() - request_started
            content = b""
            error: Exception | None = None
            try:
              image = task.result()
              content = bytes(image.content) if image.content else b""
            except asyncio.CancelledError:
              raise
            except Exception as err:
              error = err
            if content:
              failures = 0
              # An unchanged image is not a new frame; the repeat covers it.
              # A frame the panel picked meanwhile stays.
              if content != frame and session.picked_frame is None:
                new_frame = content
                new_frames += 1
            else:
              failures += 1
              failed += 1
              # A camera that fails fast must not exhaust the failure limit
              # at the full still rate.
              next_request_at = max(
                next_request_at,
                request_started + CAMERA_STILL_RETRY_SECONDS,
              ) if still_every is None else request_started + min(request_interval, CAMERA_STILL_EVERY_RETRY_S)
              _LOGGER.debug(
                "HomeTiles camera image refresh failed for %s (%d/%d): %s",
                session.entity_id,
                failures,
                CAMERA_IMAGE_FAILURE_LIMIT,
                error if error is not None else "empty image",
              )
            if failures >= CAMERA_IMAGE_FAILURE_LIMIT:
              _LOGGER.warning(
                "HomeTiles camera image source stopped responding: %s",
                session.entity_id,
              )
              return

            elapsed = time.monotonic() - measure_started
            if (
              not session.still_rate_logged
              and elapsed >= CAMERA_STREAM_DIAGNOSTIC_INTERVAL_SECONDS
            ):
              session.still_rate_logged = True
              _LOGGER.info(
                "[CameraDiag] %s still=%.1f fps new=%.1f fps "
                "fetch=%.1f ms/image failed=%d cap=%d fps",
                session.entity_id,
                completed / elapsed,
                new_frames / elapsed,
                fetch_seconds * 1000.0 / completed,
                failed,
                round(1.0 / request_interval),
              )

          if time.monotonic() >= repeat_at:
            break

        if new_frame is not None:
          frame = new_frame
          session.latest_image = frame
          if session.has_history:
            session.flush_next_frame = True
    except (BrokenPipeError, ConnectionResetError):
      pass
    finally:
      if image_task and image_task.done():
        # The image can arrive in the same loop turn the feeder stops. It is
        # still the newest one, and an FFmpeg restart resumes from it.
        with suppress(asyncio.CancelledError, Exception):
          image = image_task.result()
          content = bytes(image.content) if image.content else b""
          if content:
            session.latest_image = content
      elif image_task:
        image_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
          await image_task
      if process.stdin and not process.stdin.is_closing():
        process.stdin.close()
        with suppress(BrokenPipeError, ConnectionResetError):
          await process.stdin.wait_closed()

  def _renew_live_viewer(self, session: CameraStreamSession) -> Any:
    """Move the popup's viewer lease to a reloaded panel camera's stream.

    session.live always names the stream whose viewer lease this popup
    holds; the swap is synchronous, so the lease is never lost or doubled.
    """
    live = session.live
    if live is None or not live.closed:
      return live
    replacement = self._manager.live_camera_stream(session.entity_id)
    if replacement is None or replacement is live:
      return live
    replacement.acquire()
    live.release()
    session.live = replacement
    _LOGGER.info(
      "HomeTiles camera popup moved to the reloaded live stream: %s",
      session.entity_id,
    )
    return replacement

  async def _async_feed_live_frames(
    self,
    session: CameraStreamSession,
    process: asyncio.subprocess.Process,
  ) -> None:
    """Feed another HomeTiles panel's live camera upload to FFmpeg.

    Each new live frame is written once, at most at the session cadence.
    Until the first live frame arrives, or while the upload pauses, the
    previous frame is repeated every CAMERA_STILL_REPEAT_SECONDS so FFmpeg
    keeps emitting. After LIVE_FRAME_WAIT_S without a live frame, snapshots are
    fetched in the background like for any still-image camera.
    """
    live = session.live
    if process.stdin is None or session.first_image is None or live is None:
      return

    # After an FFmpeg restart, resume from the newest fresh live frame, or
    # the newest frame already fed, instead of the snapshot taken when the
    # popup opened.
    frame = live.latest() or session.latest_image or session.first_image
    generation = live.generation
    frame_interval = 1.0 / max(1, session.fps)
    idle_interval = CAMERA_STILL_REPEAT_SECONDS
    last_live_at = time.monotonic()
    failures = 0
    image_task: asyncio.Task | None = None
    try:
      while process.returncode is None:
        process.stdin.write(frame)
        await process.stdin.drain()
        written_at = time.monotonic()

        live_frame: bytes | None = None
        if live.closed:
          # A reloaded panel camera entity provides a new live stream.
          live = self._renew_live_viewer(session)
          generation = live.generation
        if live.closed:
          await asyncio.sleep(idle_interval)
        else:
          # Wakes on the next upload and is bounded, so it never blocks.
          live_frame = await live.async_next_frame(frame, idle_interval, generation)
        if live.generation != generation:
          # The panel ended its live view on its display: end this popup's
          # stream instead of freezing or falling back to snapshots.
          session.ended_by_panel = True
          _LOGGER.info("HomeTiles camera popup ended by the panel: %s", session.entity_id)
          break
        if live_frame is not None:
          frame = live_frame
          session.latest_image = frame
          last_live_at = time.monotonic()
          failures = 0
        elif (
          image_task is None
          and time.monotonic() - last_live_at >= LIVE_FRAME_WAIT_S
        ):
          image_task = self._manager.hass.async_create_task(
            async_get_image(
              self._manager.hass,
              session.entity_id,
              timeout=5,
              width=upright_size(session)[0],
              height=upright_size(session)[1],
            ),
            f"HomeTiles camera refresh {session.entity_id}",
          )

        if image_task is not None and image_task.done():
          task, image_task = image_task, None
          # Live frames resumed meanwhile win over a late snapshot, and a
          # late snapshot failure does not count against them.
          live_paused = time.monotonic() - last_live_at >= LIVE_FRAME_WAIT_S
          try:
            image = task.result()
            if not image.content:
              if live_paused:
                failures += 1
            elif live_paused:
              frame = bytes(image.content)
              session.latest_image = frame
              failures = 0
          except asyncio.CancelledError:
            raise
          except Exception as err:
            if live_paused:
              failures += 1
            _LOGGER.debug(
              "HomeTiles camera image refresh failed for %s (%d/%d): %s",
              session.entity_id,
              failures,
              CAMERA_IMAGE_FAILURE_LIMIT,
              err,
            )
        if failures >= CAMERA_IMAGE_FAILURE_LIMIT:
          _LOGGER.warning(
            "HomeTiles camera image source stopped responding: %s",
            session.entity_id,
          )
          break

        remaining = frame_interval - (time.monotonic() - written_at)
        if remaining > 0:
          await asyncio.sleep(remaining)
    except (BrokenPipeError, ConnectionResetError):
      pass
    finally:
      if image_task:
        image_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
          await image_task
      if process.stdin and not process.stdin.is_closing():
        process.stdin.close()
        with suppress(BrokenPipeError, ConnectionResetError):
          await process.stdin.wait_closed()

  async def _async_log_ffmpeg_stderr(
    self,
    session: CameraStreamSession,
    process: asyncio.subprocess.Process,
    image_mode: bool,
    watch_lag: bool = False,
  ) -> float | None:
    """Drain FFmpeg stderr and expose useful diagnostics for still cameras.

    With watch_lag, FFmpeg's -progress reports are compared with the wall
    clock. When FFmpeg falls too far behind the live stream it is stopped,
    and the lag in seconds is returned so the caller restarts it at the
    live position.
    """
    if process.stderr is None:
      return None
    guard = (
      CameraStreamLagGuard(CAMERA_STREAM_MAX_LAG_SECONDS) if watch_lag else None
    )
    report: dict[str, str] = {}
    outputs = False
    while line := await process.stderr.readline():
      message = line.decode(errors="replace").strip()
      if not message:
        continue
      key, separator, value = message.partition("=")
      if separator and (
        key in CAMERA_FFMPEG_PROGRESS_KEYS or key.startswith("stream_")
      ):
        report[key] = value.strip()
        if key != "progress":
          continue
        try:
          frame = int(report.get("frame", "0"))
          out_time = int(report.get("out_time_us", "")) / 1_000_000.0
        except ValueError:
          frame, out_time = 0, 0.0  # out_time_us=N/A before the first frame
        report = {}
        if guard is not None and guard.update(
          frame, out_time, time.monotonic()
        ):
          process.terminate()
          return guard.lag_seconds
        continue
      if image_mode:
        _LOGGER.warning(
          "HomeTiles camera FFmpeg (%s): %s",
          session.entity_id,
          message,
        )
      elif "[info]" in message:
        # Its name for the camera is in there, with the password.
        outputs = outputs or "Output #" in message
        if outputs and (found := CAMERA_OUTPUT_RATE.search(message)):
          self._manager.note_frame_rate(
            session.entity_id, float(found[1]) * (1000 if found[2] else 1)
          )
      else:
        _LOGGER.debug(
          "HomeTiles camera FFmpeg warning (%s)",
          session.entity_id,
        )
    return None

  @staticmethod
  def _ffmpeg_command(
    ffmpeg_binary: str,
    session: CameraStreamSession,
    jpeg_quality: int,
    other: CameraStreamSession | None = None,
    other_url: str | None = None,
    rate: float | None = None,
  ) -> list[str]:
    """Build the FFmpeg command that turns the camera into JPEG frames.

    With `other`, a direct stream's other view, its frames go to `other_url`
    beside the ones on stdout: the camera is received, decoded and thinned
    once, only scaling and encoding run twice. `rate`: what FFmpeg takes the
    camera's frame rate for; with it pictures are compressed by their content
    where the view has that (held_pictures), else all at `jpeg_quality`.
    """
    image_mode = session.source is None
    command = [ffmpeg_binary, "-hide_banner", "-loglevel", "warning" if image_mode else "level+info"]
    if image_mode:
      command.extend([
        # image2pipe otherwise probes roughly twelve JPEGs before producing
        # output. At low fps that otherwise leaves the P4 waiting for seconds.
        "-probesize", "32",
        "-analyzeduration", "0",
        "-f", "image2pipe",
        "-framerate", str(session.fps),
        "-vcodec", "mjpeg",
        "-i", "pipe:0",
      ])
    else:
      assert session.source is not None
      # Progress reports on stderr let the lag guard see whether FFmpeg
      # keeps up with the live stream.
      command.extend(["-nostats", "-progress", "pipe:2"])
      if session.source.lower().startswith("rtsp"):
        # No "-flags low_delay": it forces a single decoding thread.
        command.extend([
          "-rtsp_transport", "tcp",
          "-fflags", "nobuffer",
          "-probesize", "32",
          "-analyzeduration", "0",
          "-max_delay", "0",
          "-timeout", "5000000",
        ])
      command.extend(["-threads", str(CAMERA_STREAM_DECODE_THREADS)])
      command.extend(["-i", session.source])
    thinning = ""
    scale_flags = ""
    if not image_mode:
      # Scaling runs on one thread and was the larger part of the work: every
      # frame of a 60 FPS source was scaled before the rate cap dropped most
      # of them. Keep only the first frame of each 1/fps slot first, which
      # never repeats a frame of a slower source. The area scaler is the
      # cheapest of the sharp ones for this large reduction.
      thinning = (
        "select='isnan(prev_selected_t)"
        f"+gt(floor(t*{session.fps}),floor(prev_selected_t*{session.fps}))',"
      )
      scale_flags = ":flags=area"

    def quality(view: CameraStreamSession) -> list[str]:
      pictures = held_pictures(view)
      bits = int(pictures.max_bytes * 8 * rate) if pictures and rate else 0
      if not 0 < bits <= CAMERA_HELD_MAX_BITS:
        return ["-q:v", str(jpeg_quality)]
      # One picture may be half as large again; the next ones make up for it.
      room = str(pictures.max_bytes * 12)
      return [
        "-b:v", str(bits),
        "-maxrate", str(bits),
        "-bufsize", room,
        "-rc_init_occupancy", room,
        "-qmin", str(pictures.quality),
        "-qmax", str(pictures.worst),
        # What the encoder itself goes by.
        "-lmin", f"{pictures.quality}*QP2LAMBDA",
        "-lmax", f"{pictures.worst}*QP2LAMBDA",
      ]

    def output(url: str, view: CameraStreamSession) -> list[str]:
      options = [
        "-an",
        "-pix_fmt", "yuvj420p",
        "-color_range", "pc",
        "-colorspace", "smpte170m",
        "-color_primaries", "smpte170m",
        "-color_trc", "smpte170m",
        "-c:v", "mjpeg",
        "-threads:v", "1",
        *quality(view),
      ]
      if not image_mode:
        # The select filter above already keeps at most one frame per 1/fps
        # slot; pass those through unchanged. -fpsmax repeated frames: with
        # the short probe FFmpeg never learns the source rate, so the cap
        # became a constant output rate and a 20 FPS OBS stream reached the
        # panel as 30 FPS with every third frame a copy (until v0.9.4b13),
        # which also made the picture stutter. Duplicates waste ESP decode time and
        # make the on-device counter look faster than the real video.
        options.extend(["-fps_mode", "passthrough"])
      options.extend([
        "-flush_packets", "1",
        "-f", "image2pipe",
        url,
      ])
      return options

    filters = _view_filters(session, scale_flags)
    if other is None or other_url is None:
      command.extend(["-map", "0:v:0", "-vf", thinning + filters])
      command.extend(output("pipe:1", session))
      return command
    command.extend([
      "-filter_complex",
      f"[0:v:0]{thinning}split=2[in0][in1];"
      f"[in0]{filters}[out0];"
      f"[in1]{_view_filters(other, scale_flags)}[out1]",
      "-map", "[out0]",
      *output("pipe:1", session),
      "-map", "[out1]",
      *output(other_url, other),
    ])
    return command

  async def _async_read_latest_jpeg_frames(
    self,
    session: CameraStreamSession,
    process: asyncio.subprocess.Process,
    frames: asyncio.Queue[bytes | None],
    diagnostics: CameraStreamDiagnostics,
  ) -> int:
    """Drain FFmpeg continuously and retain at most the newest JPEG frame."""
    assert process.stdout is not None
    parser = JpegFrameParser()
    dropped = 0
    sent: bytes | None = None
    sent_at = 0.0
    try:
      while (
        not session.stop_event.is_set()
        and (chunk := await process.stdout.read(16 * 1024))
      ):
        for jpeg in parser.feed(chunk):
          diagnostics.note_parsed(jpeg)
          if session.has_history:
            now = time.monotonic()
            if jpeg == sent and now - sent_at < CAMERA_HISTORY_KEEPALIVE_SECONDS:
              continue
            sent, sent_at = jpeg, now
          if frames.full():
            with suppress(asyncio.QueueEmpty):
              frames.get_nowait()
              dropped += 1
              diagnostics.note_dropped()
          frames.put_nowait(jpeg)
    finally:
      # Wake the frame writer even when FFmpeg exits without another frame.
      if frames.full():
        with suppress(asyncio.QueueEmpty):
          frames.get_nowait()
      frames.put_nowait(None)
    return dropped

  async def _async_stream(
    self,
    session: CameraStreamSession,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
  ) -> None:
    """Transcode and send the newest frame using acknowledged chunks."""
    ffmpeg_binary = get_ffmpeg_manager(self._manager.hass).binary
    image_mode = session.source is None
    live = session.live if image_mode else None
    # A live panel upload is video, so it uses the direct-stream JPEG budget.
    # A panel that names its own quality gets it either way.
    jpeg_quality = getattr(session, "jpeg_quality", None) or (
      CAMERA_STILL_JPEG_QUALITY
      if image_mode and live is None
      else CAMERA_STREAM_JPEG_QUALITY
    )

    held = held_pictures(session)

    sent = 0
    sent_frame_once = False
    sequence = 0
    diagnostics = CameraStreamDiagnostics(session.entity_id)
    # Chunks of this connection in flight across frames (_async_send_frame).
    pending_chunks: deque[tuple[int, int]] = deque()

    async def send_jpeg(jpeg: bytes) -> None:
      nonlocal sequence, sent, sent_frame_once
      sequence = (sequence + 1) & 0xFFFFFFFF
      send_metrics = await self._async_send_frame(
        reader,
        writer,
        sequence,
        jpeg,
        window=getattr(session, "window", 1),
        chunk_bytes=getattr(session, "chunk_bytes", CAMERA_STREAM_CHUNK_BYTES),
        pending=pending_chunks,
      )
      diagnostics.note_sent(jpeg, send_metrics)
      diagnostics.maybe_log()
      if not sent_frame_once:
        sent_frame_once = True
        _LOGGER.info(
          "HomeTiles camera first JPEG frame sent "
          "(%s, %d bytes, first_parsed=%.1f ms, first_sent=%.1f ms)",
          session.entity_id,
          len(jpeg),
          diagnostics.first_parsed_ms or 0.0,
          diagnostics.first_sent_ms or 0.0,
        )
      sent += len(jpeg)

    if live is not None:
      # The popup is a live viewer for exactly this stream's lifetime; the
      # outer finally releases it on every exit path.
      live.acquire()
    try:
      _LOGGER.info(
        "HomeTiles camera acknowledged TCP client connected "
        "(%s, mode=%s, fps=%d, chunk=%d, window=%d, jpeg_q=%s)",
        session.entity_id,
        "live" if live is not None else "image" if image_mode else "stream",
        session.fps,
        getattr(session, "chunk_bytes", CAMERA_STREAM_CHUNK_BYTES),
        getattr(session, "window", 1),
        jpeg_quality if held is None or not self._manager.frame_rate(session.entity_id)
        else f"{held.quality} to {held.worst}, about {held.max_bytes // 1024} KB at most",
      )
      await self._async_send_control(
        writer,
        CAMERA_STREAM_MESSAGE_FLUSH,
        sequence,
      )
      if not image_mode:
        # Direct streams: every panel with the same camera, size and rate
        # shares one FFmpeg pipeline instead of decoding it once per panel.
        broadcast, viewer = self._manager.join_broadcast(
          session, ffmpeg_binary, jpeg_quality, diagnostics
        )
        if len(broadcast.viewers) > 1:
          _LOGGER.info(
            "HomeTiles camera %s joins the running stream (%d panels)",
            session.entity_id,
            len(broadcast.viewers),
          )
        stop_waiter = self._manager.hass.async_create_task(
          session.stop_event.wait(),
          f"HomeTiles camera viewer stop {session.entity_id}",
        )
        stop_waiter.add_done_callback(lambda _task: viewer.close())
        try:
          while (item := await viewer.frames.get()) is not None:
            if item is _STREAM_RESTARTED:
              await self._async_send_control(
                writer,
                CAMERA_STREAM_MESSAGE_FLUSH,
                sequence,
              )
              continue
            await send_jpeg(item)
        finally:
          stop_waiter.cancel()
          self._manager.leave_broadcast(broadcast, viewer)
        return
      reconnect_attempt = 0
      while not session.stop_event.is_set():
        feeder: asyncio.Task[None] | None = None
        stderr_task: asyncio.Task[float | None] | None = None
        frame_reader: asyncio.Task[int] | None = None
        process: asyncio.subprocess.Process | None = None
        frames_this_process = 0
        dropped_frames = 0
        command = self._ffmpeg_command(ffmpeg_binary, session, jpeg_quality)
        try:
          process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE
            if image_mode
            else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
          )
          if session.stop_event.is_set():
            process.terminate()
            await process.wait()
            break
          await self._manager.async_register_process(
            session.device_id, process
          )
          stderr_task = self._manager.hass.async_create_task(
            self._async_log_ffmpeg_stderr(session, process, image_mode),
            f"HomeTiles camera FFmpeg log {session.entity_id}",
          )
          if live is not None:
            feeder = self._manager.hass.async_create_task(
              self._async_feed_live_frames(session, process),
              f"HomeTiles camera live frames {session.entity_id}",
            )
          elif image_mode:
            feeder = self._manager.hass.async_create_task(
              self._async_feed_camera_images(session, process),
              f"HomeTiles camera images {session.entity_id}",
            )
          latest_frames: asyncio.Queue[bytes | None] = asyncio.Queue(
            maxsize=1
          )
          frame_reader = self._manager.hass.async_create_task(
            self._async_read_latest_jpeg_frames(
              session,
              process,
              latest_frames,
              diagnostics,
            ),
            f"HomeTiles camera latest-frame reader {session.entity_id}",
          )
          while not session.stop_event.is_set():
            jpeg = await latest_frames.get()
            if jpeg is None:
              break
            await send_jpeg(jpeg)
            frames_this_process += 1
          if frame_reader:
            dropped_frames = await frame_reader
        except (ConnectionResetError, BrokenPipeError):
          raise
        except asyncio.CancelledError:
          raise
        except Exception:
          _LOGGER.exception(
            "HomeTiles camera source process failed (%s)",
            session.entity_id,
          )
        finally:
          if feeder:
            feeder.cancel()
            with suppress(asyncio.CancelledError):
              await feeder
          if frame_reader and not frame_reader.done():
            frame_reader.cancel()
            with suppress(asyncio.CancelledError):
              await frame_reader
          if process and process.returncode is None:
            process.terminate()
            try:
              await asyncio.wait_for(process.wait(), timeout=2.0)
            except TimeoutError:
              process.kill()
              await process.wait()
          if stderr_task:
            with suppress(asyncio.CancelledError):
              await stderr_task
          if process:
            await self._manager.async_forget_process(
              session.device_id, process
            )
          if dropped_frames:
            _LOGGER.debug(
              "HomeTiles camera dropped %d superseded JPEG frames (%s)",
              dropped_frames,
              session.entity_id,
            )

        if session.stop_event.is_set():
          break
        reconnect_attempt = (
          0 if frames_this_process else min(reconnect_attempt + 1, 4)
        )
        retry_delay = min(2.0, 0.25 * (2 ** reconnect_attempt))
        _LOGGER.warning(
          "HomeTiles camera source ended; reconnecting %s in %.2fs",
          session.entity_id,
          retry_delay,
        )
        await self._async_send_control(
          writer,
          CAMERA_STREAM_MESSAGE_FLUSH,
          sequence,
        )
        try:
          await asyncio.wait_for(
            session.stop_event.wait(), timeout=retry_delay
          )
        except TimeoutError:
          pass
    except TimeoutError:
      # The only way the Bridge itself ends a running stream; the panel then
      # shows "Stream connection ended".
      _LOGGER.warning(
        "HomeTiles camera %s: the panel acknowledged nothing for %.0f s; "
        "stream ended",
        session.entity_id,
        CAMERA_STREAM_ACK_TIMEOUT_SECONDS,
      )
    except (
      asyncio.IncompleteReadError,
      ConnectionResetError,
      BrokenPipeError,
      asyncio.CancelledError,
    ):
      _LOGGER.debug(
        "HomeTiles camera acknowledged TCP client disconnected "
        "(%s, %d JPEG bytes)",
        session.entity_id,
        sent,
      )
    except Exception:
      _LOGGER.exception(
        "HomeTiles camera TCP/FFmpeg pipeline failed (%s, %d bytes)",
        session.entity_id,
        sent,
      )
    finally:
      if live is not None:
        # session.live is the stream currently leased; the feeder may have
        # moved the lease to a reloaded panel camera's stream.
        session.live.release()
      diagnostics.maybe_log(force=True)
      session.stop_event.set()
      await self._manager.async_forget_stop_event(
        session.device_id, session.stop_event
      )
      on_panel_end = getattr(session, "on_panel_end", None)
      if getattr(session, "ended_by_panel", False) and on_panel_end is not None:
        # After the TCP stream closed, so the popup ends on the neutral
        # "stream stopped" instead of a connection error.
        await asyncio.sleep(CAMERA_PANEL_END_STATUS_DELAY_S)
        try:
          await on_panel_end()
        except Exception as err:  # noqa: BLE001 - MQTT errors are HA-specific
          _LOGGER.debug("HomeTiles camera stop notice failed: %s", err)
