"""Fixed TCP ports of the link and the stream listener (listen_ports.py)."""

from __future__ import annotations

import ast
import asyncio
import json
import types
import unittest

from test_view_navigation import ROOT, load_module

PORTS = load_module("listen_ports")
SOURCE = (ROOT / "config_flow.py").read_text(encoding="utf-8")


def network_step():
  """async_step_network on a small options flow, without Home Assistant."""
  tree = ast.parse(SOURCE)
  handler = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == "Tab5OptionsFlowHandler")
  step = next(node for node in handler.body if getattr(node, "name", None) == "async_step_network")
  module = ast.Module(body=[ast.ClassDef(name="Flow", bases=[ast.Name("FlowBase", ast.Load())], keywords=[],
                                         body=[step], decorator_list=[], type_params=[])], type_ignores=[])

  class FlowBase:
    def __init__(self, options=None):
      self.config_entry = types.SimpleNamespace(options=options)

    def async_show_form(self, **kwargs):
      return ("form", kwargs)

    def async_create_entry(self, **kwargs):
      return ("entry", kwargs)

  scope = {"FlowBase": FlowBase, "Any": object, "Dict": dict,
           "vol": types.SimpleNamespace(Schema=lambda schema: schema,
                                        Optional=lambda key, description=None: (key, description["suggested_value"])),
           "CONF_LINK_PORT": PORTS.CONF_LINK_PORT, "CONF_STREAM_PORT": PORTS.CONF_STREAM_PORT,
           "PORT_MIN": PORTS.PORT_MIN, "PORT_MAX": PORTS.PORT_MAX,
           "fixed_port": PORTS.fixed_port, "port_input": PORTS.port_input}
  exec(compile(ast.fix_missing_locations(module), "config_flow.py", "exec"), scope)
  return scope["Flow"]


class ListenPortsTest(unittest.TestCase):
  def test_a_typed_port_is_a_port_or_empty(self):
    self.assertEqual(PORTS.port_input(""), 0)
    self.assertEqual(PORTS.port_input(None), 0)
    self.assertEqual(PORTS.port_input(" 8140 "), 8140)
    self.assertEqual(PORTS.port_input(8124), 8124)
    self.assertEqual(PORTS.port_input("65535"), 65535)
    for refused in ("0", "80", "1023", "65536", "123456", "81.40", "-8140", "port", "8140-8147", "٨١٤٠"):
      self.assertIsNone(PORTS.port_input(refused), refused)

  def test_a_stored_port_that_is_none_counts_as_unset(self):
    self.assertEqual(PORTS.fixed_port(None, PORTS.CONF_LINK_PORT), 0)
    self.assertEqual(PORTS.fixed_port({}, PORTS.CONF_LINK_PORT), 0)
    self.assertEqual(PORTS.fixed_port({"link_port": 8140}, PORTS.CONF_LINK_PORT), 8140)
    self.assertEqual(PORTS.fixed_port({"link_port": "junk"}, PORTS.CONF_LINK_PORT), 0)
    self.assertEqual(PORTS.fixed_port({"link_port": 8140}, PORTS.CONF_STREAM_PORT), 0)

  def test_a_fixed_port_is_the_only_one_tried(self):
    self.assertEqual(list(PORTS.ports_to_try(0, 8140, 8147)), list(range(8140, 8148)))
    self.assertEqual(list(PORTS.ports_to_try(9000, 8140, 8147)), [9000])

  def test_both_listeners_start_with_the_stored_port(self):
    bridge = (ROOT / "__init__.py").read_text(encoding="utf-8")
    self.assertIn("await runtime.async_start(fixed_port(_bridge_entry_options(hass), CONF_LINK_PORT))", bridge)
    self.assertIn("fixed_port(_bridge_entry_options(hass), CONF_STREAM_PORT))", bridge)
    runtime = (ROOT / "link_runtime.py").read_text(encoding="utf-8")
    self.assertIn("ports=ports_to_try(fixed_port, LINK_TCP_PORT_FIRST, LINK_TCP_PORT_LAST)", runtime)
    stream = (ROOT / "camera_stream.py").read_text(encoding="utf-8")
    self.assertIn("in ports_to_try(fixed_port, CAMERA_STREAM_TCP_PORT_FIRST, CAMERA_STREAM_TCP_PORT_LAST):", stream)

  def test_the_bridge_entry_opens_the_ports_form(self):
    tree = ast.parse(SOURCE)
    init = next(node for node in ast.walk(tree)
                if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_step_init")
    text = ast.get_source_segment(SOURCE, init)
    self.assertIn("if is_bridge_entry(self.config_entry):\n      return await self.async_step_network()", text)


class NetworkStepTest(unittest.TestCase):
  def setUp(self):
    self.Flow = network_step()

  def run_step(self, flow, user_input=None):
    return asyncio.run(flow.async_step_network(user_input))

  def test_form_shows_the_stored_ports(self):
    kind, form = self.run_step(self.Flow())
    self.assertEqual((kind, form["step_id"], form["errors"]), ("form", "network", {}))
    self.assertEqual(form["data_schema"], {("link_port", ""): str, ("stream_port", ""): str})
    self.assertEqual(form["description_placeholders"], {"port_min": "1024", "port_max": "65535"})
    kind, form = self.run_step(self.Flow({"link_port": 9000}))
    self.assertEqual(form["data_schema"], {("link_port", "9000"): str, ("stream_port", ""): str})

  def test_ports_are_stored_and_cleared(self):
    kind, entry = self.run_step(self.Flow({"other": 1}), {"link_port": " 8140 ", "stream_port": "8124"})
    self.assertEqual((kind, entry["data"]), ("entry", {"other": 1, "link_port": 8140, "stream_port": 8124}))
    kind, entry = self.run_step(self.Flow({"link_port": 8140, "stream_port": 8124}), {"stream_port": "8124"})
    self.assertEqual(entry["data"], {"stream_port": 8124})  # an emptied field removes its port
    kind, entry = self.run_step(self.Flow({"link_port": 8140}), {})
    self.assertEqual(entry["data"], {})

  def test_wrong_ports_are_refused(self):
    kind, form = self.run_step(self.Flow(), {"link_port": "80", "stream_port": "x"})
    self.assertEqual(form["errors"], {"link_port": "invalid_listen_port", "stream_port": "invalid_listen_port"})
    self.assertEqual(form["data_schema"], {("link_port", "80"): str, ("stream_port", "x"): str})  # typed text stays
    kind, form = self.run_step(self.Flow(), {"link_port": "8140", "stream_port": "8140"})
    self.assertEqual(form["errors"], {"stream_port": "listen_ports_equal"})


class ListenPortTextsTest(unittest.TestCase):
  def test_every_language_has_the_form_and_its_errors(self):
    for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
      options = json.loads(path.read_text(encoding="utf-8"))["options"]
      step = options["step"]["network"]
      self.assertTrue(step["title"].strip(), path.name)
      self.assertIn("{port_min}", step["description"], path.name)
      self.assertIn("{port_max}", step["description"], path.name)
      self.assertEqual(set(step["data"]), {"link_port", "stream_port"}, path.name)
      for error in ("invalid_listen_port", "listen_ports_equal"):
        self.assertTrue(options["error"][error].strip(), (path.name, error))


if __name__ == "__main__":
  unittest.main()
