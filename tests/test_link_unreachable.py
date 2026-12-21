"""A panel that took the Bridge's address and never connected: the dialog names what it was sent."""

from __future__ import annotations

import ast
import asyncio
import json
import types
import unittest

from test_view_navigation import ROOT

SOURCE = (ROOT / "config_flow.py").read_text(encoding="utf-8")


def wait_flow():
  """async_step_link_wait and its two endings on a small flow, without Home Assistant."""
  tree = ast.parse(SOURCE)
  flow = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Tab5ConfigFlow")
  names = {"async_step_link_wait", "async_step_link_failed", "async_step_link_unreachable"}
  steps = [node for node in flow.body if getattr(node, "name", None) in names]
  module = ast.Module(body=[ast.ClassDef(name="Flow", bases=[ast.Name("FlowBase", ast.Load())], keywords=[],
                                         body=steps, decorator_list=[], type_params=[])], type_ignores=[])

  class FlowBase:
    _discovered_host = "192.168.1.50"
    _discovered_device_id = "A1B2C3D4E5F6"
    _discovered_name = "Kitchen"

    def __init__(self, pending, sent):
      self._link_pending = pending
      self._link_sent = sent
      self._link_task = types.SimpleNamespace(done=lambda: True)  # the wait is over
      self.closed = 0
      self.warnings = []

    def async_show_progress_done(self, next_step_id):
      return ("next", next_step_id)

    def async_abort(self, **kwargs):
      return ("abort", kwargs)

    def _close_link(self):
      self.closed += 1

  warnings = []
  scope = {"FlowBase": FlowBase, "Any": object, "Dict": dict, "LINK_PROMPT_TIMEOUT_S": 90.0,
           "_LOGGER": types.SimpleNamespace(warning=lambda text, *args: warnings.append(text % args))}
  exec(compile(ast.fix_missing_locations(module), "config_flow.py", "exec"), scope)
  return scope["Flow"], warnings


def pending(number=None, failure=None, reached=False):
  return types.SimpleNamespace(number=number, failure=failure, reached=reached)


class LinkUnreachableTest(unittest.TestCase):
  def setUp(self):
    self.Flow, self.warnings = wait_flow()

  def wait(self, flow):
    return asyncio.run(flow.async_step_link_wait())

  def test_no_pairing_start_after_the_address_was_sent(self):
    flow = self.Flow(pending(), ("172.20.0.3", 8140))
    self.assertEqual(self.wait(flow), ("next", "link_unreachable"))
    kind, abort = asyncio.run(flow.async_step_link_unreachable())
    self.assertEqual((kind, abort), ("abort", {"reason": "link_unreachable",
                                               "description_placeholders": {"host": "172.20.0.3", "port": "8140"}}))
    self.assertEqual(flow.closed, 1)
    self.assertEqual(self.warnings,
                     ["HomeTiles Bridge: A1B2C3D4E5F6 (192.168.1.50) did not connect to 172.20.0.3:8140 within 90 s"])

  def test_a_panel_that_connected_without_pairing_is_no_network_problem(self):
    self.assertEqual(self.wait(self.Flow(pending(reached=True), ("172.20.0.3", 8140))), ("next", "link_failed"))

  def test_a_cancelled_pairing_keeps_its_own_text(self):
    self.assertEqual(self.wait(self.Flow(pending(failure="cancelled"), ("172.20.0.3", 8140))), ("next", "link_failed"))
    self.assertEqual(self.wait(self.Flow(pending(number="123456", failure="expired"), ("172.20.0.3", 8140))),
                     ("next", "link_failed"))

  def test_a_started_pairing_shows_the_number(self):
    self.assertEqual(self.wait(self.Flow(pending(number="123456"), ("172.20.0.3", 8140))), ("next", "link_number"))

  def test_the_sent_address_is_the_one_pushed(self):
    start = SOURCE.index("async def _async_link_start(")
    self.assertIn("self._link_sent = (_link_host_for_panel(self.hass, self._discovered_host, advertise), runtime.port)",
                  SOURCE[start:SOURCE.index("async def async_step_link_wait(")])

  def test_every_language_names_address_and_port(self):
    for path in [ROOT / "strings.json", *sorted((ROOT / "translations").glob("*.json"))]:
      text = json.loads(path.read_text(encoding="utf-8"))["config"]["abort"]["link_unreachable"]
      self.assertIn("{host}:{port}", text, path.name)


if __name__ == "__main__":
  unittest.main()
