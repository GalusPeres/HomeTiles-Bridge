"""The start of the integration while Home Assistant's MQTT has no client (issue #31)."""

from __future__ import annotations

import types
import unittest

from test_announcement_guard import extract


class AnnouncementsTest(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.ready = False
    self.log = []

    async def subscribe(hass, topic, handler):
      number = sum(1 for entry in self.log if entry[0] == "on") + 1
      self.log.append(("on", topic, handler, self.ready))
      return lambda: self.log.append(("off", number))

    self.scope = {"mqtt": types.SimpleNamespace(mqtt_ready=lambda hass: self.ready, async_subscribe=subscribe),
                  "DOMAIN": "tab5_lvgl", "CONFIG_TOPIC_SUB": "tab5_lvgl/config/+/bridge"}
    extract({"_async_subscribe_announcements"}, self.scope)
    self.hass = types.SimpleNamespace(data={"tab5_lvgl": {"_config_handler": "handler"}})

  async def _listen(self):
    await self.scope["_async_subscribe_announcements"](self.hass)

  async def test_with_a_broker_once(self):
    self.ready = True
    for _ in range(3):
      await self._listen()
    self.assertEqual(self.log, [("on", "tab5_lvgl/config/+/bridge", "handler", True)])

  async def test_without_a_broker_once(self):
    for _ in range(3):
      await self._listen()
    self.assertEqual([entry[0] for entry in self.log], ["on"])

  async def test_mqtt_that_comes_later_is_heard_too_and_nothing_twice(self):
    await self._listen()
    self.ready = True
    await self._listen()
    await self._listen()
    # The new one is there before the old one ends, so no announcement is lost.
    self.assertEqual([entry[0] for entry in self.log], ["on", "on", "off"])
    self.assertEqual(self.log[2], ("off", 1))
    self.assertTrue(self.log[1][3])


class NotReady(Exception):
  """Home Assistant's ConfigEntryNotReady: it tries the entry again later."""


class Registered(Exception):
  """The entry's setup went on to its device."""


class EntryTest(unittest.IsolatedAsyncioTestCase):
  async def _setup(self, transport, ready):
    self.asked = []

    async def wait_ready(hass):
      self.asked.append("wait")
      return ready

    async def announcements(hass):
      self.asked.append("listen")

    def registry(hass):
      raise Registered

    scope = {"is_bridge_entry": lambda entry: False, "entry_transport": lambda entry: entry.transport,
             "TRANSPORT_LINK": "link", "ConfigEntryNotReady": NotReady,
             "mqtt": types.SimpleNamespace(async_wait_ready=wait_ready),
             "dr": types.SimpleNamespace(async_get=registry)}
    extract({"async_setup_entry", "_async_subscribe_announcements"}, scope)
    scope["_async_subscribe_announcements"] = announcements
    await scope["async_setup_entry"](types.SimpleNamespace(), types.SimpleNamespace(transport=transport))

  async def test_a_panel_on_the_link_never_waits_for_mqtt(self):
    with self.assertRaises(Registered):
      await self._setup("link", ready=False)
    self.assertEqual(self.asked, [])

  async def test_a_panel_on_mqtt_is_set_up_with_it(self):
    with self.assertRaises(Registered):
      await self._setup("mqtt", ready=True)
    self.assertEqual(self.asked, ["wait", "listen"])

  async def test_a_panel_on_mqtt_is_tried_again_while_it_is_missing(self):
    with self.assertRaises(NotReady):
      await self._setup("mqtt", ready=False)
    # Nothing of the entry exists yet, a second try starts clean.
    self.assertEqual(self.asked, ["wait"])


if __name__ == "__main__":
  unittest.main()
