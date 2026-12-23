"""The history of a sensor on a panel's own pins (I/O page).

The panel asks by the ID it announced. The entity behind it can have another
one: renamed in Home Assistant, or with _2 for the second panel of a model.
Then the announced ID is another panel's sensor, whose graph must not appear.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import logging
import types
import unittest
from typing import Any, Dict, List, Optional, Tuple
from datetime import timedelta

from test_panel_inputs import FakeMqtt, load_platforms
from test_view_navigation import ROOT

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
TEMPERATURE = {"id": "dht_1", "entity_id": "sensor.m5stacks_tab5_bath_temperature", "type": "temperature",
               "name": "Bath Temperature", "unit": "C", "precision": 1,
               "legacy_entity_ids": ["sensor.tab5_bath"]}
HUMIDITY = {"id": "dht_1_humidity", "entity_id": "sensor.m5stacks_tab5_bath_humidity", "type": "humidity",
            "name": "Bath Humidity", "unit": "%", "precision": 1}


class Converter:
    """homeassistant.util.unit_conversion.TemperatureConverter for C and F."""

    VALID_UNITS = {"°C", "°F", "K"}

    @staticmethod
    def convert(value, from_unit, to_unit):
        assert (from_unit, to_unit) == ("°F", "°C")
        return (value - 32) / 1.8


def bridge_class(scope):
    wanted = {"_own_io_sensor", "_async_handle_history_request"}
    tree = ast.parse((ROOT / "__init__.py").read_text(encoding="utf-8"))
    methods = [node for node in ast.walk(tree)
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted]
    helpers = [node for node in tree.body if getattr(node, "name", None) in {"_try_parse_json", "_coerce_int"}]
    body = [ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *helpers,
            ast.ClassDef(name="Bridge", bases=[], keywords=[], body=methods, decorator_list=[], type_params=[])]
    namespace = dict(scope)
    exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), "__init__.py", "exec"), namespace)
    return namespace["Bridge"]


class LocalIoHistoryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        local_io = load_platforms(FakeMqtt())["local_io"]
        self.registry = {}
        self.states = {}
        self.recorded = {}
        self.published = []

        async def publish(hass, topic, payload, qos=0, retain=False):
            self.published.append(json.loads(payload))

        class Recorder:
            async def async_add_executor_job(self, target, *args):
                return target(*args)

        def fetch(hass, entity_id, start, end, points, *args, **kwargs):
            return list(self.recorded[entity_id]), 0, True

        registry = types.SimpleNamespace(
            async_get_entity_id=lambda domain, platform, unique_id: self.registry.get((domain, platform, unique_id)))
        self.Bridge = bridge_class({
            "json": json, "timedelta": timedelta, "_LOGGER": logging.getLogger("test_local_io_history"),
            "Any": Any, "Dict": Dict, "List": List, "Optional": Optional, "Tuple": Tuple,
            "STATE_HISTORY_KIND": "state", "BINARY_HISTORY_KIND": "binary", "DOMAIN": "tab5_lvgl",
            "dt_util": types.SimpleNamespace(utcnow=lambda: NOW), "get_instance": lambda hass: Recorder(),
            "mqtt": types.SimpleNamespace(async_publish=publish), "er": types.SimpleNamespace(async_get=lambda hass: registry),
            "fetch_numeric_history_values": fetch, "state_changes_during_period": object(), "get_last_state_changes": None,
            "statistics_during_period": None, "get_statistics_metadata": None, "get_statistics_display_unit": None,
            "TemperatureConverter": Converter, "entry_device_id": lambda entry: entry.data["device_id"],
            **{name: getattr(local_io, name) for name in (
                "entry_local_io", "local_io_announced_entity_id", "local_io_unique_id",
                "LOCAL_IO_TEMPERATURE", "LOCAL_IO_HUMIDITY")},
        })

    def panel(self, device_id, entity_ids, served=()):
        """A panel with a DHT whose two sensors Home Assistant knows as entity_ids."""
        for descriptor, entity_id in zip((TEMPERATURE, HUMIDITY), entity_ids):
            self.registry[("sensor", "tab5_lvgl", f"{device_id}_local_io_{descriptor['type']}_{descriptor['id']}")] = entity_id
        bridge = self.Bridge()
        bridge.entry = types.SimpleNamespace(entry_id=device_id, options={}, data={
            "device_id": device_id, "local_io": [TEMPERATURE], "local_devices": [HUMIDITY]})
        bridge.hass = types.SimpleNamespace(states=types.SimpleNamespace(get=self.states.get))
        bridge.history_response_topic = "hometiles/history/response"
        bridge.sensors = [*entity_ids, *served]
        bridge.binary_sensors = []
        return bridge

    def sensor(self, entity_id, unit, values, current=None):
        self.recorded[entity_id] = values
        self.states[entity_id] = types.SimpleNamespace(
            state=str(values[-1]) if current is None else current, name=entity_id, attributes={"unit_of_measurement": unit})

    async def ask(self, bridge, entity_id):
        self.published.clear()
        await bridge._async_handle_history_request(types.SimpleNamespace(retain=False, payload=json.dumps(
            {"entity_id": entity_id, "hours": 24, "period_minutes": 5, "points": 288, "stat": "mean"})))
        return self.published[0] if self.published else None

    async def test_both_values_of_a_dht(self):
        bridge = self.panel("mac1", (TEMPERATURE["entity_id"], HUMIDITY["entity_id"]))
        self.sensor(TEMPERATURE["entity_id"], "°C", [20.5, None, 21.5])
        self.sensor(HUMIDITY["entity_id"], "%", [44, 45.2])
        reply = await self.ask(bridge, TEMPERATURE["entity_id"])
        self.assertEqual((reply["entity_id"], reply["values"], reply["unit"], reply["current"]),
                         (TEMPERATURE["entity_id"], [20.5, None, 21.5], "°C", "21.5"))
        reply = await self.ask(bridge, HUMIDITY["entity_id"])
        self.assertEqual((reply["entity_id"], reply["values"], reply["unit"], reply["current"]),
                         (HUMIDITY["entity_id"], [44, 45.2], "%", "45.2"))

    async def test_a_sensor_renamed_in_home_assistant(self):
        bridge = self.panel("mac1", ("sensor.bathroom", HUMIDITY["entity_id"]))
        # The lists still have the old ID until the panel connects again.
        bridge.sensors = [TEMPERATURE["entity_id"], HUMIDITY["entity_id"]]
        self.sensor("sensor.bathroom", "°C", [20.5, 21.5])
        for asked in (TEMPERATURE["entity_id"], "sensor.tab5_bath"):
            reply = await self.ask(bridge, asked)
            self.assertEqual((reply["entity_id"], reply["values"]), (asked, [20.5, 21.5]),
                             "the panel gets its graph under the ID it asked for")

    async def test_the_second_panel_of_a_model_gets_its_own_sensor(self):
        first = (TEMPERATURE["entity_id"], HUMIDITY["entity_id"])
        self.panel("mac1", first)
        # The first panel's sensors are released for the second one, too.
        second = self.panel("mac2", tuple(f"{entity_id}_2" for entity_id in first), served=first)
        self.sensor(first[0], "°C", [1, 2])
        self.sensor(f"{first[0]}_2", "°C", [20.5, 21.5])
        reply = await self.ask(second, first[0])
        self.assertEqual((reply["entity_id"], reply["values"]), (first[0], [20.5, 21.5]))

    async def test_home_assistant_in_fahrenheit(self):
        bridge = self.panel("mac1", (TEMPERATURE["entity_id"], HUMIDITY["entity_id"]), served=["sensor.outside"])
        self.sensor(TEMPERATURE["entity_id"], "°F", [68, None, 70.7])
        reply = await self.ask(bridge, TEMPERATURE["entity_id"])
        self.assertEqual((reply["values"], reply["unit"], reply["current"]), ([20, None, 21.5], "°C", "21.5"),
                         "the panel shows its sensor in Celsius")
        self.sensor(TEMPERATURE["entity_id"], "°F", [68, None], current="unavailable")
        reply = await self.ask(bridge, TEMPERATURE["entity_id"])
        self.assertEqual((reply["values"], reply["current"]), ([20, None], "unavailable"))
        self.sensor("sensor.outside", "°F", [68, 70.7])
        reply = await self.ask(bridge, "sensor.outside")
        self.assertEqual((reply["values"], reply["unit"], reply["current"]), ([68, 70.7], "°F", "70.7"),
                         "any other sensor stays as Home Assistant shows it")

    async def test_nothing_without_an_entity(self):
        # Not created yet, or disabled: it is not among the panel's sensors.
        bridge = self.panel("mac1", ())
        self.sensor(TEMPERATURE["entity_id"], "°C", [1, 2])
        bridge.sensors = [TEMPERATURE["entity_id"]]
        self.assertIsNone(await self.ask(bridge, TEMPERATURE["entity_id"]), "another panel's sensor")
        self.assertIsNone(await self.ask(bridge, "sensor.other"))


if __name__ == "__main__":
    unittest.main()
