"""Home Assistant's time for a panel without the internet (HomeTiles #211)."""

from __future__ import annotations

import json
import types
import unittest

from test_announcement_guard import extract
from test_view_navigation import ROOT, load_module

CLOCK = load_module("panel_clock")


class PanelClockTest(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.at = 100.0
    self.clock = CLOCK.PanelClock(now=lambda: 1767031234.5678, clock=lambda: self.at)

  def test_the_answer_is_the_moment_in_utc(self):
    self.assertEqual(json.loads(self.clock.answer()), {"utc_ms": 1767031234567})

  def test_a_stored_request_and_a_flood_get_none(self):
    self.assertIsNone(self.clock.answer(retained=True))
    self.assertIsNotNone(self.clock.answer())
    self.at += 0.5
    self.assertIsNone(self.clock.answer())
    self.at += 1
    self.assertIsNotNone(self.clock.answer())

  async def test_it_goes_to_the_panel_that_asked_and_is_never_retained(self):
    sent = []

    async def publish(hass, topic, payload, qos=0, retain=False):
      sent.append((topic, json.loads(payload), retain))

    scope = {"mqtt": types.SimpleNamespace(async_publish=publish), "CONFIG_TOPIC_ROOT": "tab5_lvgl/config",
             "TIME_RESPONSE_SUFFIX": "time/response"}
    extract({"_async_on_time_request"}, scope)
    bridge = types.SimpleNamespace(hass=None, device_id="panel", _panel_clock=self.clock)
    await scope["_async_on_time_request"](bridge, types.SimpleNamespace(payload="", retain=False))
    await scope["_async_on_time_request"](bridge, types.SimpleNamespace(payload="", retain=False))
    self.assertEqual(sent, [("tab5_lvgl/config/panel/time/response", {"utc_ms": 1767031234567}, False)])

  def test_the_subscription_ends_with_the_entry(self):
    source = (ROOT / "__init__.py").read_text(encoding="utf-8")
    self.assertIn("self.time_request_topic,\n        self._async_on_time_request,", source)
    self.assertIn("self._unsub_time()\n      self._unsub_time = None", source)
    const = (ROOT / "const.py").read_text(encoding="utf-8")
    self.assertIn('TIME_REQUEST_SUFFIX = "time/request"', const)
    self.assertIn('TIME_RESPONSE_SUFFIX = "time/response"', const)


if __name__ == "__main__":
  unittest.main()
