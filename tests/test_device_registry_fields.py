"""A panel's device registry entry is built from plain values.

Home Assistant 2026.12 made DeviceInfo a class: reading it like a dict logs a
deprecation warning for every panel at every start, and 2027.12 stops
supporting it. The entry setup read the identifiers, name, manufacturer and
model back out of a DeviceInfo that way.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "custom_components/tab5_lvgl"
DOMAIN = "tab5_lvgl"


class StrictDeviceInfo:
  """DeviceInfo as Home Assistant 2027.12 has it: attributes, no dict access."""

  def __init__(self, **fields):
    self.__dict__.update(fields)

  def _no_dict(self, *args, **kwargs):
    raise TypeError("DeviceInfo is not a dict")

  __getitem__ = __contains__ = __iter__ = get = keys = items = _no_dict


class Reached(Exception):
  """Ends the entry setup once the device is registered and the title is set."""


def load_device_helpers():
  package_name = "_hometiles_device_fields_testpkg"
  package = types.ModuleType(package_name)
  package.__path__ = [str(ROOT)]
  device_registry = types.ModuleType("homeassistant.helpers.device_registry")
  device_registry.DeviceInfo = StrictDeviceInfo
  config_entries = types.ModuleType("homeassistant.config_entries")
  config_entries.ConfigEntry = object
  stubs = {
    package_name: package,
    "homeassistant": types.ModuleType("homeassistant"),
    "homeassistant.config_entries": config_entries,
    "homeassistant.helpers": types.ModuleType("homeassistant.helpers"),
    "homeassistant.helpers.device_registry": device_registry,
  }
  with mock.patch.dict(sys.modules, stubs):
    return importlib.import_module(f"{package_name}.device_helpers")


def entry_setup(helpers, registry):
  """The integration's own async_setup_entry, run up to the device and title."""
  tree = ast.parse((ROOT / "__init__.py").read_text(encoding="utf-8"))
  setup = next(node for node in tree.body
               if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_setup_entry")
  module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
                            setup], type_ignores=[])

  def reached(*args):
    raise Reached

  scope = {
    "is_bridge_entry": lambda entry: False,
    # A panel on the direct link does not wait for MQTT (test_mqtt_start.py).
    "entry_transport": lambda entry: "link",
    "TRANSPORT_LINK": "link",
    "dr": SimpleNamespace(async_get=lambda hass: registry),
    "entry_device_info": helpers.entry_device_info,
    "entry_device_fields": getattr(helpers, "entry_device_fields", None),
    "panel_entries": lambda hass: [],
    "_remove_stale_local_io_entities": reached,
  }
  exec(compile(ast.fix_missing_locations(module), "__init__.py", "exec"), scope)
  return scope["async_setup_entry"]


class DeviceRegistryFieldsTests(unittest.TestCase):
  def setUp(self):
    self.helpers = load_device_helpers()
    self.created = []
    self.titles = []
    registry = SimpleNamespace(async_get_or_create=lambda **fields: self.created.append(fields))
    self.setup = entry_setup(self.helpers, registry)
    self.hass = SimpleNamespace(config_entries=SimpleNamespace(
      async_update_entry=lambda entry, title: self.titles.append(title)))

  def run_setup(self, entry):
    with self.assertRaises(Reached):
      asyncio.run(self.setup(self.hass, entry))
    self.assertEqual(len(self.created), 1)
    return self.created[0]

  def test_the_registry_gets_what_the_panel_told(self):
    entry = SimpleNamespace(entry_id="entry-1", title="Kitchen", options={},
                            data={"device_id": "aabbccddeeff", "device_name": "Kitchen",
                                  "manufacturer": "Guition", "model": "JC8012P4A1 V2"})
    self.assertEqual(self.run_setup(entry), {
      "config_entry_id": "entry-1",
      "identifiers": {(DOMAIN, "aabbccddeeff")},
      "name": "Kitchen",
      "manufacturer": "Guition",
      "model": "JC8012P4A1 V2",
    })
    self.assertEqual(self.titles, [], "the title already matches the device name")

  def test_a_panel_that_told_no_model_leaves_the_registry_values_alone(self):
    entry = SimpleNamespace(entry_id="entry-2", title="Old title", options={},
                            data={"device_id": "aabbccdd1234"})
    self.assertEqual(self.run_setup(entry), {
      "config_entry_id": "entry-2",
      "identifiers": {(DOMAIN, "aabbccdd1234")},
      "name": "Panel 1234",
    })
    self.assertEqual(self.titles, ["Panel 1234"], "the entry title follows the device name")

  def test_entities_get_the_same_device(self):
    entry = SimpleNamespace(entry_id="entry-3", title="", data={"device_id": "aabbccdd1234"},
                            options={"device_name": "Hall", "model": "Tab5"})
    info = self.helpers.entry_device_info(entry)
    self.assertEqual(info.identifiers, {(DOMAIN, "aabbccdd1234")})
    self.assertEqual(info.name, "Hall")
    self.assertEqual(info.model, "Tab5")
    self.assertIsNone(info.manufacturer)

  def test_no_module_unpacks_or_reads_a_device_info_like_a_dict(self):
    # The timers of a panel without a microphone still did (issue #29).
    def is_info(node):
      return (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "entry_device_info")

    found = []
    for path in sorted(ROOT.glob("*.py")):
      tree = ast.parse(path.read_text(encoding="utf-8"))
      named = {target.id for node in ast.walk(tree) if isinstance(node, ast.Assign) and is_info(node.value)
               for target in node.targets if isinstance(target, ast.Name)}

      def read(node):
        return is_info(node) or (isinstance(node, ast.Name) and node.id in named)

      for node in ast.walk(tree):
        if (isinstance(node, ast.keyword) and node.arg is None and read(node.value)
            or isinstance(node, ast.Dict) and any(key is None and read(value) for key, value in zip(node.keys, node.values))
            or isinstance(node, ast.Subscript) and read(node.value)
            or isinstance(node, ast.Attribute) and node.attr in ("get", "keys", "items", "values") and read(node.value)):
          found.append(f"{path.name}:{getattr(node, 'lineno', getattr(node, 'value', node).lineno)}")
    self.assertEqual(found, [])


if __name__ == "__main__":
  unittest.main()
