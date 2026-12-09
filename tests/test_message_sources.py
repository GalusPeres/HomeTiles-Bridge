"""A panel's other message sources (message_sources.py): Home Assistant's own
notifications and the panel's rules, and their requests (panel_messages.py)."""

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from unittest import mock

from test_view_navigation import ROOT, load_module

MESSAGES = load_module("panel_messages")


def load_sources():
    package_name = "_hometiles_sources_testpkg"
    package = types.ModuleType(package_name)
    package.__path__ = [str(ROOT)]
    with mock.patch.dict(sys.modules, {package_name: package}):
        return importlib.import_module(f"{package_name}.message_sources")


SOURCES = load_sources()


def request(**fields):
    return MESSAGES.parse_request(json.dumps({"v": 1, **fields}))


def rule(index=0, **fields):
    data = {"op": "rule", "n": index, "entity": "binary_sensor.window", "when": "is",
            "value": "on", "for": 0, "text": "Window open"}
    data.update(fields)
    return data


class RequestTest(unittest.TestCase):
    def test_config(self):
        self.assertEqual(request(op="config", ha=True, rules=2), {"op": "config", "ha": True, "rules": 2})
        self.assertEqual(request(op="config", ha=False), {"op": "config", "ha": False, "rules": 0})
        for bad in ({"ha": 1}, {"ha": True, "rules": -1}, {"ha": True, "rules": MESSAGES.MAX_RULES + 1},
                    {"ha": True, "rules": True}, {"rules": 1}):
            self.assertIsNone(request(op="config", **bad), bad)

    def test_rule(self):
        parsed = request(**rule(1, when="above", value=" 5,5 ", icon="mdi:Window-Open",
                                color="#f59e0b", quiet=True, **{"for": 600}))
        self.assertEqual(parsed["rule"], {
            "n": 1, "entity": "binary_sensor.window", "when": "above", "value": "5,5", "for": 600,
            "text": "Window open", "icon": "window-open", "color": "F59E0B", "quiet": True,
            "fill": False})
        # Fill is a plain true, nothing else.
        self.assertTrue(request(**rule(1, color="F59E0B", fill=True))["rule"]["fill"])
        self.assertFalse(request(**rule(1, color="F59E0B", fill="yes"))["rule"]["fill"])
        for bad in ({"n": MESSAGES.MAX_RULES}, {"n": -1}, {"n": True}, {"entity": "Window"},
                    {"entity": "a.b; drop"}, {"when": "equals"}, {"value": ""}, {"value": 5},
                    {"value": "x" * 33}, {"when": "above", "value": "warm"}, {"for": -1},
                    {"for": MESSAGES.MAX_RULE_DELAY_S + 1}, {"text": ""}, {"text": None}):
            self.assertIsNone(request(**rule(**bad)), bad)

    def test_a_small_request_stays_small(self):
        # Only a rule or the config may be longer than the old limit.
        long_id = '{"v":1,"op":"dismiss","id":"a","pad":"' + "x" * 200 + '"}'
        self.assertIsNone(MESSAGES.parse_request(long_id))
        self.assertIsNone(MESSAGES.parse_request("x" * (MESSAGES.CONFIG_MAX_PAYLOAD + 1)))

    def test_rule_matches(self):
        match = MESSAGES.rule_matches
        self.assertTrue(match({"when": "is", "value": "On"}, "on"))
        self.assertFalse(match({"when": "is", "value": "on"}, "off"))
        self.assertTrue(match({"when": "not", "value": "home"}, "away"))
        self.assertTrue(match({"when": "above", "value": "5,5"}, "5.6"))
        self.assertFalse(match({"when": "above", "value": "5.5"}, "5.5"))
        self.assertTrue(match({"when": "below", "value": "5"}, "-1"))
        self.assertFalse(match({"when": "below", "value": "5"}, "warm"))
        for when in MESSAGES.RULE_CONDITIONS:
            for missing in (None, "", "unknown", "unavailable", 5):
                self.assertFalse(match({"when": when, "value": "1"}, missing), (when, missing))

    def test_ids_fit_the_panel(self):
        self.assertEqual(MESSAGES.rule_message_id(3), "rule_3")
        for notification_id in ("config_entry_discovery", "x y/ä" * 20, 7):
            self.assertTrue(MESSAGES.valid_message_id(MESSAGES.ha_message_id(notification_id)))
        self.assertNotEqual(MESSAGES.ha_message_id("a"), MESSAGES.ha_message_id("b"))

    def test_source_and_quiet_reach_the_panel(self):
        store = MESSAGES.PanelMessages()
        store.add("a", 0.0, "plain")
        store.add("b", 0.0, "rule_0", source=MESSAGES.SOURCE_RULE, quiet=True)
        store.add("c", 0.0, "ha_1", source="else")
        entries = {entry["id"]: entry for entry in store.entries(0.0)}
        self.assertEqual(entries["rule_0"], {"id": "rule_0", "text": "b", "age": 0, "src": "rule", "quiet": True})
        self.assertNotIn("src", entries["plain"])
        self.assertNotIn("src", entries["ha_1"])
        self.assertTrue(store.drop_source(MESSAGES.SOURCE_RULE))
        self.assertEqual(sorted(store.ids()), ["ha_1", "plain"])


class Home:
    """Just enough of Home Assistant for the sources."""

    def __init__(self):
        self.states = {}
        self.added = []
        self.removed = []
        self.tracked = []
        self.timers = []
        self.ha_callback = None
        self.notifications = {}
        self.ha_dismissed = []
        self.released = {"binary_sensor.window", "sensor.power"}

    def sources(self):
        return SOURCES.MessageSources(
            add=lambda *args: self.added.append(args), remove=self.removed.append,
            get_state=self.states.get, track_states=self.track, call_later=self.later,
            register_ha=self.register, current_ha=lambda: dict(self.notifications),
            dismiss_ha=self.ha_dismissed.append, may_watch=lambda entity: entity in self.released)

    def track(self, entities, changed):
        entry = [list(entities), changed]
        self.tracked.append(entry)
        return lambda: self.tracked.remove(entry)

    def later(self, seconds, action):
        entry = [seconds, action]
        self.timers.append(entry)
        return lambda: self.timers.remove(entry) if entry in self.timers else None

    def register(self, changed):
        self.ha_callback = changed

        def unsubscribe():
            self.ha_callback = None

        return unsubscribe

    def set(self, entity, state):
        self.states[entity] = state
        for entities, changed in list(self.tracked):
            if entity in entities:
                changed(entity)

    def elapse(self):
        for _, action in list(self.timers):
            action()


def parsed_rule(index=0, **fields):
    return request(**rule(index, **fields))["rule"]


class RuleTest(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.sources = self.home.sources()

    def test_shows_while_met_and_goes_after(self):
        self.sources.configure(False, 1)
        self.assertTrue(self.sources.set_rule(parsed_rule()))
        self.assertEqual(self.home.tracked[0][0], ["binary_sensor.window"])
        self.assertEqual(self.home.added, [])
        self.home.set("binary_sensor.window", "on")
        self.assertEqual(self.home.added, [("Window open", "rule_0", None, None, "rule", False)])
        # The same state again is not a new message.
        self.home.set("binary_sensor.window", "on")
        self.assertEqual(len(self.home.added), 1)
        self.home.set("binary_sensor.window", "off")
        self.assertEqual(self.home.removed, ["rule_0"])
        self.home.set("binary_sensor.window", "on")
        self.assertEqual(len(self.home.added), 2)

    def test_a_rule_without_an_icon_shows_its_entitys(self):
        # Automatic in the panel's rule editor (user 2026-12-09): the entity's
        # own icon at the moment the message shows; a rule's own icon and
        # color stay, and an entity without an icon leaves the panel's bell.
        icons = {"binary_sensor.window": "mdi:Window-Open", "sensor.power": None}
        prepared = []
        home = self.home
        sources = SOURCES.MessageSources(
            add=lambda *args: home.added.append(args), remove=home.removed.append,
            get_state=home.states.get, track_states=home.track, call_later=home.later,
            register_ha=home.register, current_ha=dict, dismiss_ha=home.ha_dismissed.append,
            may_watch=lambda entity: entity in home.released,
            icon_of=icons.get, prepare_icon=prepared.append)
        sources.configure(False, 3)
        self.assertTrue(sources.set_rule(parsed_rule()))
        self.assertTrue(sources.set_rule(parsed_rule(1, entity="sensor.power", when="above", value="5")))
        self.assertTrue(sources.set_rule(parsed_rule(2, icon="bell-ring", color="F59E0B")))
        self.assertEqual(prepared, ["binary_sensor.window", "sensor.power"], "only rules without an icon")
        home.set("sensor.power", "9")
        home.set("binary_sensor.window", "on")
        self.assertEqual(home.added, [
            ("Window open", "rule_1", None, None, "rule", False),
            ("Window open", "rule_0", "window-open", None, "rule", False),
            ("Window open", "rule_2", "bell-ring", "F59E0B", "rule", False)])

    def test_a_filled_rule_fills_its_message(self):
        # The rule editor's Fill (user 2026-12-09): named for the message only
        # when the rule asks for it and has a color to fill with.
        home = self.home
        filled = []
        sources = SOURCES.MessageSources(
            add=lambda *args, **more: filled.append((args[1], more)), remove=home.removed.append,
            get_state=home.states.get, track_states=home.track, call_later=home.later,
            register_ha=home.register, current_ha=dict, dismiss_ha=home.ha_dismissed.append,
            may_watch=lambda entity: entity in home.released)
        sources.configure(False, 3)
        self.assertTrue(sources.set_rule(parsed_rule(0, color="F59E0B", fill=True)))
        self.assertTrue(sources.set_rule(parsed_rule(1, color="F59E0B")))
        self.assertTrue(sources.set_rule(parsed_rule(2, fill=True)))
        home.set("binary_sensor.window", "on")
        self.assertEqual(sorted(filled), [("rule_0", {"fill": True}), ("rule_1", {}), ("rule_2", {})])

    def test_waits_its_time(self):
        self.sources.configure(False, 1)
        self.sources.set_rule(parsed_rule(**{"for": 600}))
        self.home.set("binary_sensor.window", "on")
        self.assertEqual(self.home.added, [])
        self.assertEqual(self.home.timers[0][0], 600)
        # Closed again before the time: nothing shows.
        self.home.set("binary_sensor.window", "off")
        self.assertEqual((self.home.timers, self.home.added), ([], []))
        self.home.set("binary_sensor.window", "on")
        self.home.elapse()
        self.assertEqual(len(self.home.added), 1)

    def test_already_met_shows_once_and_survives_a_reconnect(self):
        self.home.states["binary_sensor.window"] = "on"
        self.sources.configure(False, 1)
        self.sources.set_rule(parsed_rule())
        self.assertEqual(len(self.home.added), 1)
        # The panel connects again and says the same: no second message, and
        # none after it was dismissed there.
        self.sources.configure(False, 1)
        self.sources.set_rule(parsed_rule())
        self.sources.dismissed("rule_0")
        self.home.set("binary_sensor.window", "on")
        self.assertEqual(len(self.home.added), 1)
        self.assertEqual(self.home.removed, [])

    def test_changed_or_dropped_rule_takes_its_message(self):
        self.home.states["binary_sensor.window"] = "on"
        self.home.states["sensor.power"] = "3"
        self.sources.configure(False, 2)
        self.sources.set_rule(parsed_rule(0))
        self.sources.set_rule(parsed_rule(1, entity="sensor.power", when="below", value="5", text="Done"))
        self.assertEqual([args[1] for args in self.home.added], ["rule_0", "rule_1"])
        self.assertEqual(self.home.tracked[0][0], ["binary_sensor.window", "sensor.power"])
        # Fewer rules: the second one's message goes.
        self.sources.configure(False, 1)
        self.assertEqual(self.home.removed, ["rule_1"])
        self.assertEqual(self.home.tracked[0][0], ["binary_sensor.window"])
        # Another condition in the first slot: its old message goes.
        self.sources.set_rule(parsed_rule(0, value="off"))
        self.assertEqual(self.home.removed, ["rule_1", "rule_0"])
        self.sources.configure(False, 0)
        self.assertEqual(self.home.tracked, [])

    def test_only_entities_the_panel_may_use(self):
        self.home.states["lock.door"] = "unlocked"
        self.sources.configure(False, 1)
        self.assertFalse(self.sources.set_rule(parsed_rule(entity="lock.door", value="unlocked")))
        self.assertEqual((self.home.added, self.home.tracked), ([], []))
        self.assertEqual(self.sources.refused, ["lock.door"])

    def test_a_rule_beyond_the_announced_count_is_ignored(self):
        self.sources.configure(False, 1)
        self.assertFalse(self.sources.set_rule(parsed_rule(1)))
        self.assertEqual(self.home.tracked, [])


class HomeAssistantNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.sources = self.home.sources()

    def test_off_by_default(self):
        self.sources.configure(False, 0)
        self.assertIsNone(self.home.ha_callback)

    def test_shows_follows_and_dismisses(self):
        self.home.notifications = {"old": {"message": "Update\navailable", "title": "Core"}}
        self.sources.configure(True, 0)
        old_id = MESSAGES.ha_message_id("old")
        self.assertEqual(self.home.added, [("Core: Update available", old_id, None, None, "ha", False)])
        self.home.ha_callback(types.SimpleNamespace(value="added"),
                              {"new one": {"message": "Login failed", "title": None}})
        new_id = MESSAGES.ha_message_id("new one")
        self.assertEqual(self.home.added[-1][:2], ("Login failed", new_id))
        # Gone in Home Assistant: gone on the panel.
        self.home.ha_callback("removed", {"old": {"message": "x"}})
        self.assertEqual(self.home.removed, [old_id])
        # Dismissed on the panel: dismissed in Home Assistant, once.
        self.sources.dismissed(new_id)
        self.sources.dismissed(new_id)
        self.sources.dismissed("rule_0")
        self.assertEqual(self.home.ha_dismissed, ["new one"])

    def test_a_reconnect_does_not_announce_again(self):
        self.home.notifications = {"a": {"message": "A"}}
        self.sources.configure(True, 0)
        self.sources.configure(True, 0)
        self.assertEqual(len(self.home.added), 1)

    def test_switched_off_takes_them_back(self):
        self.home.notifications = {"a": {"message": "A"}, "b": {"message": ""}}
        self.sources.configure(True, 0)
        self.assertEqual(len(self.home.added), 1)
        self.sources.configure(False, 0)
        self.assertIsNone(self.home.ha_callback)
        self.assertEqual(self.home.removed, [MESSAGES.ha_message_id("a")])

    def test_stop_keeps_the_list(self):
        self.home.notifications = {"a": {"message": "A"}}
        self.sources.configure(True, 1)
        self.sources.set_rule(parsed_rule(**{"for": 60}))
        self.home.set("binary_sensor.window", "on")
        self.sources.stop()
        self.assertEqual((self.home.removed, self.home.timers, self.home.tracked), ([], [], []))
        self.assertIsNone(self.home.ha_callback)


class WiringTest(unittest.TestCase):
    def test_notify_entity_and_bridge(self):
        notify = (ROOT / "notify.py").read_text(encoding="utf-8")
        self.assertIn("persistent_notification.async_register_callback(hass, updated)", notify)
        self.assertIn("persistent_notification.async_dismiss(hass, notification_id)", notify)
        self.assertIn("async_track_state_change_event(hass, entity_ids, state_event)", notify)
        self.assertIn('if request["op"] == "config":', notify)
        self.assertIn("self._sources.dismissed(message_id)", notify)
        self.assertIn("self._sources.stop()", notify)
        self.assertIn('lookup = getattr(self._bridge(), "_search_icon", None)', notify)
        self.assertIn("entity_icons.async_load_entity_icons(hass, [entity_id])", notify)
        self.assertIn("icon_of=icon_of, prepare_icon=prepare_icon)", notify)
        bridge = (ROOT / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("def panel_may_watch(self, entity_id: str) -> bool:", bridge)
        self.assertIn("return any(entity_id in entities for entities in self._released.values())", bridge)


if __name__ == "__main__":
    unittest.main()
