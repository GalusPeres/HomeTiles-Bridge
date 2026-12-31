"""Weather icons when the integration reports its own icon code (HomeTiles #216).

QWeather's weather entities carry `icon: "102"` beside a normal condition. The
panel has no such icon and drew its placeholder; the condition gives the icon."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "custom_components/tab5_lvgl/__init__.py"


def load():
    names = {"_weather_icon_from_state", "_weather_icon_name", "_apply_forecast_icons", "_extract_mdi_icon",
             "_normalize_mdi_icon_value", "_fallback_icon_from_state"}
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    nodes = [n for n in tree.body
             if (isinstance(n, ast.FunctionDef) and n.name in names)
             or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_WEATHER_ICON_MAP" for t in n.targets))]
    entries = {}
    scope = {"entity_icons": SimpleNamespace(cached_entity_icon=lambda *args: None, cached_component_icon=lambda *args: None),
             "cover_component_icon": lambda *args: None,
             "er": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=entries.get))}
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *nodes],
                        type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SOURCE), "exec"), scope)
    return scope, entries


def weather(condition, **attributes):
    return SimpleNamespace(entity_id="weather.home", state=condition, attributes=attributes)


class WeatherIconTests(unittest.TestCase):
    def setUp(self):
        self.scope, self.entries = load()
        self.current = lambda state: self.scope["_weather_icon_from_state"](state, object())

    def test_an_integrations_own_code_gives_way_to_the_condition(self):
        for code in ("102", "partly-cloudy-day", "04d", "qi:102", "https://example.org/102.png", " "):
            self.assertEqual(self.current(weather("partlycloudy", icon=code)), "mdi:weather-partly-cloudy", code)
        self.assertIsNone(self.current(weather("unavailable", icon="102")), "No icon rather than a wrong one")

    def test_real_icons_stay_as_they_are(self):
        self.assertEqual(self.current(weather("rainy")), "mdi:weather-rainy")
        self.assertEqual(self.current(weather("rainy", icon="mdi:weather-pouring")), "mdi:weather-pouring")
        self.assertEqual(self.current(weather("rainy", icon="mdi-weather-pouring")), "mdi:weather-pouring")
        self.assertEqual(self.current(weather("rainy", icon="weather-pouring")), "weather-pouring")
        self.entries["weather.home"] = SimpleNamespace(icon="mdi:umbrella")
        self.assertEqual(self.current(weather("rainy", icon="102")), "mdi:umbrella", "The user's icon in Home Assistant wins")

    def test_forecast_entries(self):
        forecast = [{"condition": "sunny", "icon": "100"}, {"condition": "rainy"},
                    {"condition": "rainy", "icon": "mdi:weather-pouring"}, {"condition": "unheard-of", "icon": "999"}]
        self.scope["_apply_forecast_icons"](forecast)
        self.assertEqual([entry.get("icon") for entry in forecast],
                         ["mdi:weather-sunny", "mdi:weather-rainy", "mdi:weather-pouring", None])


if __name__ == "__main__":
    unittest.main()
