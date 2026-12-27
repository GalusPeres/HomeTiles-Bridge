"""The panel's night mode in Home Assistant (firmware "night_mode", #75).

One retained JSON object holds the panel's settings; six entities each show one
field and send only that field back: what the display does at night, from when to
when, its brightness, the brightness after a touch and how long that lasts.
"""

from __future__ import annotations

import asyncio
import datetime
import importlib.util
import json
import sys
import types
import unittest

from test_view_navigation import ROOT, load_module

BASE = "hometiles/panel"
STATE = {"mode": "dim", "start": "22:00", "end": "06:45", "brightness": 5, "touch_brightness": 40, "after": 30}


class RawMqtt(types.ModuleType):
    ReceiveMessage = types.SimpleNamespace

    def __init__(self):
        super().__init__("link_mqtt")
        self.handlers = []
        self.published = []

    async def async_subscribe(self, hass, topic, handler, qos=0, encoding="utf-8"):
        self.handlers.append((topic, handler))
        return lambda: self.handlers.remove((topic, handler))

    async def async_publish(self, hass, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class FakeEntity:
    hass = None
    written = 0

    async def async_added_to_hass(self):
        return None

    async def async_will_remove_from_hass(self):
        return None

    def async_write_ha_state(self):
        self.written += 1


def module(name, **attributes):
    result = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(result, key, value)
    return result


def load(mqtt):
    """night_mode.py and time.py with small stand-ins for Home Assistant."""
    package = "night_mode_under_test"
    fakes = {
        "homeassistant": module("homeassistant"),
        "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=object),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object),
        "homeassistant.helpers": module("homeassistant.helpers"),
        "homeassistant.helpers.entity": module(
            "homeassistant.helpers.entity", EntityCategory=types.SimpleNamespace(CONFIG="config")),
        "homeassistant.components": module("homeassistant.components"),
        "homeassistant.components.time": module("homeassistant.components.time", TimeEntity=FakeEntity),
        package: module(package, __path__=[str(ROOT)], link_mqtt=mqtt),
        f"{package}.link_mqtt": mqtt,
        f"{package}.const": module(f"{package}.const", TOPIC_NIGHT_MODE="night_mode"),
        f"{package}.device_helpers": module(
            f"{package}.device_helpers",
            command_topic=lambda base, leaf: f"{base}/cmnd/{leaf}",
            state_topic=lambda base, leaf: f"{base}/stat/{leaf}",
            entry_base_topic=lambda entry: BASE,
            entry_device_id=lambda entry: "abc",
            entry_device_info=lambda entry: {"id": "abc"}),
    }
    before = {name: sys.modules.get(name) for name in fakes}
    sys.modules.update(fakes)
    try:
        loaded = []
        for name in ("night_mode", "time"):
            spec = importlib.util.spec_from_file_location(f"{package}.{name}", ROOT / f"{name}.py")
            item = importlib.util.module_from_spec(spec)
            sys.modules[f"{package}.{name}"] = item
            spec.loader.exec_module(item)
            loaded.append(item)
        return loaded
    finally:
        for name, value in before.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value
        for name in ("night_mode", "time"):
            sys.modules.pop(f"{package}.{name}", None)


class NightModeTest(unittest.TestCase):
    def test_state(self):
        night, _ = load(RawMqtt())
        parsed = night.parse_night_state(json.dumps(STATE))
        self.assertEqual(parsed, {"mode": "dim", "start": datetime.time(22, 0), "end": datetime.time(6, 45),
                                  "brightness": 5, "touch_brightness": 40, "after": "30s"})
        for change in ({"mode": "bright"}, {"start": "25:00"}, {"end": None}, {"brightness": 0},
                       {"touch_brightness": 101}, {"brightness": True}, {"after": 31}):
            self.assertIsNone(night.parse_night_state(json.dumps({**STATE, **change})), change)
        for payload in ("", None, "[]", "dim", b"\xff"):
            self.assertIsNone(night.parse_night_state(payload), payload)

    def test_the_times_show_and_send_only_themselves(self):
        mqtt = RawMqtt()
        _, times = load(mqtt)
        entities = []

        async def run():
            await times.async_setup_entry(None, object(), entities.extend)
            for entity in entities:
                await entity.async_added_to_hass()
            for topic, handler in list(mqtt.handlers):
                self.assertEqual(topic, f"{BASE}/stat/night_mode")
                await handler(types.SimpleNamespace(payload=json.dumps(STATE)))
                await handler(types.SimpleNamespace(payload="nonsense"))
            await entities[1].async_set_value(datetime.time(7, 5))
            for entity in entities:
                await entity.async_will_remove_from_hass()

        asyncio.run(run())
        self.assertEqual([entity._attr_unique_id for entity in entities], ["abc_night_start", "abc_night_end"])
        self.assertEqual([entity._attr_native_value for entity in entities],
                         [datetime.time(22, 0), datetime.time(6, 45)])
        self.assertEqual([entity.written for entity in entities], [1, 1])
        self.assertEqual(mqtt.published, [(f"{BASE}/cmnd/night_mode", '{"end":"07:05"}', False)])
        self.assertEqual(mqtt.handlers, [], "unsubscribed")

    def test_the_other_entities(self):
        select = (ROOT / "select.py").read_text(encoding="utf-8")
        number = (ROOT / "number.py").read_text(encoding="utf-8")
        for line in ('HomeTilesNightModeSelect(entry, base_topic, "mode", "night_mode"',
                     'HomeTilesNightAfterSelect(entry, base_topic, "after", "night_after"',
                     "await self._send(NIGHT_AFTER_SECONDS[option])"):
            self.assertIn(line, select)
        self.assertIn('entry, base_topic, "brightness", "night_brightness"', number)
        self.assertIn('entry, base_topic, "touch_brightness", "night_touch_brightness"', number)
        for source in (select, number):
            self.assertIn('if supports(capabilities, "night_mode"):', source)

    def test_the_firmware_agrees(self):
        # The steps are the sleep select's without "never", the topic the firmware's.
        night, _ = load(RawMqtt())
        steps = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))["entity"]["select"]["sleep_mains"]["state"]
        self.assertEqual(list(night.NIGHT_AFTER_SECONDS), [key for key in steps if key != "never"])
        self.assertIn('TOPIC_NIGHT_MODE = "night_mode"', (ROOT / "const.py").read_text(encoding="utf-8"))

    def test_only_for_panels_that_announce_it(self):
        caps = load_module("capabilities")
        data = {"capabilities": caps.normalise_capabilities({"night_mode": True})}
        self.assertTrue(caps.supports(data, "night_mode"))
        self.assertFalse(caps.supports({"capabilities": {}}, "night_mode"))
        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        body = source[source.index("def entry_platforms("):]
        body = body[:body.index("\ndef ")]
        scope = {"PLATFORMS": ["select"], "ASSIST_PLATFORMS": ["assist_satellite", "number"], "MESSAGE_PLATFORMS": ["notify"],
                 "INPUT_PLATFORMS": ["event"], "NIGHT_PLATFORMS": ["time"], "LOCAL_IO_LED": "led", "List": list,
                 "ConfigEntry": object, "entry_local_io": lambda entry: entry["io"],
                 "merged_capabilities_data": lambda entry: entry, "supports": caps.supports,
                 "dashboard_reachable": lambda entry: False}
        exec(compile("from __future__ import annotations\n" + body, "__init__.py", "exec"), scope)
        platforms = lambda capabilities, io=(): scope["entry_platforms"]({"capabilities": capabilities, "io": list(io)})
        self.assertEqual(platforms({}), ["select"])
        self.assertEqual(platforms({"night_mode": True}), ["select", "time", "number"])
        everything = platforms({"night_mode": True, "audio_input": True}, [{"type": "led"}])
        self.assertEqual(everything.count("number"), 1, "each platform once")
        self.assertIn("time", everything)

    def test_texts_in_every_language(self):
        for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
            entity = json.loads(path.read_text(encoding="utf-8"))["entity"]
            self.assertEqual(list(entity["select"]["night_mode"]["state"]), ["normal", "dim", "off"], path.name)
            steps = {key: text for key, text in entity["select"]["sleep_mains"]["state"].items() if key != "never"}
            self.assertEqual(entity["select"]["night_after"]["state"], steps, path.name)
            for platform, key in (("time", "night_start"), ("time", "night_end"), ("number", "night_brightness"),
                                  ("number", "night_touch_brightness"), ("select", "night_mode"), ("select", "night_after")):
                self.assertTrue(entity[platform][key]["name"], f"{path.name} {key}")


if __name__ == "__main__":
    unittest.main()
