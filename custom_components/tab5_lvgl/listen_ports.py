"""The Bridge's TCP ports as settings: the link and the camera/audio stream listener.

Each listener takes the first free port of its range (link_server.py,
camera_stream.py). A firewall rule or a container's port mapping has to name
the port, so the Bridge's own entry can fix each one: the listener then takes
that port or none, and says so in the log. Unset (the default) nothing changes.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

CONF_LINK_PORT = "link_port"
CONF_STREAM_PORT = "stream_port"
# Below 1024 Home Assistant may not bind as an ordinary user.
PORT_MIN = 1024
PORT_MAX = 65535


def port_input(value: Any) -> Optional[int]:
  """The port typed into the form: 0 for "first free one", None when it is no port."""
  text = str(value if value is not None else "").strip()
  if not text:
    return 0
  if not text.isascii() or not text.isdigit() or len(text) > 5:
    return None
  port = int(text)
  return port if PORT_MIN <= port <= PORT_MAX else None


def fixed_port(options: Optional[Mapping[str, Any]], key: str) -> int:
  """The stored port of one listener, 0 when none is fixed."""
  port = port_input((options or {}).get(key))
  return port or 0


def ports_to_try(fixed: int, first: int, last: int) -> Iterable[int]:
  """The fixed port alone, else the listener's range."""
  return (fixed,) if fixed else range(first, last + 1)
