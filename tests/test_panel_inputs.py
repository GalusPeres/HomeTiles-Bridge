"""Push buttons and rotary encoders of a panel's I/O page as event entities.

The panel announces them beside local_io ("local_devices"), because a Bridge
before v0.9.12 refuses a whole local_io list with a type it does not know. It
sends each event once, not retained.
"""

from __future__ import annotations

import ast
import importlib
import json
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


class FakeMqtt(types.ModuleType):
    def __init__(self):
        super().__init__("homeassistant.components.mqtt")
        self.subscriptions = {}
        self.ReceiveMessage = types.SimpleNamespace

    async def async_subscribe(self, hass, topic, handler, qos=0, encoding="utf-8"):
        self.subscriptions[topic] = handler
        return lambda: self.subscriptions.pop(topic)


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


def load_event_module(fake_mqtt):
    package_name = "_hometiles_inputs_testpkg"
    for name in [name for name in sys.modules if name.startswith(package_name)]:
        del sys.modules[name]
    package = types.ModuleType(package_name)
    package.__path__ = [str(ROOT)]
    modules = {name: types.ModuleType(name) for name in (
        "homeassistant", "homeassistant.components", "homeassistant.components.event",
        "homeassistant.config_entries", "homeassistant.core", "homeassistant.helpers",
        "homeassistant.helpers.device_registry")}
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
        return (importlib.import_module(f"{package_name}.event"),
                importlib.import_module(f"{package_name}.local_io"))


def entry(**data):
    return types.SimpleNamespace(
        entry_id="e1", options={},
        data={"device_id": "mac", "base_topic": BASE, "model": "test_panel", **data})


class PanelInputsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mqtt = FakeMqtt()
        self.module, self.local_io = load_event_module(self.mqtt)

    async def created(self, config_entry):
        result = []
        await self.module.async_setup_entry(None, config_entry, result.extend)
        for entity in result:
            entity.hass = None
            await entity.async_added_to_hass()
        return result

    async def send(self, leaf, payload, retain=False):
        topic = f"{BASE}/stat/{leaf}"
        await self.mqtt.subscriptions[topic](
            types.SimpleNamespace(topic=topic, payload=payload, retain=retain))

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
        self.assertEqual(self.mqtt.subscriptions, {})

    def test_a_newer_type_costs_nothing_but_itself(self):
        normalise = self.local_io.normalise_local_devices
        light = {"id": "led_1", "type": "led", "name": "Strip", "entity_id": "light.strip"}
        self.assertEqual([item["id"] for item in normalise([light, BELL])], ["button_1"])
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
                 "entry_local_io": self.local_io.entry_local_io,
                 "LOCAL_DEVICE_TYPES": self.local_io.LOCAL_DEVICE_TYPES}
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
            ast.alias(name="annotations")], level=0), *body], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "__init__.py", "exec"), scope)
        self.assertNotIn("event", scope["entry_platforms"](entry(local_io=[RELAY])))
        self.assertIn("event", scope["entry_platforms"](entry(local_io=[RELAY], local_devices=[KNOB])))

    def test_every_language_names_the_events(self):
        names = self.local_io.TURN_EVENTS + self.local_io.PRESS_EVENTS
        files = [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]
        self.assertGreater(len(files), 10)
        for path in files:
            texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["event"]["panel_input"]
            states = texts["state_attributes"]["event_type"]["state"]
            self.assertEqual(sorted(states), sorted(names), path.name)
            self.assertEqual(len(set(states.values())), len(names), path.name)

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
