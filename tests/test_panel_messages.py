"""Status card messages (panel_messages.py) and their notify platform against HA stubs."""

from __future__ import annotations

import ast
import importlib
import json
import sys
import types
import unittest
from unittest import mock

from test_assist import BASE, FakeHass, FakeMqtt, entry, message, settle
from test_view_navigation import ROOT, load_module

MESSAGES = load_module("panel_messages")
CAPABILITIES = load_module("capabilities")


class PanelMessagesContractTest(unittest.TestCase):
    def test_topics_and_unique_id(self):
        self.assertEqual(MESSAGES.messages_command_topic(BASE), f"{BASE}/cmnd/messages")
        self.assertEqual(MESSAGES.messages_status_topic(BASE), f"{BASE}/stat/messages")
        self.assertEqual(MESSAGES.notify_unique_id("mac"), "mac_messages")

    def test_messages_is_sealed_data(self):
        self.assertIn(MESSAGES.SEALED_DATA_NAME, load_module("command_channel").SEALED_DATA)

    def test_text(self):
        self.assertEqual(MESSAGES.clean_text("  Done\n now "), "Done now")
        self.assertEqual(MESSAGES.clean_text("is done", "Washer"), "Washer: is done")
        self.assertEqual(MESSAGES.clean_text("", None), "")
        self.assertEqual(MESSAGES.clean_text(None, 5), "")
        long = MESSAGES.clean_text("ä" * 100)
        self.assertEqual(len(long.encode("utf-8")), MESSAGES.MAX_TEXT_BYTES)
        self.assertEqual(long, "ä" * 60)

    def test_icon_and_color(self):
        self.assertEqual(MESSAGES.clean_icon("mdi:Washing-Machine"), "washing-machine")
        self.assertEqual(MESSAGES.clean_icon("garage"), "garage")
        for bad in (None, "", "mdi:", "a b", "../x", "x" * 49, 7):
            self.assertIsNone(MESSAGES.clean_icon(bad), bad)
        self.assertEqual(MESSAGES.clean_color("#4da3ff"), "4DA3FF")
        self.assertEqual(MESSAGES.clean_color("FF9A3D"), "FF9A3D")
        self.assertEqual(MESSAGES.clean_color([255, 0, 16]), "FF0010")
        for bad in (None, "", "#fff", "zzzzzz", [1, 2], [1, 2, 256], [True, 0, 0], 5):
            self.assertIsNone(MESSAGES.clean_color(bad), bad)

    def test_list_newest_first_and_bounded(self):
        store = MESSAGES.PanelMessages()
        self.assertIsNone(store.add("", 0.0))
        for index in range(MESSAGES.MAX_MESSAGES + 2):
            store.add(f"m{index}", float(index), f"id{index}")
        self.assertEqual(store.count(), MESSAGES.MAX_MESSAGES)
        self.assertEqual(store.ids()[0], f"id{MESSAGES.MAX_MESSAGES + 1}")
        self.assertNotIn("id0", store.ids())
        self.assertNotIn("id1", store.ids())

    def test_same_id_replaces(self):
        store = MESSAGES.PanelMessages()
        store.add("a", 0.0, "one")
        store.add("b", 1.0, "two")
        self.assertEqual(store.add("c", 2.0, "one"), "one")
        self.assertEqual(store.ids(), ["one", "two"])
        self.assertEqual(store.entries(2.0)[0]["text"], "c")

    def test_own_id_when_none_or_invalid(self):
        store = MESSAGES.PanelMessages()
        for given in (None, "", "with space", "x" * 33):
            new_id = store.add("a", 0.0, given)
            self.assertTrue(MESSAGES.valid_message_id(new_id))
            self.assertNotEqual(new_id, given)

    def test_command_text(self):
        store = MESSAGES.PanelMessages()
        store.add("Garage is open", 10.0, "garage", "garage", "FF9A3D")
        store.add("Washer: done ä", 100.0, "wash")
        self.assertEqual(
            MESSAGES.build_messages_command(store, 190.9, "wash"),
            '{"v":1,"op":"messages","new":"wash","messages":['
            '{"id":"wash","text":"Washer: done ä","age":90},'
            '{"id":"garage","text":"Garage is open","age":180,"icon":"garage","color":"FF9A3D"}]}')
        # A filled message says so, but only with a color to fill with.
        store.add("Door", 190.0, "door", None, "F59E0B", fill=True)
        store.add("Bell", 190.0, "bell", fill=True)
        self.assertEqual(
            [entry.get("fill") for entry in store.entries(190.0)[:2]], [None, True])
        store.dismiss("door")
        store.dismiss("bell")
        # A message that is gone is not announced; an empty list is still a list.
        self.assertNotIn('"new"', MESSAGES.build_messages_command(store, 190.0, "other"))
        store.clear()
        self.assertEqual(MESSAGES.build_messages_command(store, 0.0),
                         '{"v":1,"op":"messages","messages":[]}')

    def test_age_is_bounded(self):
        store = MESSAGES.PanelMessages()
        store.add("a", 100.0, "one")
        self.assertEqual(store.entries(50.0)[0]["age"], 0)
        self.assertEqual(store.entries(1e9)[0]["age"], MESSAGES.MAX_AGE_SECONDS)

    def test_requests(self):
        parse = MESSAGES.parse_request
        self.assertEqual(parse('{"v":1,"op":"dismiss","id":"wash"}'), {"op": "dismiss", "id": "wash"})
        self.assertEqual(parse(b'{"v":1,"op":"clear"}'), {"op": "clear"})
        for bad in ("", "x", "[]", '{"v":2,"op":"clear"}', '{"v":1,"op":"dismiss"}',
                    '{"v":1,"op":"dismiss","id":"a b"}', '{"v":1,"op":"other","id":"a"}',
                    '{"v":1,"op":"dismiss","id":"' + "x" * 200 + '"}', b"\xff", None, 5):
            self.assertIsNone(parse(bad), bad)

    def test_capability_is_never_inferred(self):
        self.assertFalse(CAPABILITIES.supports({}, "messages"))
        self.assertFalse(CAPABILITIES.supports({"model": "tab5"}, "messages"))
        self.assertTrue(CAPABILITIES.supports({"capabilities": {"messages": True}}, "messages"))
        self.assertEqual(CAPABILITIES.normalise_capabilities({"messages": True}), {"messages": True})
        self.assertTrue(CAPABILITIES.stale_messages("mac_messages", {}))
        self.assertFalse(CAPABILITIES.stale_messages(
            "mac_messages", {"capabilities": {"messages": True}}))
        self.assertFalse(CAPABILITIES.stale_messages("mac_speaker", {}))

    def test_platform_registration(self):
        tree = ast.parse((ROOT / "__init__.py").read_text(encoding="utf-8"))
        values = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
                  for target in node.targets if isinstance(target, ast.Name)}
        self.assertNotIn("notify", ast.literal_eval(values["PLATFORMS"]))
        self.assertEqual(ast.literal_eval(values["MESSAGE_PLATFORMS"]), ["notify"])

    def test_translations_and_services(self):
        for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
            names = json.loads(path.read_text(encoding="utf-8"))["entity"]
            self.assertTrue(names["notify"]["messages"]["name"], path.name)
        services = (ROOT / "services.yaml").read_text(encoding="utf-8")
        for name in ("send_message:", "dismiss_message:", "message_id:", "domain: notify"):
            self.assertIn(name, services)


class PublishHelperTest(unittest.IsolatedAsyncioTestCase):
    async def test_sealed_plain_and_paired_without_bridge(self):
        published = []

        async def publish(hass, topic, payload, qos=0, retain=False):
            published.append((topic, payload, qos, retain))

        class Bridge:
            sent = []

            async def async_publish_messages_command(self, text):
                self.sent.append(text)

        bridge = Bridge()
        send = MESSAGES.async_publish_messages_command
        self.assertTrue(await send(None, bridge, True, BASE, "x", publish))
        self.assertEqual((bridge.sent, published), (["x"], []))
        self.assertFalse(await send(None, None, True, BASE, "x", publish))
        self.assertEqual(published, [])
        self.assertTrue(await send(None, None, False, BASE, "y", publish))
        self.assertEqual(published, [(f"{BASE}/cmnd/messages", "y", 0, False)])


class FakeNotifyEntity:
    hass = None
    entity_id = "notify.panel_messages"

    def __init__(self):
        self.writes = 0

    def async_write_ha_state(self):
        self.writes = getattr(self, "writes", 0) + 1

    async def async_added_to_hass(self):
        return None

    async def async_will_remove_from_hass(self):
        return None


class FakePlatform:
    def __init__(self):
        self.services = {}

    def async_register_entity_service(self, name, schema, method):
        self.services[name] = (schema, method)


class FakeBus:
    def __init__(self):
        self.events = []

    def async_fire(self, event_type, data=None):
        self.events.append((event_type, data))


class _Schema:
    """Just enough voluptuous for the service schemas."""

    @staticmethod
    def marker(key, *args, **kwargs):
        return key

    @staticmethod
    def passthrough(*args, **kwargs):
        return args[0] if args else None


def load_notify(fake_mqtt, platform):
    package_name = "_hometiles_messages_testpkg"
    package = types.ModuleType(package_name)
    package.__path__ = [str(ROOT)]
    components = types.ModuleType("homeassistant.components")
    components.mqtt = fake_mqtt
    notify = types.ModuleType("homeassistant.components.notify")
    notify.NotifyEntity = FakeNotifyEntity
    notify.NotifyEntityFeature = types.SimpleNamespace(TITLE=1)
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    core.callback = lambda func: func
    helpers = types.ModuleType("homeassistant.helpers")
    validation = types.ModuleType("homeassistant.helpers.config_validation")
    validation.string = str
    entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform.async_get_current_platform = lambda: platform
    helpers.config_validation = validation
    helpers.entity_platform = entity_platform
    device_registry = types.ModuleType("homeassistant.helpers.device_registry")
    device_registry.DeviceInfo = dict
    voluptuous = types.ModuleType("voluptuous")
    voluptuous.Required = _Schema.marker
    voluptuous.Optional = _Schema.marker
    voluptuous.Any = _Schema.passthrough
    voluptuous.Coerce = _Schema.passthrough
    stubs = {
        package_name: package,
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.components": components,
        "homeassistant.components.mqtt": fake_mqtt,
        "homeassistant.components.notify": notify,
        "homeassistant.config_entries": config_entries,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.config_validation": validation,
        "homeassistant.helpers.entity_platform": entity_platform,
        "homeassistant.helpers.device_registry": device_registry,
        "voluptuous": voluptuous,
    }
    with mock.patch.dict(sys.modules, stubs):
        return importlib.import_module(f"{package_name}.notify")


class SealingBridge:
    def __init__(self):
        self.messages = []

    async def async_publish_messages_command(self, text):
        self.messages.append(json.loads(text))


class NotifyPlatformTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mqtt = FakeMqtt()
        self.platform = FakePlatform()
        self.module = load_notify(self.mqtt, self.platform)
        self.module.MESSAGES_CONNECT_DELAY_S = 0

    async def created(self, config_entry, bridge=None):
        hass = FakeHass(bridge)
        hass.bus = FakeBus()
        added = []
        await self.module.async_setup_entry(hass, config_entry, added.extend)
        if not added:
            return None, hass
        entity = added[0]
        entity.hass = hass
        await entity.async_added_to_hass()
        return entity, hass

    async def deliver(self, topic, payload):
        await self.mqtt.subscriptions[topic](message(topic, payload))
        await settle()

    def plain(self):
        return [payload for topic, payload, *_ in self.mqtt.published
                if topic == f"{BASE}/cmnd/messages"]

    async def test_no_entity_without_the_capability(self):
        entity, _ = await self.created(entry({"audio_input": True}))
        self.assertIsNone(entity)
        self.assertEqual(self.platform.services, {})
        self.assertEqual(self.mqtt.subscriptions, {})

    async def test_entity_and_services(self):
        entity, _ = await self.created(entry({"messages": True}))
        self.assertEqual(entity._attr_unique_id, "mac_messages")
        self.assertEqual(set(self.platform.services), {"send_message", "dismiss_message"})
        self.assertEqual(self.platform.services["send_message"][1], "async_send_panel_message")
        self.assertEqual(self.platform.services["dismiss_message"][1], "async_dismiss_panel_message")
        self.assertEqual(set(self.mqtt.subscriptions),
                         {f"{BASE}/stat/connected", f"{BASE}/stat/messages"})

    async def test_a_message_waits_for_the_panel_then_goes_with_every_connect(self):
        entity, _ = await self.created(entry({"messages": True}))
        await entity.async_send_message("is done", "Washer")
        self.assertEqual(self.plain(), [])
        self.assertEqual(entity.extra_state_attributes, {"messages": 1})
        await self.deliver(f"{BASE}/stat/connected", "1")
        sent = self.plain()
        self.assertEqual(len(sent), 1)
        self.assertNotIn("new", sent[0])
        self.assertEqual(sent[0]["messages"][0]["text"], "Washer: is done")
        await self.deliver(f"{BASE}/stat/connected", "1")
        self.assertEqual(len(self.plain()), 2)

    async def test_new_message_is_announced_with_icon_and_color(self):
        entity, _ = await self.created(entry({"messages": True}))
        await self.deliver(f"{BASE}/stat/connected", "1")
        await entity.async_send_panel_message("Garage is open", None, "garage", "mdi:garage", [255, 154, 61])
        last = self.plain()[-1]
        self.assertEqual(last["new"], "garage")
        self.assertEqual(last["messages"][0]["icon"], "garage")
        self.assertEqual(last["messages"][0]["color"], "FF9A3D")
        await entity.async_send_panel_message("", None)
        self.assertEqual(self.plain()[-1], last)

    async def test_home_assistant_dismisses_one_or_all(self):
        entity, hass = await self.created(entry({"messages": True}))
        await self.deliver(f"{BASE}/stat/connected", "1")
        await entity.async_send_panel_message("a", None, "one")
        await entity.async_send_panel_message("b", None, "two")
        count = len(self.plain())
        await entity.async_dismiss_panel_message("unknown")
        self.assertEqual(len(self.plain()), count)
        await entity.async_dismiss_panel_message("one")
        self.assertEqual([m["id"] for m in self.plain()[-1]["messages"]], ["two"])
        await entity.async_dismiss_panel_message()
        self.assertEqual(self.plain()[-1]["messages"], [])
        self.assertEqual(hass.bus.events, [])

    async def test_the_panel_dismisses(self):
        entity, hass = await self.created(entry({"messages": True}))
        await self.deliver(f"{BASE}/stat/connected", "1")
        await entity.async_send_panel_message("a", None, "one")
        await entity.async_send_panel_message("b", None, "two")
        await self.deliver(f"{BASE}/stat/messages", '{"v":1,"op":"dismiss","id":"one"}')
        self.assertEqual([m["id"] for m in self.plain()[-1]["messages"]], ["two"])
        self.assertEqual(hass.bus.events, [("tab5_lvgl_message_dismissed", {
            "entity_id": "notify.panel_messages", "message_id": "one"})])
        # Dismissed twice: no second event, the panel still gets the list.
        count = len(self.plain())
        await self.deliver(f"{BASE}/stat/messages", '{"v":1,"op":"dismiss","id":"one"}')
        self.assertEqual(len(hass.bus.events), 1)
        self.assertEqual(len(self.plain()), count + 1)
        await self.deliver(f"{BASE}/stat/messages", '{"v":1,"op":"clear"}')
        self.assertEqual(self.plain()[-1]["messages"], [])
        self.assertEqual(hass.bus.events[-1][1]["message_id"], "two")
        count = len(self.plain())
        await self.deliver(f"{BASE}/stat/messages", "nonsense")
        self.assertEqual(len(self.plain()), count)

    async def test_paired_panel_gets_it_sealed_only(self):
        bridge = SealingBridge()
        entity, _ = await self.created(entry({"messages": True}, pairing_key="00" * 32), bridge)
        await self.deliver(f"{BASE}/stat/connected", "1")
        await entity.async_send_message("a")
        self.assertEqual(self.plain(), [])
        self.assertEqual(bridge.messages[-1]["messages"][0]["text"], "a")

    async def test_messages_stay_over_a_reload(self):
        entity, hass = await self.created(entry({"messages": True}))
        await entity.async_send_message("a")
        await entity.async_will_remove_from_hass()
        again = self.module.HomeTilesMessagesNotify(hass, entry({"messages": True}), BASE)
        self.assertEqual(again.extra_state_attributes, {"messages": 1})


if __name__ == "__main__":
    unittest.main()
