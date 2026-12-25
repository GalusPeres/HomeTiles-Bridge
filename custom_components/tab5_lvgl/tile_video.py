"""Live video on a Camera tile (docs-dev/images.md in the firmware repository).

A linked panel subscribes to the tile's picture topic with ``/live`` at its
end while that tile is on screen. The camera's own stream then runs through
the same shared FFmpeg as the popup's, in the tile's size, and the panel gets
its pictures on that topic, not retained, in the message of every other
picture.

The panel sets the pace: after each picture it has shown, or thrown away for
a newer one, it publishes the picture topic on ``{base}/stat/tile_video``. At
most WINDOW pictures are on their way, always the newest one there is, so
nothing queues up on a busy panel or a weak Wi-Fi. A camera without a stream
sends its still image as often as a tile may ask for it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional, Protocol

from .link_protocol import MAX_PAYLOAD

_LOGGER = logging.getLogger(__name__)

SHOWN_LEAF = "stat/tile_video"
# Pictures a second FFmpeg makes for a tile; a panel takes what it manages.
TILE_VIDEO_FPS = 15
# FFmpeg's -q:v: as good as the tile's still picture (images.py quality 88;
# measured at 160x128: 37.6 and 37.5 dB, at 7 it was 33.6). 4 to 30 KB.
TILE_VIDEO_JPEG_QUALITY = 3
# One picture on its way while the panel decodes the one before.
WINDOW = 2
# A panel that says nothing for this long lost the message; it gets another.
SHOWN_TIMEOUT_S = 3.0
# After a stream that ended by itself.
REJOIN_S = 1.0
# A camera without a stream: its still image, and when to look for a stream again.
STILL_EVERY_S = 3.0
STILL_ROUNDS = 20
# FFmpeg goes on this long after the tile left the screen: back on the page the
# video is there at once. Shorter than the popup's, which opens over the tile
# with an FFmpeg of its own.
TILE_VIDEO_LINGER_S = 10.0


class VideoSource(Protocol):
  """The camera's running stream in the tile's size."""

  async def next(self) -> Optional[bytes]:
    """The newest picture not taken yet; None once the stream ended."""

  def close(self) -> None:
    ...


class TileVideo:
  """The video of one tile on one panel, from its subscription to its end."""

  def __init__(
    self,
    broker: Any,
    session: Any,
    topic: str,
    *,
    name: str,
    payload: Callable[[str, bytes], bytes],
    join: Callable[[], Awaitable[Optional[VideoSource]]],
    still: Callable[[int], Awaitable[Optional[bytes]]],
  ) -> None:
    self._session = session
    self._topic = topic
    self._name = name
    self._payload = payload
    self._join = join
    self._still = still
    self._on_the_way = 0
    self._shown = asyncio.Event()
    self._sent = 0
    self._sent_bytes = 0
    self._began = time.monotonic()
    self._first_after: Optional[float] = None
    self._unsubscribe = broker.subscribe(f"{session.base}/{SHOWN_LEAF}", self._on_shown)
    self._task = asyncio.get_running_loop().create_task(self._run())

  def stop(self) -> None:
    self._unsubscribe()
    self._task.cancel()
    if self._first_after is None:
      return
    seconds = max(0.001, time.monotonic() - self._began - self._first_after)
    _LOGGER.info(
      "HomeTiles tile video %s: first picture after %.1f s, then %.1f a second for %.0f s, %.0f KB each",
      self._name, self._first_after, max(0, self._sent - 1) / seconds, seconds,
      self._sent_bytes / self._sent / 1024,
    )

  def _on_shown(self, _topic: str, payload: bytes, retained: bool) -> None:
    if retained or payload != self._topic.encode("ascii"):
      return
    self._on_the_way = max(0, self._on_the_way - 1)
    self._shown.set()

  async def _room(self) -> None:
    """Until the panel has room for another picture."""
    while self._on_the_way >= WINDOW:
      self._shown.clear()
      try:
        await asyncio.wait_for(self._shown.wait(), timeout=SHOWN_TIMEOUT_S)
      except asyncio.TimeoutError:
        self._on_the_way = WINDOW - 1

  def _budget(self) -> int:
    room = getattr(self._session, "rx_max", 0) or MAX_PAYLOAD
    return room - len(self._payload("0" * 16, b""))

  def _send(self, jpeg: bytes) -> None:
    if len(jpeg) > self._budget():
      return
    if self._first_after is None:
      self._first_after = time.monotonic() - self._began
    self._sent += 1
    self._sent_bytes += len(jpeg)
    self._on_the_way += 1
    # The key only counts: no two pictures of a video are the same.
    self._session.send_publish(self._topic, self._payload(f"{self._sent:016x}", jpeg), False)

  async def _run(self) -> None:
    while True:
      try:
        video = await self._join()
        if video is None:
          await self._stills()
          continue
        try:
          while True:
            await self._room()
            jpeg = await video.next()
            if jpeg is None:
              break
            self._send(jpeg)
        finally:
          video.close()
      except asyncio.CancelledError:
        raise
      except Exception:  # noqa: BLE001 - a camera's error must not end the tile's video
        _LOGGER.exception("HomeTiles tile video %s failed", self._name)
      await asyncio.sleep(REJOIN_S)

  async def _stills(self) -> None:
    last: Optional[bytes] = None
    for _ in range(STILL_ROUNDS):
      jpeg = await self._still(self._budget())
      if jpeg and jpeg != last:
        last = jpeg
        await self._room()
        self._send(jpeg)
      await asyncio.sleep(STILL_EVERY_S)
