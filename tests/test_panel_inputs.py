"""Push buttons, rotary encoders, DHT sensors and LED strips of a panel's I/O
page: event entities, a humidity sensor, a light with effects and its speed.

The panel announces them beside local_io ("local_devices"), because a Bridge
before v0.9.12 refuses a whole local_io list with a type it does not know. It
sends each event once, not retained.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
import sys
import types
import unittest
from unittest import mock

from test_view_navigation import ROOT

BASE = "hometiles/panel"
FIRMWARE = ROOT.parents[2] / "HomeTiles"
# The announcement of tools/tests/io/test-hardware-io-inputs.mjs (firmware).
BELL = {"id": "button_1", "entity_id": "event.test_panel_bell", "type": "button", "name": "Bell"}
KNOB = {"id": "encoder_1", "entity_id": "event.test_panel_living_room", "type": "encoder",
        "name": "Living Room", "button": True}
RELAY = {"id": "switch_1", "entity_id": "switch.test_panel_door", "type": "relay", "name": "Door"}
HUMIDITY = {"id": "dht_1_humidity", "entity_id": "sensor.test_panel_bath_humidity", "type": "humidity",
            "name": "Bath Luftfeuchte", "unit": "%", "precision": 1}
STRIP = {"id": "led_1", "entity_id": "light.test_panel_frame", "type": "led", "name": "Frame",
         "effects": ["off", "rainbow", "color_cycle", "breathe", "chase", "sparkle", "fire"]}
FIRMWARE_STATE = ('{"state":"on","brightness":200,"brightness_pct":78,"rgb_color":[255,0,0],"effect":"rainbow",'
                  '"speed":70,"color_mode":"rgb","supported_color_modes":["rgb"]}')


class FakeMqtt(types.ModuleType):
    def __init__(self):
        super().__init__("homeassistant.components.mqtt")
        self.subscriptions = {}
        self.published = []
        self.ReceiveMessage = types.SimpleNamespace

    async def async_subscribe(self, hass, topic, handler, qos=0, encoding="utf-8"):
        self.subscriptions.setdefault(topic, []).append(handler)
        return lambda: self.subscriptions[topic].remove(handler)

    async def async_publish(self, hass, topic, payload, qos=0, retain=False):
        self.published.append((topic, json.loads(payload), retain))


class FakeEntity:
    """What the platforms use of Home Assistant's Entity."""

    _attr_available = True

    def async_write_ha_state(self):
        self.written = getattr(self, "written", 0) + 1

    async def async_added_to_hass(self):
        pass

    async def async_will_remove_from_hass(self):
        pass


class FakeLight(FakeEntity):
    _attr_is_on = None
    _attr_brightness = None
    _attr_rgb_color = None
    _attr_effect = None


class FakeNumber(FakeEntity):
    _attr_native_value = None


class FakeEvent:
    """Home Assistant's EventEntity: refuses an event it was not told about."""

    _attr_available = True

    def __init__(self):
        raise AssertionError("EventEntity has no constructor of its own")

    def _trigger_event(self, event_type, event_attributes=None):
        if event_type not in self._attr_event_types:
            raise ValueError(event_type)
        self.__dict__.setdefault("events", []).append((event_type, event_attributes))

    def async_write_ha_state(self):
        self.written = getattr(self, "written", 0) + 1

    async def async_added_to_hass(self):
        pass

    async def async_will_remove_from_hass(self):
        pass


def load_platforms(fake_mqtt):
    package_name = "_hometiles_inputs_testpkg"
    for name in [name for name in sys.modules if name.startswith(package_name)]:
        del sys.modules[name]
    package = types.ModuleType(package_name)
    package.__path__ = [str(ROOT)]
    modules = {name: types.ModuleType(name) for name in (
        "homeassistant", "homeassistant.components", "homeassistant.components.event",
        "homeassistant.components.light", "homeassistant.components.number", "homeassistant.components.sensor",
        "homeassistant.config_entries", "homeassistant.core", "homeassistant.helpers",
        "homeassistant.helpers.device_registry", "homeassistant.helpers.entity")}
    light = modules["homeassistant.components.light"]
    light.LightEntity = FakeLight
    light.ColorMode = types.SimpleNamespace(RGB="rgb", BRIGHTNESS="brightness")
    light.LightEntityFeature = types.SimpleNamespace(EFFECT=4)
    light.ATTR_BRIGHTNESS, light.ATTR_RGB_COLOR, light.ATTR_EFFECT = "brightness", "rgb_color", "effect"
    number = modules["homeassistant.components.number"]
    number.NumberEntity = FakeNumber
    number.NumberMode = types.SimpleNamespace(SLIDER="slider", BOX="box")
    sensor = modules["homeassistant.components.sensor"]
    sensor.SensorEntity = FakeEntity
    sensor.SensorDeviceClass = types.SimpleNamespace(TEMPERATURE="temperature", HUMIDITY="humidity", BATTERY="battery")
    sensor.SensorStateClass = types.SimpleNamespace(MEASUREMENT="measurement")
    modules["homeassistant.helpers.entity"].EntityCategory = types.SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")
    modules["homeassistant.components"].mqtt = fake_mqtt
    event = modules["homeassistant.components.event"]
    event.EventEntity = FakeEvent
    event.EventDeviceClass = types.SimpleNamespace(BUTTON="button")
    modules["homeassistant.config_entries"].ConfigEntry = object
    modules["homeassistant.core"].HomeAssistant = object
    modules["homeassistant.core"].callback = lambda function: function
    modules["homeassistant.helpers.device_registry"].DeviceInfo = dict
    stubs = {package_name: package, "homeassistant.components.mqtt": fake_mqtt, **modules}
    with mock.patch.dict(sys.modules, stubs):
        return {name: importlib.import_module(f"{package_name}.{name}")
                for name in ("event", "light", "number", "sensor", "local_io")}


def entry(**data):
    return types.SimpleNamespace(
        entry_id="e1", options={},
        data={"device_id": "mac", "base_topic": BASE, "model": "test_panel", **data})


class PanelInputsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mqtt = FakeMqtt()
        self.platforms = load_platforms(self.mqtt)
        self.module, self.local_io = self.platforms["event"], self.platforms["local_io"]

    async def created(self, config_entry, platform="event"):
        result = []
        await self.platforms[platform].async_setup_entry(None, config_entry, result.extend)
        for entity in result:
            entity.hass = None
            await entity.async_added_to_hass()
        return result

    async def send(self, leaf, payload, retain=False):
        topic = f"{BASE}/stat/{leaf}"
        for handler in list(self.mqtt.subscriptions[topic]):
            await handler(types.SimpleNamespace(topic=topic, payload=payload, retain=retain))

    async def test_a_button_and_an_encoder(self):
        bell, knob = await self.created(entry(local_io=[RELAY], local_devices=[BELL, KNOB]))
        self.assertEqual((bell.entity_id, bell._attr_name), ("event.test_panel_bell", "Bell"))
        self.assertEqual(bell._attr_unique_id, "mac_local_io_button_button_1")
        self.assertEqual(knob._attr_unique_id, "mac_local_io_encoder_encoder_1")
        self.assertEqual(bell._attr_event_types, ["press", "double_press", "long_press"])
        self.assertEqual(knob._attr_event_types,
                         ["turn_left", "turn_right", "press", "double_press", "long_press"])
        self.assertEqual((bell._attr_device_class, knob._attr_device_class), ("button", None))
        [plain] = await self.created(entry(local_io=[], local_devices=[dict(KNOB, button=False)]))
        self.assertEqual(plain._attr_event_types, ["turn_left", "turn_right"],
                         "an encoder without a push button")
        self.assertEqual(await self.created(entry(local_io=[RELAY])), [])

    async def test_events_arrive_once_and_only_fresh(self):
        bell, knob = await self.created(entry(local_io=[], local_devices=[BELL, KNOB]))
        # The exact payloads of the firmware's test.
        await self.send("io/button_1", '{"event_type":"press"}')
        await self.send("io/encoder_1", '{"event_type":"turn_right","steps":3}')
        await self.send("io/encoder_1", '{"event_type":"long_press"}')
        self.assertEqual(bell.events, [("press", {})])
        self.assertEqual(knob.events, [("turn_right", {"steps": 3}), ("long_press", {})])
        self.assertEqual((bell.written, knob.written), (1, 2))
        await self.send("io/button_1", '{"event_type":"press"}', retain=True)
        for payload in ("", "ON", "21.5", "[]", '"press"', '{"event_type":"turn_left","steps":1}',
                        '{"event_type":["press"]}', '{"event_type":"explode"}'):
            await self.send("io/button_1", payload)
        for steps in ("0", "-1", "true", "1.5", '"3"', "70000", "null"):
            await self.send("io/encoder_1", '{"event_type":"turn_left","steps":%s}' % steps)
        self.assertEqual((len(bell.events), len(knob.events)), (1, 2))

    async def test_available_follows_the_panel(self):
        [bell] = await self.created(entry(local_io=[], local_devices=[BELL]))
        self.assertTrue(bell._attr_available)
        for payload, available in (("0", False), ("1", True), ("nonsense", True)):
            await self.send("connected", payload)
            self.assertIs(bell._attr_available, available, payload)
        await bell.async_will_remove_from_hass()
        self.assertEqual([topic for topic, handlers in self.mqtt.subscriptions.items() if handlers], [])

    def test_a_newer_type_costs_nothing_but_itself(self):
        normalise = self.local_io.normalise_local_devices
        servo = {"id": "servo_1", "type": "servo", "name": "Flap", "entity_id": "number.flap"}
        self.assertEqual([item["id"] for item in normalise([servo, BELL])], ["button_1"])
        self.assertEqual(normalise(None), [])
        for broken in ({}, "button", [1], [dict(BELL, id="")], [dict(BELL, entity_id="switch.bell")],
                       [BELL, BELL]):
            with self.assertRaises(ValueError, msg=broken):
                normalise(broken)
        # A list that cannot be read takes neither the relays nor the sensors along.
        stored = entry(local_io=[RELAY], local_devices=[{"type": "button"}])
        with self.assertLogs(self.local_io._LOGGER, "WARNING"):
            self.assertEqual([item["id"] for item in self.local_io.entry_local_io(stored)], ["switch_1"])
        # The relays' own list stays as strict as it was.
        with self.assertRaises(ValueError):
            self.local_io.normalise_local_io([BELL])

    def test_the_event_platform_only_for_panels_with_inputs(self):
        tree = ast.parse((ROOT / "__init__.py").read_text(encoding="utf-8"))
        wanted = {"PLATFORMS", "ASSIST_PLATFORMS", "MESSAGE_PLATFORMS", "INPUT_PLATFORMS"}
        body = [node for node in tree.body
                if getattr(node, "name", None) == "entry_platforms"
                or isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) in wanted]
        scope = {"supports": lambda data, capability: False, "merged_capabilities_data": lambda item: {},
                 "dashboard_reachable": lambda item: False,
                 "entry_local_io": self.local_io.entry_local_io,
                 "LOCAL_DEVICE_TYPES": self.local_io.LOCAL_DEVICE_TYPES, "LOCAL_IO_LED": self.local_io.LOCAL_IO_LED}
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
            ast.alias(name="annotations")], level=0), *body], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "__init__.py", "exec"), scope)
        self.assertNotIn("event", scope["entry_platforms"](entry(local_io=[RELAY])))
        self.assertIn("event", scope["entry_platforms"](entry(local_io=[RELAY], local_devices=[KNOB])))
        strip = scope["entry_platforms"](entry(local_io=[], local_devices=[STRIP, HUMIDITY]))
        self.assertEqual(("event" in strip, strip.count("number")), (False, 1), "an LED strip brings its speed")

    def test_every_language_names_the_events(self):
        names = self.local_io.TURN_EVENTS + self.local_io.PRESS_EVENTS
        files = [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]
        self.assertGreater(len(files), 10)
        for path in files:
            texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["event"]["panel_input"]
            states = texts["state_attributes"]["event_type"]["state"]
            self.assertEqual(sorted(states), sorted(names), path.name)
            self.assertEqual(len(set(states.values())), len(names), path.name)

    async def test_a_dht_humidity(self):
        sensors = await self.created(entry(local_io=[], local_devices=[HUMIDITY]), "sensor")
        [humidity] = [item for item in sensors if getattr(item, "_attr_device_class", None) == "humidity"]
        self.assertEqual((humidity.entity_id, humidity._attr_name, humidity._attr_native_unit_of_measurement),
                         ("sensor.test_panel_bath_humidity", "Bath Luftfeuchte", "%"))
        self.assertEqual(humidity._attr_unique_id, "mac_local_io_humidity_dht_1_humidity")
        await self.send("io/dht_1_humidity", "45.3")
        self.assertEqual((humidity._attr_native_value, humidity._attr_available), (45.3, True))
        await self.send("io/dht_1_humidity", "unavailable")
        self.assertFalse(humidity._attr_available)

    async def test_an_led_strip(self):
        lights = await self.created(entry(local_io=[], local_devices=[STRIP]), "light")
        [strip] = [item for item in lights if getattr(item, "_attr_translation_key", "") == "panel_strip"]
        self.assertEqual((strip.entity_id, strip._attr_name, strip._attr_unique_id),
                         ("light.test_panel_frame", "Frame", "mac_local_io_led_led_1"))
        self.assertEqual(strip._attr_effect_list, ["off", "rainbow", "color_cycle", "breathe", "chase", "sparkle", "fire"])
        self.assertFalse(strip._attr_available, "nothing known before the panel reports")
        await self.send("io/led_1", FIRMWARE_STATE)
        self.assertEqual((strip._attr_is_on, strip._attr_brightness, strip._attr_rgb_color, strip._attr_effect, strip._attr_available),
                         (True, 200, (255, 0, 0), "rainbow", True))
        await strip.async_turn_on(brightness=128, rgb_color=(0, 0, 255))
        await strip.async_turn_on(effect="fire")
        await strip.async_turn_off()
        self.assertEqual(self.mqtt.published, [
            ("hometiles/panel/cmnd/io/led_1", {"state": "on", "brightness": 128, "rgb_color": [0, 0, 255]}, False),
            ("hometiles/panel/cmnd/io/led_1", {"state": "on", "effect": "fire"}, False),
            ("hometiles/panel/cmnd/io/led_1", {"state": "off"}, False)])
        await self.send("io/led_1", "nonsense")
        self.assertTrue(strip._attr_available)
        await self.send("io/led_1", "unavailable")
        self.assertFalse(strip._attr_available)
        await self.send("connected", "1")
        await self.send("io/led_1", FIRMWARE_STATE.replace('"on"', '"off"', 1))
        self.assertEqual((strip._attr_is_on, strip._attr_available), (False, True))

    async def test_an_led_strips_speed(self):
        [speed] = await self.created(entry(local_io=[], local_devices=[STRIP]), "number")
        self.assertEqual((speed.entity_id, speed._attr_unique_id, speed._attr_translation_placeholders),
                         ("number.test_panel_frame_speed", "mac_local_io_led_led_1_speed", {"name": "Frame"}))
        await self.send("io/led_1", FIRMWARE_STATE)
        self.assertEqual(speed._attr_native_value, 70)
        await speed.async_set_native_value(84.6)
        self.assertEqual(self.mqtt.published, [("hometiles/panel/cmnd/io/led_1", {"speed": 85}, False)])
        self.assertEqual(self.local_io.local_io_unique_ids("mac", self.local_io.normalise_local_devices([STRIP])[0]),
                         ["mac_local_io_led_led_1", "mac_local_io_led_led_1_speed"])

    def test_effect_names_are_checked(self):
        [strip] = self.local_io.normalise_local_devices([dict(STRIP, effects=["rainbow", "rainbow", "Bad Name", 7, "x" * 40, "fire"])])
        self.assertEqual(strip["effects"], ["off", "rainbow", "fire"])
        self.assertIsNone(self.local_io.parse_light_payload('{"state":"dim"}'))
        self.assertEqual(self.local_io.parse_light_payload('{"state":"on","brightness":300,"rgb_color":[1,2],"speed":0}'), {"on": True})

    def test_every_language_names_the_effects_and_the_speed(self):
        for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
            texts = json.loads(path.read_text(encoding="utf-8"))["entity"]
            effects = texts["light"]["panel_strip"]["state_attributes"]["effect"]["state"]
            self.assertEqual(list(effects), STRIP["effects"], path.name)
            self.assertIn("{name}", texts["number"]["strip_speed"]["name"], path.name)

    @unittest.skipUnless(FIRMWARE.is_dir(), "the firmware is not checked out beside the Bridge")
    def test_the_firmware_has_the_same_effects(self):
        source = FIRMWARE / "src" / "io" / "led_effects.h"
        if not source.is_file():
            self.skipTest("this firmware has no LED strips yet")
        names = re.search(r"kNames\[\] = \{([^}]*)\}", source.read_text(encoding="utf-8")).group(1)
        self.assertEqual(re.findall(r'"([a-z_]+)"', names), STRIP["effects"])

    @unittest.skipUnless(FIRMWARE.is_dir(), "the firmware is not checked out beside the Bridge")
    def test_the_firmware_uses_the_same_names(self):
        source = (FIRMWARE / "src" / "io" / "input_gestures.h")
        if not source.is_file():
            self.skipTest("this firmware has no inputs yet")
        text = source.read_text(encoding="utf-8")
        for name in self.local_io.TURN_EVENTS + self.local_io.PRESS_EVENTS:
            self.assertIn(f'return "{name}";', text)


if __name__ == "__main__":
    unittest.main()
