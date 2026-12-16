"""The screensaver from Home Assistant (#176, user 2026-12-11).

A panel that announces "screensaver_control" gets a Screensaver switch under
Controls (on shows it now, off ends it and shows Home; its state is the View
state's mode, so it also turns on when the screensaver starts by itself) and
two selects under Configuration with the sleep select's steps: Screensaver
after and Back to Home after ("Never" switches either off).
"""

from __future__ import annotations

import json
import re
import unittest

from test_view_navigation import ROOT, load_module


class ScreensaverControlTest(unittest.TestCase):
    def test_announced_capability_survives_the_config_message(self):
        # v0.9.10b9 dropped it here: the config message keeps only the keys
        # normalise_capabilities lists, so the switch and selects never came.
        caps = load_module("capabilities")
        data = {"capabilities": caps.normalise_capabilities(
            {"view_navigation": True, "screensaver_control": True})}
        self.assertTrue(caps.supports(data, "screensaver_control"))
        self.assertFalse(caps.supports({"capabilities": {}}, "screensaver_control"))

    def test_every_announced_only_capability_passes_the_filter(self):
        # A capability that is never inferred exists only through the panel's
        # announcement, so the filter must keep every one of them.
        caps = load_module("capabilities")
        source = (ROOT / "capabilities.py").read_text(encoding="utf-8")
        start = source.index('if capability in ("view_navigation"')
        listed = re.findall(r'"([a-z_]+)"', source[start:source.index("):", start)])
        self.assertIn("screensaver_control", listed)
        for capability in listed:
            data = {"capabilities": caps.normalise_capabilities({capability: True})}
            self.assertTrue(caps.supports(data, capability), capability)

    def test_capability_is_never_inferred(self):
        source = (ROOT / "capabilities.py").read_text(encoding="utf-8")
        start = source.index('if capability in ("view_navigation"')
        self.assertIn('"screensaver_control"', source[start:source.index("return False", start)])

    def test_switch(self):
        source = (ROOT / "switch.py").read_text(encoding="utf-8")
        self.assertIn('if supports(merged_capabilities_data(entry), "screensaver_control"):\n'
                      '        entities.append(HomeTilesScreensaverSwitch(entry, base_topic))', source)
        body = source[source.index("class HomeTilesScreensaverSwitch"):]
        body = body[:body.index("\nclass ")]
        self.assertIn('_attr_translation_key = "screensaver"', body)
        self.assertNotIn("_attr_entity_category", body)
        self.assertIn('self._topic_state = state_topic(base_topic, "view")', body)
        self.assertIn('self._attr_is_on = payload["mode"] == "screensaver"', body)
        self.assertIn('command_topic(base_topic, TOPIC_SCREENSAVER)', body)
        self.assertIn('await mqtt.async_publish(self.hass, self._topic_cmd, "ON"', body)
        self.assertIn('await mqtt.async_publish(self.hass, self._topic_cmd, "OFF"', body)
        const = (ROOT / "const.py").read_text(encoding="utf-8")
        for line in ('TOPIC_SCREENSAVER = "screensaver"', 'TOPIC_SCREENSAVER_AFTER = "screensaver_after"',
                     'TOPIC_HOME_AFTER = "home_after"'):
            self.assertIn(line, const)

    def test_selects(self):
        source = (ROOT / "select.py").read_text(encoding="utf-8")
        start = source.index('if supports(capabilities, "screensaver_control"):')
        block = source[start:source.index('if supports(capabilities, "view_navigation"):', start)]
        self.assertIn('TOPIC_SCREENSAVER_AFTER,\n            f"{entry_device_id(entry)}_screensaver_after", '
                      '"screensaver_after"', block)
        self.assertIn('TOPIC_HOME_AFTER,\n            f"{entry_device_id(entry)}_home_after", "home_after"', block)

    def test_texts_in_every_language(self):
        for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
            entity = json.loads(path.read_text(encoding="utf-8"))["entity"]
            steps = entity["select"]["sleep_mains"]["state"]
            self.assertTrue(entity["switch"]["screensaver"]["name"], path.name)
            for key in ("screensaver_after", "home_after"):
                self.assertTrue(entity["select"][key]["name"], f"{path.name} {key}")
                self.assertEqual(entity["select"][key]["state"], steps, f"{path.name} {key}")

    def test_popup_close_select(self):
        # An open popup's closing time: its own capability (announced only),
        # the sleep select's steps, a name in every language.
        caps = load_module("capabilities")
        data = {"capabilities": caps.normalise_capabilities({"popup_close": True})}
        self.assertTrue(caps.supports(data, "popup_close"))
        self.assertFalse(caps.supports({"capabilities": {}}, "popup_close"))
        self.assertIn('TOPIC_POPUP_AFTER = "popup_after"', (ROOT / "const.py").read_text(encoding="utf-8"))
        source = (ROOT / "select.py").read_text(encoding="utf-8")
        start = source.index('if supports(capabilities, "popup_close"):')
        block = source[start:source.index('if supports(capabilities, "view_navigation"):', start)]
        self.assertIn('Tab5SleepSelect(\n            entry, base_topic, TOPIC_POPUP_AFTER,\n'
                      '            f"{entry_device_id(entry)}_popup_after", "popup_after"', block)
        for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
            select = json.loads(path.read_text(encoding="utf-8"))["entity"]["select"]
            self.assertTrue(select["popup_after"]["name"], path.name)
            self.assertEqual(select["popup_after"]["state"], select["sleep_mains"]["state"], path.name)

    def test_level(self):
        self.assertIn('"entity_search": 9,', (ROOT / "__init__.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
