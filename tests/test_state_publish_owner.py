"""One Bridge entry publishes each entity's state, and only one that watches it.

Several panels share the same state topics, so the first entry that publishes
an entity owns its publishes and the others skip it. Every entry starts with
every panel's releases; a panel's declaration then narrows its entry to what
the panel uses, and the entry stops watching the rest. An entry that had taken
an entity before that kept owning it without watching it any more: nobody
published its changes, and a temperature tile on another panel kept its value
until that panel reconnected and got a fresh configuration.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[1] / "custom_components/tab5_lvgl/__init__.py"
DOMAIN = "tab5_lvgl"
TEMPERATURE = "sensor.og_wohnbereich_temperatur"


def owner_check():
  tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
  bridge = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Tab5Bridge")
  method = next(node for node in bridge.body if getattr(node, "name", None) == "_owns_state_publish")
  module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
                            method], type_ignores=[])
  scope = {"DOMAIN": DOMAIN}
  exec(compile(ast.fix_missing_locations(module), "__init__.py", "exec"), scope)
  return scope["_owns_state_publish"]


class StatePublishOwnerTests(unittest.TestCase):
  def setUp(self):
    self.hass = SimpleNamespace(data={DOMAIN: {"entries": {}}})
    Bridge = type("Bridge", (), {"_owns_state_publish": owner_check()})

    def entry(entry_id, tracked):
      bridge = Bridge()
      bridge.hass = self.hass
      bridge.entry = SimpleNamespace(entry_id=entry_id)
      bridge.ha_prefix = "hometiles"
      bridge.tracked_entities = list(tracked)
      self.hass.data[DOMAIN]["entries"][entry_id] = bridge
      return bridge

    # Both entries start with every release; the 8-inch panel publishes first.
    self.eight_inch = entry("eight_inch", [TEMPERATURE])
    self.v2 = entry("v2", [TEMPERATURE])
    self.assertTrue(self.eight_inch._owns_state_publish(TEMPERATURE))
    self.assertFalse(self.v2._owns_state_publish(TEMPERATURE), "one publish per change")

  def test_an_owner_that_stopped_watching_hands_the_entity_on(self):
    # The 8-inch panel declares only what it uses; the temperature is not part.
    self.eight_inch.tracked_entities = []
    self.assertTrue(self.v2._owns_state_publish(TEMPERATURE),
                    "the V2's entry watches the temperature and must publish its changes")
    self.assertFalse(self.eight_inch._owns_state_publish(TEMPERATURE))

  def test_an_owner_that_still_watches_keeps_it(self):
    self.assertFalse(self.v2._owns_state_publish(TEMPERATURE))
    self.assertTrue(self.eight_inch._owns_state_publish(TEMPERATURE))

  def test_an_unloaded_owner_hands_the_entity_on(self):
    del self.hass.data[DOMAIN]["entries"]["eight_inch"]
    self.assertTrue(self.v2._owns_state_publish(TEMPERATURE))

  def test_the_new_owner_keeps_it_when_the_old_one_watches_again(self):
    self.eight_inch.tracked_entities = []
    self.assertTrue(self.v2._owns_state_publish(TEMPERATURE))
    self.eight_inch.tracked_entities = [TEMPERATURE]
    self.assertFalse(self.eight_inch._owns_state_publish(TEMPERATURE), "still one publish per change")
    self.assertTrue(self.v2._owns_state_publish(TEMPERATURE))


if __name__ == "__main__":
  unittest.main()
