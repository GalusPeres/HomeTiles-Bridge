"""The address handed to a panel behind NAT: the panel's own setting, else HOMETILES_ADVERTISE_HOST."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from test_view_navigation import ROOT, load_module

HOST = load_module("advertise_host")


class AdvertisedHostTest(unittest.TestCase):
  def test_unset_keeps_the_detected_address(self):
    with mock.patch.dict(os.environ, {}, clear=True):
      self.assertEqual(HOST.advertised_host("172.20.0.3"), "172.20.0.3")
      self.assertEqual(HOST.advertised_host(None), "")
    with mock.patch.dict(os.environ, {HOST.ENV_ADVERTISE_HOST: "  "}):
      self.assertEqual(HOST.advertised_host("172.20.0.3"), "172.20.0.3")

  def test_set_replaces_the_detected_address(self):
    with mock.patch.dict(os.environ, {HOST.ENV_ADVERTISE_HOST: " 192.168.20.180 "}):
      self.assertEqual(HOST.advertised_host("172.20.0.3"), "192.168.20.180")
      self.assertEqual(HOST.advertised_host(None), "192.168.20.180")

  def test_the_panels_own_setting_comes_first(self):
    with mock.patch.dict(os.environ, {HOST.ENV_ADVERTISE_HOST: "192.168.20.180"}):
      self.assertEqual(HOST.advertised_host("172.20.0.3", " 192.168.30.5 "), "192.168.30.5")
      self.assertEqual(HOST.advertised_host(None, "192.168.30.5"), "192.168.30.5")
      self.assertEqual(HOST.advertised_host("172.20.0.3", ""), "192.168.20.180")
    with mock.patch.dict(os.environ, {}, clear=True):
      self.assertEqual(HOST.advertised_host("172.20.0.3", None), "172.20.0.3")

  def test_a_typed_address_is_an_ipv4_address_or_empty(self):
    self.assertEqual(HOST.advertise_host_input(" 192.168.30.5 "), "192.168.30.5")
    self.assertEqual(HOST.advertise_host_input(""), "")
    self.assertEqual(HOST.advertise_host_input(None), "")
    for refused in ("homeassistant.local", "192.168.30", "fd00::1", "0.0.0.0", "127.0.0.1",
                    "http://192.168.30.5", "192.168.30.5:8140"):
      self.assertIsNone(HOST.advertise_host_input(refused), refused)

  def test_every_address_sent_to_a_panel_uses_it(self):
    flow = (ROOT / "config_flow.py").read_text(encoding="utf-8")
    start = flow.index("def _source_ip_for_target(")
    self.assertIn("override = advertised_host(None, configured)", flow[start:flow.index("\n  try:", start)],
                  "link address and MQTT broker host for the panel")
    start = flow.index("def _link_host_for_panel(")
    self.assertIn("_source_ip_for_target(device_host, advertise_host)", flow[start:flow.index("async def _push", start)],
                  "the link address uses the setting")
    self.assertIn("host = _link_host_for_panel(hass, device_host, advertise_host)", flow[start:])
    bridge = (ROOT / "__init__.py").read_text(encoding="utf-8")
    self.assertEqual(bridge.count("source_ip = advertised_host(source_ip, self._advertise_host)"), 2,
                     "audio and camera stream URLs")
    camera = (ROOT / "camera.py").read_text(encoding="utf-8")
    self.assertIn('host = advertised_host(host, getattr(bridge, "_advertise_host", None))', camera,
                  "local camera live endpoint")

  def test_the_setting_is_stored_and_can_be_cleared(self):
    flow = (ROOT / "config_flow.py").read_text(encoding="utf-8")
    start = flow.index("async def _async_link_start(")
    self.assertIn("data[CONF_ADVERTISE_HOST] = advertise", flow[start:flow.index("async def async_step_link_wait(")],
                  "a new linked panel keeps the address it was added with")
    panel = flow[flow.index("async def async_step_panel("):flow.index("async def async_step_security(")]
    self.assertIn("updated[CONF_ADVERTISE_HOST] = advertise", panel)
    self.assertIn("updated.pop(CONF_ADVERTISE_HOST, None)", panel, "an empty field removes it")

  def test_every_language_has_the_field(self):
    import json
    for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
      texts = json.loads(path.read_text(encoding="utf-8"))
      for step in (texts["config"]["step"]["link_ip"], texts["options"]["step"]["panel"]):
        self.assertTrue(step["data"].get("advertise_host"), path.name)
        self.assertTrue(step["data_description"].get("advertise_host"), path.name)
      for part in ("config", "options"):
        self.assertTrue(texts[part]["error"].get("invalid_advertise_host"), path.name)


if __name__ == "__main__":
  unittest.main()
