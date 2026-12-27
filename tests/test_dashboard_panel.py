"""A panel's dashboard in Home Assistant: over the real link broker, which
entities a tile may use, the kept undo steps, the screenshot and the actions.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl

import test_link_protocol
from test_dashboard import FakePanel
from test_dashboard_llm import Coerce, HomeAssistantError, Invalid, Marker, Unauthorized

BROKER = test_link_protocol.load_link_module("link_broker")
JPEG = b"\xff\xd8screen\xff\xd9"


class Session:
    """The panel's end of the link: answers like web_admin_remote.cpp."""

    device_id = "ABC"
    base = "hometiles"
    ha_prefix = "ha"
    mode = "session"

    def __init__(self, broker, panel):
        self.broker, self.panel, self.seen = broker, panel, []
        self.subscriptions = set()

    def send_publish(self, topic, payload, retain):
        asked = json.loads(payload)
        self.seen.append((topic, retain, asked["m"], asked["p"]))

        async def answer():
            if asked["p"] == "/api/screenshot":
                said = b"200 image/jpeg\n" + JPEG
            else:
                body = await self.panel.request(asked["m"], asked["p"], *(
                    [dict(parse_qsl(asked["q"], keep_blank_values=True))]
                    + ([[dict(parse_qsl(one, keep_blank_values=True)) for one in asked["t"].split("\n")]] if "t" in asked else [])))
                status = 409 if isinstance(body, dict) and body.get("success") is False else 200
                said = f"{status} application/json\n".encode() + json.dumps(body).encode()
            self.broker.panel_publish(self, f"hometiles/stat/dashboard/{asked['id']}", said, False)
        asyncio.get_running_loop().create_task(answer())


class Store:
    kept: dict = {}

    def __init__(self, _hass, _version, key):
        self.key = key

    async def async_load(self):
        return self.kept.get(self.key)

    def async_delay_save(self, data, _delay):
        self.kept[self.key] = json.loads(json.dumps(data()))


class Either:
    """vol.Any, vol.All, vol.Length and the like: only that they are there."""

    def __init__(self, *_args, **_named):
        pass


def modules(broker):
    def module(name, **what):
        made = types.ModuleType(name)
        made.__dict__.update(what)
        return made
    made = {
        "homeassistant": module("homeassistant", __path__=[]),
        "homeassistant.config_entries": module("ce", ConfigEntry=object),
        "homeassistant.core": module("core", HomeAssistant=object, ServiceCall=object, callback=lambda f: f,
                                     SupportsResponse=types.SimpleNamespace(ONLY="only", OPTIONAL="optional")),
        "homeassistant.exceptions": module("ex", HomeAssistantError=HomeAssistantError, Unauthorized=Unauthorized),
        "homeassistant.helpers": module("helpers", __path__=[], device_registry=module(
            "dr", async_get=lambda hass: types.SimpleNamespace(async_get=lambda key: types.SimpleNamespace(
                config_entries={"e1"}) if key == "device-1" else None),
            async_entries_for_config_entry=lambda registry, entry_id: [types.SimpleNamespace(name_by_user="Küche")]),
            config_validation=module("cv", string=str, positive_int=int, ensure_list=list)),
        "homeassistant.helpers.entity_registry": module("er", async_get=lambda hass: types.SimpleNamespace(
            async_get_entity_id=lambda platform, domain, unique_id: hass.own.get((platform, unique_id)))),
        "homeassistant.helpers.storage": module("storage", Store=Store),
        "homeassistant.helpers.entity": module("entity", EntityCategory=types.SimpleNamespace(DIAGNOSTIC="diagnostic")),
        "homeassistant.components": module("components", __path__=[]),
        "homeassistant.components.button": module("button", ButtonEntity=object),
        "homeassistant.components.image": module("image", ImageEntity=type("ImageEntity", (), {
            "__init__": lambda self, hass: None, "async_write_ha_state": lambda self: self.written.append(1),
            "async_on_remove": lambda self, what: None, "async_added_to_hass": lambda self: asyncio.sleep(0)})),
        "homeassistant.util": module("util", __path__=[], dt=module("dt", utcnow=lambda: types.SimpleNamespace(
            isoformat=lambda: "2026-12-27T00:00:00+00:00"))),
        "voluptuous": module("voluptuous", Optional=Marker, Required=Marker, Coerce=Coerce, Any=Either, All=Either,
                             Length=Either, Schema=lambda fields: fields, Invalid=Invalid),
        f"{test_link_protocol.PACKAGE}.link_mqtt": module("lm", link_broker=lambda hass: broker),
        f"{test_link_protocol.PACKAGE}.device_helpers": module("dh", entry_device_id=lambda e: "ABC", entry_device_info=lambda e: {}),
    }
    for name, one in made.items():
        parent, _, leaf = name.rpartition(".")
        if parent in made:
            setattr(made[parent], leaf, one)
    return made


FRESH = ("dashboard_panel", "dashboard_actions", "dashboard_entities")


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        Store.kept = {}
        self.broker = BROKER.LinkBroker()
        self.fake = FakePanel()
        self.session = Session(self.broker, self.fake)
        self.broker.attach(self.session)
        self.broker.panel_subscribe(self.session, "hometiles/cmnd/dashboard")
        patched = patch.dict(sys.modules, modules(self.broker))
        patched.start()
        self.addCleanup(patched.stop)
        for name in FRESH:
            sys.modules.pop(f"{test_link_protocol.PACKAGE}.{name}", None)
        self.module, self.actions, self.entities = (test_link_protocol.load_link_module(name) for name in FRESH)
        self.secured = True
        self.released = {}
        self.services = {}
        states = {"light.lamp", "sensor.power", "lock.door"}
        admin = types.SimpleNamespace(is_admin=True)

        async def user(key):
            return admin if key == "boss" else types.SimpleNamespace(is_admin=False)
        self.hass = types.SimpleNamespace(
            data={}, loop=asyncio.get_running_loop(), auth=types.SimpleNamespace(async_get_user=user),
            states=types.SimpleNamespace(get=lambda entity: entity if entity in states else None),
            services=types.SimpleNamespace(
                has_service=lambda domain, name: name in self.services,
                async_register=lambda domain, name, run, **more: self.services.__setitem__(name, (run, more))))
        self.remote = await self.make()

    async def make(self):
        async def energy(full):
            return [{"v": "sensor.kwh"}, *([{"v": "sensor.gas"}] if full else [])]
        self.bridge = types.SimpleNamespace(_panel_secured=lambda: self.secured, _energy_search_entries=energy,
                                            _released_for_list=lambda key: self.released.get(key, []))
        entry = types.SimpleNamespace(entry_id="e1", title="Kitchen panel")
        remote = self.module.PanelRemote(self.hass, entry, self.bridge, "hometiles")
        self.bridge.dashboard_remote = remote
        self.hass.data["tab5_lvgl"] = {"entries": {"e1": self.bridge}}
        await remote.async_start()
        return remote

    async def refused(self, awaitable, *words):
        with self.assertRaises(Exception) as caught:
            await awaitable
        for word in words:
            self.assertIn(word, str(caught.exception))

    async def test_over_the_link(self):
        made = await self.remote.dashboard.set_tile(type="switch", entity_id="light.lamp", title="Lamp & co = ä")
        self.assertEqual(made["tile"]["title"], "Lamp & co = ä")
        self.assertTrue(all(topic == "hometiles/cmnd/dashboard" and not retain for topic, retain, _, _ in self.session.seen))
        self.broker.detach(self.session)
        await self.refused(self.remote.dashboard.read_page(), "Kitchen panel", "not connected")

    async def test_the_panel_says_whether_it_knows_a_question(self):
        link = self.remote._link
        self.assertFalse(link.knows_again)
        await self.remote.dashboard.overview()
        self.assertFalse(link.knows_again, "older firmware")
        real = self.fake.GET_api_dashboard
        self.fake.GET_api_dashboard = lambda form: {**real(form), "resend": True, "last": "18 tiles: save=400 ms"}
        self.assertEqual((await self.remote.dashboard.overview())["last_change"], "18 tiles: save=400 ms")
        self.assertTrue(link.knows_again)
        self.fake.GET_api_dashboard = real  # Another firmware after an update.
        await self.remote.dashboard.overview()
        self.assertFalse(link.knows_again)

    async def test_several_tiles_over_the_link(self):
        # Line breaks and every sign in a title stay in their own tile.
        titles = ["A\nB & c=ä", "50 % \"x\"", "+1"]
        said = await self.remote.dashboard.fill_page([{"type": "switch", "entity": "light.lamp", "title": title} for title in titles])
        self.assertEqual([tile["title"] for tile in said["tiles"]], titles)
        self.assertEqual([one[3] for one in self.session.seen if one[2] == "POST"], ["/api/tiles/together"])
        await self.refused(self.remote.dashboard.fill_page([{"type": "switch", "entity": "light.none", "title": "Gone"}]),
                           "tiles[0] Gone", "light.none is not in Home Assistant")
        # The largest page there is fits into one message.
        self.fake.cols, self.fake.rows, self.fake.pages = 8, 4, {0: {}}
        many = [{"type": "sensor", "entity": "sensor.power", "title": f"A long title of tile {n}", "size": [1, 0.5],
                 "colors": {"icon_color": "#FF9800", "number_colors": {"min": 0, "max": 100, "blend": True, "stops": [
                     {"from": 0, "color": "#42A5F5"}, {"from": 50, "color": "#66BB6A"}, {"from": 80, "color": "#EF5350"}]}}}
                for n in range(64)]
        self.assertEqual(len((await self.remote.dashboard.fill_page(many))["tiles"]), 64)

    async def test_undo_survives_a_restart(self):
        await self.remote.dashboard.set_tile(type="switch", entity_id="light.lamp")
        await self.remote.async_stop()
        again = await self.make()
        self.assertEqual((await again.dashboard.undo())["done"], "removed again")

    async def test_entities_a_tile_may_use(self):
        add = lambda type_, entity: self.remote.dashboard.set_tile(type=type_, entity_id=entity)
        await self.refused(add("switch", "light.unknown"), "light.unknown is not in Home Assistant")
        await self.refused(add("energy", "sensor.other"), "no source of the Energy dashboard", "sensor.gas")
        await add("energy", "sensor.gas")
        await add("lock", "lock.door")
        self.secured = False
        await self.refused(add("lock", "lock.door"), "Web Admin password")
        await self.refused(add("switch", "light.lamp"), "may not use light.lamp yet", "Configure")
        await self.refused(add("energy", "sensor.gas"), "may not use sensor.gas yet")
        self.released = {"switches": ["light.lamp"]}
        await add("switch", "light.lamp")

    async def test_entities_are_found_by_what_people_call_them(self):
        def state(entity, name, **attributes):
            return types.SimpleNamespace(entity_id=entity, name=name, attributes=attributes, state="on")
        there = {one.entity_id: one for one in (
            state("light.deckenlampe_couch", "Deckenlampe Couch"), state("light.couch", "Couch"),
            state("light.stehlampe", "Stehlampe"), state("scene.tv", "TV"), state("person.anna", "Anna"),
            state("sensor.couch", "Temperatur", unit_of_measurement="°C", device_class="temperature"),
            *(state(f"light.spot_{n}", f"Spot {n}") for n in range(60)))}
        areas = {"light.stehlampe": "Couch-Ecke", "sensor.couch": "Wohnzimmer"}
        self.hass.states = types.SimpleNamespace(
            get=there.get, async_all=lambda domains: [one for one in there.values() if one.entity_id.split(".")[0] in domains])
        self.bridge._search_entries = lambda ids: [{"v": one, "t": there[one].name, "a": areas.get(one, ""), "d": ""} for one in ids]

        async def names(*what):
            return [one["entity"] for one in (await self.remote.async_find_entities(*what))["entities"]]
        self.assertEqual(await names("Couch-Deckenlampe"), ["light.deckenlampe_couch"], "in any order")
        self.assertEqual(await names("couch", "switch"), ["light.couch", "light.deckenlampe_couch", "light.stehlampe"],
                         "the name itself first, the area last")
        self.assertEqual((await self.remote.async_find_entities("temperatur"))["entities"],
                         [{"entity": "sensor.couch", "name": "Temperatur", "area": "Wohnzimmer", "unit": "°C", "kind": "temperature"}])
        self.assertEqual(await names("tv", "button"), ["scene.tv"])
        self.assertEqual(await names("anna"), [], "nothing a tile takes")
        self.assertEqual(await names("", "energy"), ["sensor.kwh", "sensor.gas"])
        many = await self.remote.async_find_entities("spot")
        self.assertEqual((len(many["entities"]), many["more"][:7]), (40, "20 more"))
        for wrong, words in (("lamp", "no tile type"), ("clock", "takes no entity")):
            await self.refused(self.remote.async_find_entities("", wrong), words)
        # Without a Web Admin password only what was released, and it says so.
        self.secured = False
        self.released = {"switches": ["light.couch"]}
        self.assertEqual(await names("couch"), ["light.couch"])
        self.assertIn("no Web Admin password", (await self.remote.async_find_entities("stehlampe"))["note"])
        self.assertEqual(await names("", "energy"), ["sensor.kwh"])

    async def test_the_panels_own_settings(self):
        def state(entity, value, **attributes):
            return types.SimpleNamespace(entity_id=entity, state=value, attributes=attributes)
        there = {one.entity_id: one for one in (
            state("light.p_brightness", "on", brightness=128), state("switch.p_standby", "off"),
            state("select.p_night", "dim", options=["normal", "dim", "off"]), state("time.p_start", "22:00:00"),
            state("number.p_night", "5", min=1, max=100),
            state("select.p_view", "Home", options=["Home", "Screensaver", "Home / Licht [f:7]", "Home / Lamp [t:12]"],
                  view_targets={"home": "Home", "screensaver": "Screensaver", "folder:7": "Home / Licht [f:7]",
                                "tile:12": "Home / Lamp [t:12]"}),
            state("light.p_saver", "unavailable"))}
        self.hass.own = {("light", "ABC_display_brightness_light"): "light.p_brightness", ("switch", "ABC_display_sleep"): "switch.p_standby",
                         ("select", "ABC_night_mode"): "select.p_night", ("time", "ABC_night_start"): "time.p_start",
                         ("number", "ABC_night_brightness"): "number.p_night", ("select", "ABC_view"): "select.p_view",
                         ("light", "ABC_screensaver_brightness_light"): "light.p_saver",
                         ("switch", "ABC_microphone"): "switch.p_microphone"}
        self.hass.states = types.SimpleNamespace(get=there.get)
        done = []

        async def call(domain, name, data, blocking, context):
            self.assertTrue(blocking)
            done.append((domain, name, data))
            if name == "select_option":
                there[data["entity_id"]].state = data["option"]
        self.hass.services.async_call = call
        said = self.remote.settings()
        self.assertEqual({name: one["value"] for name, one in said.items()}, {
            "brightness": 50, "screensaver_brightness": None, "standby": False, "night_mode": "dim", "night_start": "22:00",
            "night_brightness": 5, "page_shown": "Home"})
        self.assertEqual((said["night_mode"]["takes"], said["night_brightness"]["takes"]), (["normal", "dim", "off"], "1 to 100"))
        json.dumps(said)
        change = self.remote.async_change_setting
        self.assertEqual(await change("night_mode", "OFF"), {"done": "changed", "setting": "night_mode", "before": "dim", "value": "off"})
        for name, value in (("brightness", "30%"), ("standby", "True"), ("night_start", "21:30"), ("night_brightness", 8),
                            ("page_shown", "home / lamp [t:12]"), ("page_shown", "Screensaver")):
            await change(name, value)
        self.assertEqual(done[1:], [
            ("light", "turn_on", {"entity_id": "light.p_brightness", "brightness_pct": 30}),
            ("switch", "turn_on", {"entity_id": "switch.p_standby"}),
            ("time", "set_value", {"entity_id": "time.p_start", "time": "21:30:00"}),
            ("number", "set_value", {"entity_id": "number.p_night", "value": 8.0}),
            ("select", "select_option", {"entity_id": "select.p_view", "option": "Home / Lamp [t:12]"}),
            ("select", "select_option", {"entity_id": "select.p_view", "option": "Screensaver"})])
        done.clear()
        # A page opens the direct way: by its number, its name, its long name,
        # also one the list does not have yet.
        self.fake.folders |= {7: ("Licht", 0), 8: ("New", 0)}
        for value, page in (("Home / Licht [f:7]", 7), ("home", 0), ("licht", 7), (8, 8), ("Home / New [f:8]", 8), ("0", 0)):
            self.fake.shown = None
            self.assertEqual((await change("page_shown", value))["page"], page)
            self.assertEqual(self.fake.shown, page)
        await self.refused(change("page_shown", "Attic"), "there is no page 'Attic'", "Licht (7)")
        self.assertEqual(done, [])
        for name, value, words in (("brightness", 0, "1 to 100"), ("brightness", "bright", "1 to 100"), ("night_mode", "loud", "normal, dim, off"),
                                   ("night_start", "late", "HH:MM"), ("standby", "maybe", "true or false"),
                                   ("microphone", "off", "no setting"), ("theme", "dark", "there are: brightness")):
            await self.refused(change(name, value), words)
        # The panel's switch counts for its settings too.
        self.fake.changes = False
        await self.refused(change("brightness", 40), "Settings > System > Security")
        self.assertEqual(done, [])

    async def test_every_setting_is_one_of_the_bridges_entities(self):
        settings = test_link_protocol.load_link_module("dashboard_settings").SETTINGS
        root = Path(test_link_protocol.__file__).resolve().parents[1] / "custom_components/tab5_lvgl"
        for name, setting in settings.items():
            for platform, suffix in setting.entities:
                source = (root / f"{platform}.py").read_text(encoding="utf-8")
                self.assertTrue(f"{suffix}\"" in source or f'"{suffix[1:]}"' in source, f"{name}: {platform} {suffix}")
        self.assertFalse([name for name in settings if "microphone" in name or "camera" in name or "relay" in name])

    async def test_a_panel_by_name_device_or_alone(self):
        find = lambda said=None: self.module.find_panel(self.hass, said)
        for said in (None, "", "kitchen PANEL", "Küche", "device-1", "e1"):
            self.assertIs(find(said), self.remote)
        with self.assertRaises(Exception) as caught:
            find("Attic")
        self.assertIn("there are: Kitchen panel", str(caught.exception))
        self.hass.data["tab5_lvgl"]["entries"] = {}
        with self.assertRaises(Exception) as caught:
            find()
        self.assertIn("direct connection", str(caught.exception))

    async def test_the_screenshot(self):
        entry = types.SimpleNamespace(entry_id="e1")
        image, button = self.entities.HomeTilesScreenshot(self.hass, entry, self.remote), self.entities.HomeTilesScreenshotButton(entry, self.remote)
        image.written = []
        await image.async_added_to_hass()
        self.assertIsNone(await image.async_image())
        await button.async_press()
        self.assertEqual((await image.async_image(), len(image.written)), (JPEG, 1))
        self.assertIsNotNone(image._attr_image_last_updated)
        self.broker.detach(self.session)
        with self.assertRaises(HomeAssistantError):
            await button.async_press()

    async def test_the_actions(self):
        self.actions.async_register_dashboard_actions(self.hass)
        self.actions.async_register_dashboard_actions(self.hass)
        self.assertEqual(set(self.services), set(self.actions.ACTIONS))

        async def call(name, user="boss", answer=True, **data):
            return await self.services[name][0](types.SimpleNamespace(
                data=data, context=types.SimpleNamespace(user_id=user), return_response=answer))
        made = await call("set_tile", type="switch", entity="light.lamp", position=[1, 1])
        self.assertEqual(made["tile"]["position"], [1, 1])
        self.assertIsNone(await call("move_tile", answer=False, tile=made["tile"]["id"], position=[0, 0]))
        self.assertEqual((await call("get_dashboard", page="Home"))["tiles"][0]["position"], [0, 0])
        self.assertEqual((await call("get_dashboard"))["pages"][0]["name"], "Home")
        with self.assertRaises(HomeAssistantError) as caught:
            await call("delete_tile", tile=99)
        self.assertEqual(str(caught.exception), "There is no tile 99")
        with self.assertRaises(HomeAssistantError):
            await call("import_dashboard", dashboard="{no json")
        for name in ("set_tile", "undo_dashboard_change"):
            with self.assertRaises(Unauthorized):
                await call(name, user="guest")
        await call("undo_dashboard_change", user=None)  # An automation has no user.
        self.assertEqual(self.services["get_dashboard"][1]["supports_response"], "only")


if __name__ == "__main__":
    unittest.main()
