"""The address the Bridge hands a panel (link, camera and audio stream URLs).

The Bridge sends the address Home Assistant uses towards the panel. Behind NAT,
such as a container without host networking, that is an address the panel
cannot reach. The panel's entry then names the one it can (CONF_ADVERTISE_HOST,
set when the panel is added by its IP address or in its panel settings);
HOMETILES_ADVERTISE_HOST does the same for every panel that has none. Unset
(the default) nothing changes.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any, Optional

ENV_ADVERTISE_HOST = "HOMETILES_ADVERTISE_HOST"
CONF_ADVERTISE_HOST = "advertise_host"


def advertised_host(detected: str | None, configured: str | None = None) -> str:
  """The panel's own setting, else HOMETILES_ADVERTISE_HOST, else the detected address."""
  own = str(configured or "").strip()
  if own:
    return own
  override = os.environ.get(ENV_ADVERTISE_HOST, "").strip()
  return override or (detected or "")


def advertise_host_input(value: Any) -> Optional[str]:
  """The address typed into a form: "" for none, None when it is no IPv4 address.

  Only IPv4, like every address the Bridge detects itself: the panel's camera
  endpoint takes nothing else.
  """
  text = str(value or "").strip()
  if not text:
    return ""
  try:
    address = ipaddress.ip_address(text)
  except ValueError:
    return None
  if address.version != 4 or address.is_unspecified or address.is_loopback:
    return None
  return str(address)
