"""HomeTiles as an assistant's tools, against Home Assistant's own classes.

The classes below are those of homeassistant/helpers/llm.py, the parts a set
of tools touches: 2025.11 (the oldest the Bridge takes; voluptuous, plain
dictionaries as answers) and 2026.12 (probatio, ToolResult, annotations, a set
for administrators only). Home Assistant hands the arguments on unchecked.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

import test_link_protocol
from test_dashboard import FakePanel


class Invalid(Exception):
    pass


class Marker:
    def __init__(self, name, description=None):
        self.name, self.description = name, description


class Optional(Marker):
    pass


class Required(Marker):
    pass


def Coerce(kind):
    def coerce(value):
        try:
            return kind(value)
        except (TypeError, ValueError):
            raise Invalid(f"expected {kind.__name__}") from None
    return coerce


class Schema:
    """As much of voluptuous and probatio as the tools' parameters use."""

    def __init__(self, fields):
        self.fields = fields

    def __call__(self, data):
        known = {marker.name: (marker, check) for marker, check in self.fields.items()}
        for name in data:
            if name not in known:
                raise Invalid(f"extra keys not allowed @ data['{name}']")
        said = {}
        for name, (marker, check) in known.items():
            if name not in data:
                if isinstance(marker, Required):
                    raise Invalid(f"required key not provided @ data['{name}']")
                continue
            said[name] = self._check(check, data[name])
        return said

    @staticmethod
    def _check(check, value):
        if isinstance(check, list):
            if not isinstance(value, list):
                raise Invalid("expected a list")
            return [check[0](one) for one in value]
        if isinstance(check, type):
            if not isinstance(value, check):
                raise Invalid(f"expected {check.__name__}")
            return value
        return check(value)


class HomeAssistantError(Exception):
    pass


class Unauthorized(HomeAssistantError):
    def __init__(self, context=None):
        super().__init__("Unauthorized")


def home_assistant(new: bool) -> dict[str, types.ModuleType]:
    """Home Assistant's modules, of one generation."""
    schemas = types.SimpleNamespace(Schema=Schema, Optional=Optional, Required=Required, Coerce=Coerce, Invalid=Invalid)
    llm = types.ModuleType("homeassistant.helpers.llm")

    @dataclass(slots=True)
    class LLMContext:
        platform: str
        context: object
        language: str | None
        assistant: str | None
        device_id: str | None

    @dataclass(slots=True)
    class ToolInput:
        tool_name: str
        tool_args: dict

    class Tool:
        name: str
        description: str | None = None
        parameters = Schema({})

    @dataclass
    class APIInstance:
        api: object
        api_prompt: str
        llm_context: LLMContext
        tools: list
        custom_serializer: object = None

    if new:
        @dataclass(frozen=True, slots=True, kw_only=True)
        class ToolAnnotations:
            read_only: bool = False
            destructive: bool = True
            idempotent: bool = False
            open_world: bool = True

        @dataclass(slots=True)
        class ToolResult:
            data: dict
            error: bool = False

        @dataclass(slots=True, kw_only=True)
        class API:
            hass: object
            id: str
            name: str
            requires_admin: bool = False
        llm.ToolAnnotations, llm.ToolResult, llm.probatio = ToolAnnotations, ToolResult, schemas
    else:
        @dataclass(slots=True, kw_only=True)
        class API:
            hass: object
            id: str
            name: str
        llm.vol = schemas
    apis = {}
    llm.LLMContext, llm.ToolInput, llm.Tool, llm.APIInstance, llm.API = LLMContext, ToolInput, Tool, APIInstance, API
    llm.async_get_apis = lambda hass: list(apis.values())
    llm.async_register_api = lambda hass, api: apis.__setitem__(api.id, api)
    llm.selector_serializer = lambda schema: schema

    def module(name, **what):
        made = types.ModuleType(name)
        made.__dict__.update(what)
        return made
    selector = module("homeassistant.helpers.selector", ObjectSelector=lambda: lambda value: value)
    helpers = module("homeassistant.helpers", llm=llm, selector=selector, entity_registry=module("er"))
    helpers.__path__ = []
    root = module("homeassistant")
    root.__path__ = []
    return {
        "homeassistant": root, "homeassistant.helpers": helpers, "homeassistant.helpers.llm": llm,
        "homeassistant.helpers.selector": selector, "homeassistant.helpers.entity_registry": helpers.entity_registry,
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object, callback=lambda f: f),
        "homeassistant.exceptions": module("homeassistant.exceptions", HomeAssistantError=HomeAssistantError,
                                           Unauthorized=Unauthorized),
    }


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.panel = FakePanel()

    def tools(self, new: bool, admin: bool = True):
        modules = home_assistant(new)
        load = test_link_protocol.load_link_module
        dashboard = load("dashboard")
        self.asked = []

        async def find_entities(query, type_):
            self.asked.append((query, type_))
            return {"entities": []}

        async def change_setting(name, value):
            self.asked.append((name, value))
            return {"done": "changed"}
        remote = types.SimpleNamespace(name="Kitchen", dashboard=dashboard.PanelDashboard(self.panel.request),
                                       async_find_entities=find_entities, settings=lambda: {"brightness": {"value": 40}},
                                       async_change_setting=change_setting)

        def find(_hass, said=None):
            if said not in (None, "", "Kitchen"):
                raise dashboard.DashboardError(f"there is no panel {said!r}; there are: Kitchen")
            return remote

        async def require(_hass, _context):
            if not admin:
                raise Unauthorized()
        panel_module = types.ModuleType(f"{dashboard.__package__}.dashboard_panel")
        panel_module.__dict__.update(
            SCREENSHOT_UNIQUE_ID_SUFFIX="_screenshot", PanelRemote=object, find_panel=find,
            panel_remotes=lambda _hass: {"e1": remote}, async_require_admin=require,
            as_home_assistant_error=lambda error: HomeAssistantError(str(error)))
        modules[panel_module.__name__] = panel_module
        with patch.dict(sys.modules, modules):
            sys.modules.pop(f"{dashboard.__package__}.dashboard_llm", None)
            llm_module = load("dashboard_llm")
            hass = types.SimpleNamespace()
            llm_module.async_register_dashboard_api(hass)
            llm_module.async_register_dashboard_api(hass)  # Reloads register once.
            (api,) = modules["homeassistant.helpers.llm"].async_get_apis(hass)
            context = modules["homeassistant.helpers.llm"].LLMContext("test", None, "en", None, None)
            instance = asyncio.run(api.async_get_api_instance(context))
        self.api = api

        def call(name, **args):
            tool = next(tool for tool in instance.tools if tool.name == name)
            said = asyncio.run(tool.async_call(hass, modules["homeassistant.helpers.llm"].ToolInput(name, args), context))
            said = said.data if new else said
            json.dumps(said)
            return said
        return instance, call

    def test_both_generations(self):
        for new in (True, False):
            with self.subTest(new=new):
                self.setUp()
                instance, call = self.tools(new)
                self.assertEqual((self.api.id, self.api.name, getattr(self.api, "requires_admin", None)),
                                 ("hometiles", "HomeTiles", True if new else None))
                self.assertIsNotNone(instance.custom_serializer, "options are an open object")
                for tool in instance.tools:
                    self.assertEqual(tool.integration, "tab5_lvgl")
                    self.assertTrue(tool.title and tool.description)
                if new:
                    hints = {tool.name: tool.annotations for tool in instance.tools}
                    self.assertTrue(hints["hometiles__read_page"].read_only)
                    self.assertTrue(hints["hometiles__delete_tile"].destructive and not hints["hometiles__set_tile"].read_only)
                self.assertEqual(call("hometiles__list_panels")["panels"][0]["panel"], "Kitchen")
                self.assertIn("volume", call("hometiles__tile_types", type="media")["options"])
                self.assertIn("media", call("hometiles__tile_types")["types"])
                call("hometiles__set_tile", type="folder", title="Living room")
                lamp = call("hometiles__set_tile", page="Living room", type="switch", entity="light.a", position=[1, 0])
                moved = call("hometiles__move_tile", tile=lamp["tile"]["id"], to_page="Home")
                self.assertEqual((moved["page"], moved["tile"]["id"]), (0, lamp["tile"]["id"]))
                self.assertEqual(call("hometiles__undo")["done"], "moved back")
                self.assertEqual(call("hometiles__delete_tile", tile=lamp["tile"]["id"])["done"], "deleted")

    def test_arguments_as_models_write_them(self):
        _, call = self.tools(True)
        made = call("hometiles__set_tile", type="media", entity="media_player.a", position="[0, 1]", size=[2, 2],
                    options='{"volume": true}', title=None, tile=None)
        self.assertEqual((made["tile"]["position"], made["tile"]["options"]), ([0, 1], {"volume": True}))
        self.assertEqual(call("hometiles__move_tile", tile=str(made["tile"]["id"]), position=[1.0, 1])["tile"]["position"], [1, 1])
        self.assertEqual(call("hometiles__read_page", page=0)["name"], "Home")
        number = str(made["tile"]["id"])
        for places in ({number: [0, 0]}, f'{{"{number}": [2, 0, 3, 2]}}'):
            self.assertEqual(call("hometiles__arrange_page", places=places)["done"], "arranged")
        self.assertEqual(call("hometiles__read_page")["tiles"][0]["position"], [2, 0])
        lamps = [{"type": "switch", "entity": "light.a", "title": "A"}, {"type": "switch", "entity": "light.b", "title": "B"}]
        for tiles, replace in ((lamps, True), (json.dumps(lamps), "false"), (lamps, "True")):
            self.assertEqual(call("hometiles__fill_page", tiles=tiles, replace=replace)["done"], "filled")
        self.assertEqual([tile["title"] for tile in call("hometiles__read_page")["tiles"]], ["A", "B"])
        with self.assertRaises(HomeAssistantError):
            call("hometiles__fill_page", page="Home")
        call("hometiles__find_entities", query="couch")
        call("hometiles__find_entities", type="switch")
        self.assertEqual(call("hometiles__panel_settings")["brightness"]["value"], 40)
        for value in (30, True, "22:00"):
            call("hometiles__change_setting", setting="x", value=value)
        self.assertEqual(self.asked, [("couch", None), ("", "switch"), ("x", "30"), ("x", "True"), ("x", "22:00")])

    def test_the_screenshots_address_is_the_one_the_assistant_uses(self):
        modules = home_assistant(True)

        def module(name, **what):
            made = types.ModuleType(name)
            made.__dict__.update(what)
            return made

        class NoURLAvailableError(Exception):
            pass
        request = {"now": None, "own": "https://home.example"}

        def get_url(_hass, prefer_external):
            self.assertFalse(prefer_external)
            if request["own"] is None:
                raise NoURLAvailableError
            return request["own"]
        entities = [types.SimpleNamespace(entity_id="image.s3", domain="image", unique_id="ABC_screenshot", disabled=False)]
        registry = modules["homeassistant.helpers.entity_registry"]
        registry.async_get, registry.async_entries_for_config_entry = lambda _hass: None, lambda _registry, _entry: entities
        modules |= {
            "homeassistant.components": module("c", __path__=[]), "homeassistant.components.http": module("h", __path__=[]),
            "homeassistant.components.http.auth": module("a", async_sign_path=lambda _hass, path, valid: f"{path}?authSig=x"),
            "homeassistant.helpers.http": module("hh", current_request=types.SimpleNamespace(get=lambda: request["now"])),
            "homeassistant.helpers.network": module("n", NoURLAvailableError=NoURLAvailableError, get_url=get_url)}
        self.tools(True)
        package = test_link_protocol.PACKAGE
        panel_module = module(f"{package}.dashboard_panel", SCREENSHOT_UNIQUE_ID_SUFFIX="_screenshot", PanelRemote=object,
                              find_panel=None, panel_remotes=None, async_require_admin=None, as_home_assistant_error=None)
        modules[panel_module.__name__] = panel_module
        with patch.dict(sys.modules, modules):
            sys.modules.pop(f"{package}.dashboard_llm", None)
            tools = test_link_protocol.load_link_module("dashboard_llm")
            address = lambda: tools.screenshot_address(None, types.SimpleNamespace(entry=types.SimpleNamespace(entry_id="e1")))
            path = "/api/image_proxy/image.s3?authSig=x"
            self.assertEqual(address(), "https://home.example" + path)
            request["now"] = types.SimpleNamespace(url=types.SimpleNamespace(origin=lambda: "http://homeassistant.local:8123"))
            self.assertEqual(address(), "http://homeassistant.local:8123" + path)
            request["now"] = request["own"] = None
            self.assertEqual(address(), path)
            entities.clear()
            self.assertIsNone(address())

    def test_refusals_say_why(self):
        _, call = self.tools(True)
        for args, words in (({"type": "lamp"}, "no tile type"), ({"type": "switch", "colour": "red"}, "colour"),
                            ({"type": "switch", "entity": "light.a", "size": "big"}, "no JSON"),
                            ({"panel": "Attic", "type": "switch"}, "there are: Kitchen"),
                            ({"tile": "seven"}, "hometiles__set_tile")):
            with self.assertRaises(HomeAssistantError) as caught:
                call("hometiles__set_tile", **args)
            self.assertIn(words, str(caught.exception))
        with self.assertRaises(HomeAssistantError):
            call("hometiles__move_tile", position=[0, 0])

    def test_only_an_administrator_changes_something(self):
        _, call = self.tools(False, admin=False)
        self.assertEqual(call("hometiles__read_page")["name"], "Home")
        call("hometiles__find_entities")
        for name in ("hometiles__set_tile", "hometiles__move_tile", "hometiles__delete_tile", "hometiles__undo",
                     "hometiles__arrange_page", "hometiles__change_setting", "hometiles__fill_page"):
            with self.assertRaises(Unauthorized):
                call(name)
        with self.assertRaises(Unauthorized):
            call("hometiles__screenshot", page="Home")  # It turns the panel to that page.
        self.assertFalse([one for one in self.panel.asked if one[0] == "POST"])


if __name__ == "__main__":
    unittest.main()
