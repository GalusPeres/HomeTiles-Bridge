"""Home Assistant's clock for a panel without the internet (HomeTiles #211).

A panel asks time servers on the internet. One that cannot reach them, because
its owner keeps it off the internet, asks here instead. It gets the moment in
UTC; the time zone it has already (time_zone_rule.py). Never retained: a time
that is delivered later is wrong.
"""

from __future__ import annotations

import json
from time import monotonic, time
from typing import Callable, Optional

# A panel asks a few times after its start, then once an hour.
MIN_GAP_S = 1.0


class PanelClock:
  def __init__(self, now: Callable[[], float] = time, clock: Callable[[], float] = monotonic) -> None:
    self._now = now
    self._clock = clock
    self._answered: Optional[float] = None

  def answer(self, retained: bool = False) -> Optional[str]:
    """The answer to a request, None for a stored one or a flood."""
    at = self._clock()
    if retained or (self._answered is not None and at - self._answered < MIN_GAP_S):
      return None
    self._answered = at
    return json.dumps({"utc_ms": int(self._now() * 1000)}, separators=(",", ":"))
