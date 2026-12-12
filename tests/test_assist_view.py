"""The panel's Assist card and the music around it (user 2026-12-12).

The Bridge tells the panel the chosen assistant's name, what was heard, the
answer's text and the end of the run (assist_view.py); while Assist listens
and answers, the Audio page's speakers that play music go to their "duck"
percent and back to the exact volume afterwards (sound_targets.py).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest

from test_view_navigation import ROOT


def load_module(name):
    spec = importlib.util.spec_from_file_location(f"hometiles_view_test_{name}", ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


VIEW = load_module("assist_view")
TARGETS = load_module("sound_targets")


class AssistViewTest(unittest.TestCase):
    def test_commands(self):
        self.assertEqual(json.loads(VIEW.build_view_command("run", pipeline="Home Assistant")),
                         {"v": 1, "op": "view", "state": "run", "pipeline": "Home Assistant"})
        self.assertEqual(json.loads(VIEW.build_view_command("run")), {"v": 1, "op": "view", "state": "run"})
        self.assertEqual(json.loads(VIEW.build_view_command("heard", "Stell einen Timer")),
                         {"v": 1, "op": "view", "state": "heard", "text": "Stell einen Timer"})
        self.assertEqual(json.loads(VIEW.build_view_command("end")), {"v": 1, "op": "view", "state": "end"})
        # Umlauts stay readable for the panel's scanner.
        self.assertIn("Küche", VIEW.build_view_command("answer", "Licht in der Küche an"))
        with self.assertRaises(ValueError):
            VIEW.build_view_command("open")

    def test_texts_from_the_pipeline(self):
        self.assertEqual(VIEW.heard_text({"stt_output": {"text": "  turn  on\nthe light "}}), "turn on the light")
        self.assertEqual(VIEW.heard_text(None), "")
        self.assertEqual(VIEW.answer_text({"intent_output": {"response": {"speech": {
            "plain": {"speech": "Timer set for 5 minutes."}}}}}), "Timer set for 5 minutes.")
        self.assertEqual(VIEW.answer_text({"intent_output": {}}), "")
        long = "word " * 100
        clipped = VIEW.clip(long, VIEW.MAX_TEXT_CHARS)
        self.assertLessEqual(len(clipped), VIEW.MAX_TEXT_CHARS)
        self.assertTrue(clipped.endswith("…"))
        self.assertFalse(clipped[:-1].endswith(" "))


class MusicDuckTest(unittest.TestCase):
    def test_the_list_carries_the_duck_level(self):
        targets = TARGETS.parse_request('{"v":1,"op":"speakers","panel":true,"duck":30,"speakers":[]}')["targets"]
        self.assertEqual(targets.duck, 30)
        old = TARGETS.parse_request('{"v":1,"op":"speakers","panel":true,"speakers":[]}')["targets"]
        self.assertEqual(old.duck, 100, "firmware without it: the music stays")
        self.assertIsNone(TARGETS.parse_request('{"v":1,"op":"speakers","panel":true,"duck":101,"speakers":[]}'))

    def test_only_playing_music_is_lowered(self):
        self.assertEqual(TARGETS.duck_volume("playing", 0.4, 30), (0.4, 0.12))
        self.assertIsNone(TARGETS.duck_volume("paused", 0.4, 30))
        self.assertIsNone(TARGETS.duck_volume("playing", None, 30))
        self.assertIsNone(TARGETS.duck_volume("playing", 0.4, 100))
        self.assertIsNone(TARGETS.duck_volume("playing", 0.0, 30))
        self.assertIsNone(TARGETS.duck_volume("playing", True, 30))

    def test_the_restore_respects_a_changed_volume(self):
        self.assertTrue(TARGETS.restore_due(0.12, 0.12))
        self.assertTrue(TARGETS.restore_due(0.13, 0.12), "the player's own rounding")
        self.assertFalse(TARGETS.restore_due(0.3, 0.12), "somebody turned it up meanwhile")
        self.assertFalse(TARGETS.restore_due(None, 0.12))


class WiringTest(unittest.TestCase):
    def read(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_the_satellite_shows_and_ends_the_run(self):
        source = self.read("assist_satellite.py")
        events = source[source.index("def on_pipeline_event"):source.index("def _send_view")]
        self.assertIn("self._async_view_start(event.data)", events)
        self.assertIn('self._send_view("heard", heard_text(event.data))', events)
        self.assertIn('self._send_view("answer", text)', events)
        self.assertIn("self._end_view()", events)
        start = source[source.index("async def _async_view_start"):source.index("def _end_view")]
        self.assertIn("async_get_pipeline(self.hass", start)
        self.assertIn('build_view_command("run", pipeline=name)', start)
        self.assertIn("async_duck_speakers", start)
        end = source[source.index("def _end_view"):source.index("def _play_answer")]
        self.assertIn('self._send_view("end")', end)
        self.assertIn("async_restore_speakers", end)
        finish = source[source.index("def _finish_tts"):]
        self.assertIn("self.tts_response_finished()\n            self._end_view()", finish)

    def test_the_bridge_puts_the_music_back_exactly(self):
        source = self.read("__init__.py")
        duck = source[source.index("async def async_duck_speakers"):source.index("async def _async_duck_timeout")]
        self.assertIn("duck_volume(state.state if state else None", duck)
        self.assertIn("async_call_later(self.hass, DUCK_MAX_S, self._async_duck_timeout)", duck)
        restore = source[source.index("async def async_restore_speakers"):source.index("async def _async_volume_set")]
        self.assertIn("restore_due(state.attributes.get(\"volume_level\"), lowered)", restore)
        self.assertIn("await self._async_volume_set(entity_id, saved)", restore)
        # Everything lowered (a sound, Assist) goes back before the entry goes.
        self.assertIn("await self._async_restore_all_speakers()", source[source.index("async def async_unload"):])


if __name__ == "__main__":
    unittest.main()
