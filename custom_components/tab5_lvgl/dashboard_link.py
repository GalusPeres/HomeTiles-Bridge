"""Questions to a panel's own Web Admin over the direct link.

The panel answers a fixed list of its Web Admin's requests (pages, tiles,
layouts, a screenshot) from Home Assistant as well, through the same code
(firmware ``src/web/server/handlers/web_admin_remote.cpp``). Only over the
direct link: its session keys prove both sides, and nothing of it passes an
MQTT broker.

- ``{base}/cmnd/dashboard``: Bridge to panel, not retained, JSON
  ``{"v": 1, "id": "<16 hex>", "m": "GET"|"POST", "p": "/api/tiles", "q": "folder=0&index=3"}``;
  ``q`` is the form, URL encoded; ``"t"``, for several tiles of a page with
  one save, a form for each, a line each.
  The same id again is the same question: a panel that says so (``resend`` in
  ``/api/dashboard``) answers it once more and does nothing twice.
- ``{base}/stat/dashboard/<id>``: panel to Bridge, not retained:
  ``"<status> <content type>\\n"`` and the answer's bytes, JSON or a JPEG.

No Home Assistant import, so the lifecycle is unit tested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import json
import re
import secrets
from typing import Any
from urllib.parse import urlencode

LEAF = "dashboard"
VERSION = 1
# A page of 64 tiles, or a screenshot; the link takes 2 MiB (link_protocol.py).
MAX_ANSWER = 2 * 1024 * 1024
MAX_REQUEST = 60_000
TIMEOUT_S = 20.0
# Without an answer the same question goes again after this long. A message can
# get lost on its way through the panel, seldom but after a start or a save; it
# cost the whole twenty seconds then (Guition S3, measured 2026-12-27).
AGAIN_S = 3.0

_ID = re.compile(r"[0-9a-f]{16}\Z")
_HEAD = re.compile(rb"([1-5][0-9]{2}) ([a-z]+/[a-z0-9.+-]+)(?:;[^\n]*)?\n")


class DashboardLinkError(Exception):
    """No answer: ``offline``, ``timeout``, ``too_large`` or ``invalid``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Answer:
    status: int
    content_type: str
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        """The answer's JSON; also of a refusal, which says why."""
        try:
            return json.loads(self.body)
        except ValueError:
            raise DashboardLinkError("invalid") from None


def command_topic(base_topic: str) -> str:
    return f"{base_topic}/cmnd/{LEAF}"


def answer_prefix(base_topic: str) -> str:
    return f"{base_topic}/stat/{LEAF}"


def _encoded(form: Mapping[str, Any] | None) -> str:
    return urlencode({key: str(value) for key, value in (form or {}).items()})


def build_request(request_id: str, method: str, path: str, form: Mapping[str, Any] | None = None,
                  tiles: list[Mapping[str, Any]] | None = None) -> str:
    text = json.dumps({"v": VERSION, "id": request_id, "m": method, "p": path, "q": _encoded(form),
                       **({"t": "\n".join(map(_encoded, tiles))} if tiles else {})}, separators=(",", ":"))
    if len(text) > MAX_REQUEST:
        raise DashboardLinkError("too_large")
    return text


def parse_answer(payload: Any) -> Answer | None:
    if not isinstance(payload, (bytes, bytearray)) or len(payload) > MAX_ANSWER:
        return None
    head = _HEAD.match(bytes(payload[:128]))
    if head is None:
        return None
    return Answer(int(head.group(1)), head.group(2).decode(), bytes(payload[head.end():]))


class DashboardLink:
    """Asks one panel, one question at a time: the panel answers them in turn."""

    def __init__(self, publish: Callable[[str], Awaitable[bool]], *, timeout_s: float = TIMEOUT_S,
                 again_s: float = AGAIN_S, id_factory: Callable[[], str] = lambda: secrets.token_hex(8)) -> None:
        self._publish = publish
        self._timeout_s = timeout_s
        self._again_s = again_s
        # The panel knows a question it had already. Until then only reading
        # may go again.
        self.knows_again = False
        self._id_factory = id_factory
        self._lock = asyncio.Lock()
        self._waiting: dict[str, asyncio.Future[Answer]] = {}

    async def request(self, method: str, path: str, form: Mapping[str, Any] | None = None,
                      tiles: list[Mapping[str, Any]] | None = None) -> Answer:
        async with self._lock:
            request_id = self._id_factory()
            text = build_request(request_id, method, path, form, tiles)
            future: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
            self._waiting[request_id] = future
            try:
                if not await self._publish(text):
                    raise DashboardLinkError("offline")
                wait_s = self._again_s if method == "GET" or self.knows_again else self._timeout_s
                async with asyncio.timeout(self._timeout_s):
                    while not (await asyncio.wait((future,), timeout=wait_s))[0]:
                        # Offline now: it may be back for the next one.
                        await self._publish(text)
                    return future.result()
            except TimeoutError:
                raise DashboardLinkError("timeout") from None
            finally:
                self._waiting.pop(request_id, None)

    def answered(self, topic: str, payload: Any) -> bool:
        """An answer came in; False for one nobody waits for."""
        request_id = topic.rsplit("/", 1)[-1]
        future = self._waiting.get(request_id) if _ID.match(request_id) else None
        if future is None or future.done():
            return False
        answer = parse_answer(payload)
        if answer is None:
            future.set_exception(DashboardLinkError("invalid"))
        else:
            future.set_result(answer)
        return True

    def fail_all(self, code: str) -> None:
        for future in self._waiting.values():
            if not future.done():
                future.set_exception(DashboardLinkError(code))
