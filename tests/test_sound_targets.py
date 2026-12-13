"""The speakers a panel's sounds play on (the panel's Web Admin page "Audio",
user 2026-12-12): its own speaker and Home Assistant media players. The
panel sends its list and asks for chimes on {base}/stat/sound; Assist's
answers, the timer alarm and the message sound then play on the media
players too, as announcements at each speaker's volume.
"""

from __future__ import annotations

import importlib.util
import io
import re
import sys
import unittest
import wave

from test_view_navigation import ROOT


def load_module(name):
    # Registered first: the dataclasses look their module up.
    spec = importlib.util.spec_from_file_location(f"hometiles_test_{name}", ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


TARGETS = load_module("sound_targets")
CHIMES = load_module("chime_audio")
FIRMWARE = ROOT.parents[2] / "HomeTiles"


class SoundRequestTest(unittest.TestCase):
    def test_a_timer_chime_carries_its_boost(self):
        # The exact request of the firmware's audio_out contract test.
        self.assertEqual(
            TARGETS.parse_request('{"v":1,"op":"chime","chime":1,"repeats":2,"volume":100,"role":"notify","boost":150}'),
            {"op": "chime", "chime": 1, "repeats": 2, "volume": 100, "role": "notify", "boost": 150})
        for boost in ("99", "201", "1.5", '"150"', "true"):
            self.assertIsNone(TARGETS.parse_request(
                '{"v":1,"op":"chime","chime":1,"repeats":2,"volume":100,"role":"notify","boost":%s}' % boost), boost)

    def test_the_firmware_requests_parse(self):
        # The exact requests of the firmware's audio_out contract test.
        speakers = TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"media_player.living_room","volume":40},'
            '{"entity":"media_player.kitchen","volume":100}]}')
        self.assertEqual(speakers["op"], "speakers")
        targets = speakers["targets"]
        self.assertTrue(targets.panel and targets.announced)
        self.assertEqual([(s.entity, s.volume) for s in targets.speakers],
                         [("media_player.living_room", 40), ("media_player.kitchen", 100)])
        self.assertEqual(targets.volume_of("media_player.kitchen"), 100)
        self.assertIsNone(targets.volume_of("media_player.bath"))
        silent = TARGETS.parse_request(b'{"v":1,"op":"speakers","panel":false,"speakers":[]}')
        self.assertFalse(silent["targets"].panel)
        # A panel without the switches: a chime for the message speakers.
        self.assertEqual(TARGETS.parse_request('{"v":1,"op":"chime","chime":3,"repeats":2,"volume":75}'),
                         {"op": "chime", "chime": 3, "repeats": 2, "volume": 75, "role": "notify", "boost": 100})
        self.assertEqual(TARGETS.parse_request(
            '{"v":1,"op":"test","entity":"media_player.living_room","volume":40}'),
            {"op": "test", "entity": "media_player.living_room", "volume": 40})

    def test_the_switches_of_the_one_list(self):
        # The firmware's audio_out contract test, word for word (user
        # 2026-12-12: one list, three switches per speaker).
        request = TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":true,"panel_notify":true,"panel_assist":false,"panel_lower":true,'
            '"duck":30,"speakers":[{"entity":"media_player.living_room","volume":40,"notify":true,"assist":true,'
            '"lower":true},{"entity":"media_player.kitchen","volume":100,"notify":false,"assist":true,'
            '"lower":false}]}')
        targets = request["targets"]
        self.assertEqual((targets.panel, targets.panel_assist, targets.panel_lower, targets.duck),
                         (True, False, True, 30))
        self.assertEqual([s.entity for s in targets.with_role("notify")], ["media_player.living_room"])
        self.assertEqual([s.entity for s in targets.with_role("assist")],
                         ["media_player.living_room", "media_player.kitchen"])
        self.assertEqual([s.entity for s in targets.with_role("lower")], ["media_player.living_room"])
        # Firmware before the switches: everything everywhere, the panel
        # answers too, its own music is not lowered.
        old = TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":true,"duck":30,"speakers":[{"entity":"media_player.a","volume":4}]}')
        self.assertEqual((old["targets"].panel, old["targets"].panel_assist, old["targets"].panel_lower),
                         (True, True, False))
        self.assertEqual(len(old["targets"].with_role("lower")), 1)
        self.assertEqual(TARGETS.parse_request(
            '{"v":1,"op":"chime","chime":0,"repeats":1,"volume":100,"role":"assist"}'),
            {"op": "chime", "chime": 0, "repeats": 1, "volume": 100, "role": "assist", "boost": 100})
        self.assertEqual(TARGETS.parse_request('{"v":1,"op":"duck_test"}'), {"op": "duck_test"})
        for payload in ('{"v":1,"op":"chime","chime":0,"repeats":1,"volume":100,"role":"lower"}',
                        '{"v":1,"op":"speakers","panel":true,"panel_notify":1,"speakers":[]}',
                        '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"media_player.a","volume":4,'
                        '"lower":"yes"}]}'):
            self.assertIsNone(TARGETS.parse_request(payload), payload)

    def test_the_wake_switch(self):
        # The firmware's audio_out contract test, word for word (user
        # 2026-12-13: four switches, the wake word's sound on its own).
        request = TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":true,"panel_notify":true,"panel_assist":false,"panel_lower":true,'
            '"panel_wake":false,"duck":30,"speakers":[{"entity":"media_player.living_room","volume":40,"notify":true,'
            '"assist":true,"lower":true,"wake":true},{"entity":"media_player.kitchen","volume":100,"notify":false,'
            '"assist":true,"lower":false,"wake":false}]}')
        targets = request["targets"]
        self.assertEqual((targets.panel_assist, targets.panel_wake), (False, False))
        self.assertEqual([s.entity for s in targets.with_role("wake")], ["media_player.living_room"])
        self.assertEqual([s.entity for s in targets.with_role("assist")],
                         ["media_player.living_room", "media_player.kitchen"])
        # The wake chime ("assist" on the wire) plays on the wake switch.
        self.assertEqual(TARGETS.CHIME_SWITCH, {"notify": "notify", "assist": "wake"})
        # Three switches (b821/b822): the wake sound follows Assist.
        three = TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":true,"panel_notify":true,"panel_assist":false,"panel_lower":false,'
            '"duck":30,"speakers":[{"entity":"media_player.tv","volume":25,"notify":false,"assist":false,'
            '"lower":true},{"entity":"media_player.k","volume":40,"notify":false,"assist":true,"lower":false}]}')
        self.assertEqual(three["targets"].panel_wake, False)
        self.assertEqual([s.entity for s in three["targets"].with_role("wake")], ["media_player.k"])
        self.assertIsNone(TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"media_player.a","volume":4,"wake":1}]}'))
        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        self.assertIn('self.sound_targets.with_role(CHIME_SWITCH[request["role"]])', source)

    def test_released_speakers_keep_the_rest_of_the_list(self):
        # v0.9.11b7 rebuilt the list from the released speakers alone: the
        # music's percent fell back to 100 and Assist never lowered it.
        request = TARGETS.parse_request(
            '{"v":1,"op":"speakers","panel":false,"duck":30,"speakers":['
            '{"entity":"media_player.wohnzimmer_tv","volume":10},{"entity":"media_player.bath","volume":50}]}')
        targets, refused = request["targets"].released(lambda entity: entity != "media_player.bath")
        self.assertEqual(refused, ["media_player.bath"])
        self.assertEqual([(s.entity, s.volume) for s in targets.speakers], [("media_player.wohnzimmer_tv", 10)])
        self.assertEqual((targets.panel, targets.announced, targets.duck), (False, True, 30))
        everything, none = request["targets"].released(lambda entity: True)
        self.assertEqual((len(everything.speakers), none, everything.duck), (2, [], 30))
        # The Bridge stores exactly that list.
        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("targets, refused = request.released(self.panel_may_play_on)", source)
        self.assertIn("self.sound_targets = targets\n", source.replace("\r\n", "\n"))
        self.assertNotIn("SoundTargets(targets.panel, allowed, True)", source)

    def test_invalid_requests_are_dropped(self):
        for payload in (
                "", "not json", "[]", '{"v":2,"op":"chime","chime":0,"repeats":1,"volume":5}',
                '{"v":1,"op":"speakers","panel":"yes","speakers":[]}',
                '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"light.kitchen","volume":4}]}',
                '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"media_player.a","volume":101}]}',
                '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"media_player.a","volume":true}]}',
                '{"v":1,"op":"speakers","panel":true,"speakers":[{"entity":"media_player.a","volume":4},'
                '{"entity":"media_player.a","volume":5}]}',
                '{"v":1,"op":"speakers","panel":true,"speakers":[' + ",".join(
                    f'{{"entity":"media_player.s{i}","volume":5}}' for i in range(5)) + "]}",
                '{"v":1,"op":"chime","chime":8,"repeats":1,"volume":5}',
                '{"v":1,"op":"chime","chime":1,"repeats":0,"volume":5}',
                '{"v":1,"op":"chime","chime":1,"repeats":5,"volume":5}',
                '{"v":1,"op":"test","entity":"media_player.Living","volume":5}',
                '{"v":1,"op":"test","entity":"media_player.x","volume":-1}',
                '{"v":1,"op":"play","url":"http://x"}',
                b"\xff\xfe",
                "{" + " " * 2000 + "}"):
            self.assertIsNone(TARGETS.parse_request(payload), payload[:60])

    def test_a_panel_without_a_list_keeps_its_own_speaker(self):
        targets = TARGETS.SoundTargets()
        self.assertTrue(targets.panel)
        self.assertEqual(targets.speakers, ())
        self.assertFalse(targets.announced)

    def test_levels_and_service_data(self):
        # Percent, like Sonos takes it (its docs: `extra: volume: 20`); 0.4
        # played at Sonos' own clip level in v0.9.11b1 (user 2026-12-12).
        self.assertEqual(TARGETS.chime_level(40, 75), 30)
        self.assertEqual(TARGETS.chime_level(150, 50), 50)
        # A timer's boost (user 2026-12-13): louder than the other sounds, at
        # most the speaker's full volume, never quieter.
        self.assertEqual(TARGETS.chime_level(25, 100, 150), 38)
        self.assertEqual(TARGETS.chime_level(40, 100, 200), 80)
        self.assertEqual(TARGETS.chime_level(75, 100, 150), 100)
        self.assertEqual(TARGETS.chime_level(40, 100, 50), 40)
        self.assertEqual(TARGETS.chime_level(40, 100, 300), 80)
        self.assertEqual(TARGETS.speaker_level(40), 40)
        self.assertEqual(TARGETS.play_media_data("media_player.x", "http://h/a.wav", 30, True), {
            "entity_id": "media_player.x", "media_content_id": "http://h/a.wav", "media_content_type": "music",
            "announce": True, "extra": {"volume": 30}})
        self.assertNotIn("announce", TARGETS.play_media_data("media_player.x", "http://h/a.wav", 30, False))

    def test_each_integration_gets_its_announcement_level(self):
        # Sonos: percent in extra.volume; Squeezebox: 0..1 in
        # extra.announce_volume; Music Assistant: its own announcement with
        # announce_volume in percent; others: their own volume, untouched.
        url = "http://h/a.wav"
        self.assertEqual(TARGETS.play_call("sonos", "media_player.x", url, 30, True)[2]["extra"], {"volume": 30})
        self.assertEqual(TARGETS.play_call("squeezebox", "media_player.x", url, 30, True)[2]["extra"],
                         {"announce_volume": 0.3})
        self.assertEqual(TARGETS.play_call("music_assistant", "media_player.x", url, 30, True),
                         ("music_assistant", "play_announcement",
                          {"entity_id": "media_player.x", "url": url, "announce_volume": 30}))
        esphome = TARGETS.play_call("esphome", "media_player.x", url, 30, True)
        self.assertEqual(esphome[:2], ("media_player", "play_media"))
        self.assertTrue(esphome[2]["announce"])
        self.assertNotIn("extra", esphome[2])
        cast = TARGETS.play_call("cast", "media_player.x", url, 30, False)[2]
        self.assertNotIn("announce", cast)
        self.assertNotIn("extra", cast)

    def test_the_limiter_drops_a_flood(self):
        limiter = TARGETS.RequestLimiter()
        allowed = [limiter.allow(100.0 + i * 0.1) for i in range(12)]
        self.assertEqual(allowed.count(True), TARGETS.LIMIT_COUNT)
        self.assertTrue(limiter.allow(100.0 + TARGETS.LIMIT_WINDOW_S + 1))

    def test_chime_file_names(self):
        self.assertEqual(TARGETS.chime_name(3, 2), "chime-3-2.wav")
        self.assertEqual(TARGETS.parse_chime_name("chime-3-2.wav"), (3, 2))
        self.assertEqual(TARGETS.parse_chime_name("chime-7-1.wav"), (7, 1))
        for name in ("chime-8-1.wav", "chime-1-0.wav", "chime-1-5.wav", "../chime-1-1.wav", "chime-1-1.mp3", ""):
            self.assertIsNone(TARGETS.parse_chime_name(name), name)

    def test_answer_length(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 16000 * 3)
        self.assertAlmostEqual(TARGETS.audio_seconds("wav", buffer.getvalue()), 3.0, places=2)
        # Unreadable: a guess from the size, within bounds.
        self.assertGreaterEqual(TARGETS.audio_seconds("mp3", b"\x00" * 10), 0.5)
        self.assertLessEqual(TARGETS.audio_seconds("mp3", b"\x00" * 10_000_000), TARGETS.MAX_ANSWER_SECONDS)


class ChimeAudioTest(unittest.TestCase):
    def test_tables_match_the_firmware(self):
        header = FIRMWARE / "src" / "audio" / "timer_chime.h"
        if not header.exists():
            self.skipTest("firmware repository not beside the Bridge")
        text = header.read_text(encoding="utf-8")
        ids = re.findall(r'\{"([a-z_]+)",\s*\n?\s*&k', text)
        self.assertEqual(ids, [chime[0] for chime in CHIMES.CHIMES])
        for name, constant in (("_PURE", "kPure"), ("_BEEP", "kBeep"), ("_SOFT_BELL", "kSoftBell"),
                               ("_MARIMBA", "kMarimba"), ("_BELL", "kBell"),
                               ("_WAKE_TWO", "kWakeTwo"), ("_WAKE_PING", "kWakePing"),
                               ("_WAKE_THREE", "kWakeThree")):
            line = re.search(rf"constexpr Tone {constant} = (.*);", text).group(1)
            numbers = [float(x) for x in re.findall(r"[0-9.]+", line)]
            partials, decay = getattr(CHIMES, name)
            expected = [v for partial in partials for v in partial]
            self.assertEqual(numbers[:len(expected)], expected, name)
            self.assertEqual(numbers[-1], decay, name)
        for (name, _, notes, level), spec in zip(CHIMES.CHIMES, re.findall(
                r'\{"[a-z_]+",\s*&k\w+,\s*(\{.*?\}),\s*(\d+),\s*([0-9.]+)f\}', text, re.S)):
            table = [tuple(float(x) for x in note) for note in re.findall(
                r"\{([0-9.]+)f, (\d+), (\d+), ([0-9.]+)f\}", spec[0])]
            self.assertEqual(table, [tuple(float(x) for x in note) for note in notes], name)
            self.assertEqual(int(spec[1]), len(notes), name)
            self.assertEqual(float(spec[2]), level, name)
        self.assertIn("kSampleRate = 22050", text)
        self.assertIn("kRepeatGapMs = 250", text)
        self.assertIn("kAttackMs = 6.0f", text)
        self.assertIn("kReleaseMs = 25.0f", text)

    def test_every_chime_renders_like_the_panel(self):
        for chime in range(CHIMES.CHIME_COUNT):
            samples = CHIMES.render(chime, 1)
            self.assertEqual(len(samples), CHIMES._frames(CHIMES.length_ms(chime), CHIMES.SAMPLE_RATE))
            peak = max(abs(s) for s in samples)
            # Every chime peaks near half of full scale (-6 dBFS), none clips.
            self.assertGreater(peak, 0.35 * 32767, chime)
            self.assertLess(peak, 0.65 * 32767, chime)
            twice = CHIMES.render(chime, 2)
            gap = CHIMES._frames(CHIMES.REPEAT_GAP_MS, CHIMES.SAMPLE_RATE)
            self.assertEqual(len(twice), 2 * len(samples) + gap)
            self.assertEqual(twice[:len(samples)], samples)
            self.assertEqual(twice[len(samples) + gap:], samples)

    def test_wav_files(self):
        data = CHIMES.chime_wav(3, 2)
        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 22050))
            self.assertAlmostEqual(wav.getnframes() / 22050, CHIMES.wav_seconds(3, 2), places=2)
            frames = wav.readframes(wav.getnframes())
        # Half a second of silence first: Sonos ramps to the announcement's level
        # in it, so the chime starts at its level (user 2026-12-12).
        lead = CHIMES._frames(CHIMES.LEAD_MS, CHIMES.SAMPLE_RATE)
        self.assertEqual(CHIMES.LEAD_MS, 500)
        self.assertEqual(frames[:lead * 2], b"\x00\x00" * lead)
        self.assertNotEqual(frames[lead * 2:lead * 2 + 2000], b"\x00" * 2000)
        with self.assertRaises(ValueError):
            CHIMES.render(8)
        # The sound requests take every chime, the wake word's too.
        self.assertEqual(TARGETS.CHIME_COUNT, CHIMES.CHIME_COUNT)


class SoundWiringTest(unittest.TestCase):
    def read(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_the_bridge_listens_and_checks_access(self):
        source = self.read("__init__.py")
        self.assertRegex(source, r"sound_status_topic\(self\.base_topic\),\n\s+self\._async_handle_sound_request,")
        self.assertIn("async_register_sound_views(self.hass)", source)
        self.assertIn("if self._unsub_sound:\n      self._unsub_sound()", source)
        handler = source[source.index("async def _async_handle_sound_request"):
                         source.index("async def async_play_on_speaker")]
        # Only media players the panel may use: with a password every one,
        # else the released ones; a refused one is named in a warning.
        self.assertIn('self._sound_request = request["targets"]', handler)
        self.assertIn("self._apply_sound_request(log=True)", handler)
        apply = source[source.index("def _apply_sound_request"):source.index("async def _async_load_sound_request")]
        self.assertIn("request.released(self.panel_may_play_on)", apply)
        self.assertIn("_LOGGER.warning(", apply)
        self.assertIn("self._sound_limiter.allow(monotonic())", handler)
        self.assertIn("chime_level(speaker.volume, request[\"volume\"], request[\"boost\"])", handler)
        self.assertIn("if self.sound_targets.volume_of(entity) is None and not self.panel_may_play_on(entity):",
                      handler)
        play = source[source.index("async def async_play_on_speaker"):source.index("async def async_duck_speakers")]
        # The player's own volume is never set: its music comes back at its level.
        self.assertNotIn("volume_set", play)
        self.assertIn("if level <= 0:", play)
        self.assertIn("MediaPlayerEntityFeature.MEDIA_ANNOUNCE", play)
        self.assertIn("play_call(platform, entity_id, url, level, announce)", play)
        self.assertIn("er.async_get(self.hass).async_get(entity_id)", play)
        self.assertIn("async_process_play_media_url(self.hass, path_or_url)", play)
        # A chime plays on the speakers with its switch and lowers the
        # lowering ones for its length; the lowering's Test does the same with
        # the test chime.
        self.assertIn('await self.async_duck_for(chime_seconds(request["chime"], request["repeats"]))', handler)
        self.assertIn('for speaker in self.sound_targets.with_role(CHIME_SWITCH[request["role"]]):', handler)
        self.assertIn('if request["op"] == "duck_test":', handler)
        self.assertIn("await self.async_duck_for(chime_seconds(TEST_CHIME, 1))", handler)
        # Lowered while anything holds it: a sound, Assist; back only once
        # nothing does, then to the saved volume unless it changed meanwhile.
        duck = source[source.index("def _lowering_entities"):source.index("async def _async_volume_set")]
        self.assertIn('entities = [speaker.entity for speaker in targets.with_role("lower")]', duck)
        self.assertIn('speaker_unique_id(entry_device_id(self.entry))', duck)
        self.assertIn("self._duck_holds.add(reason)", duck)
        self.assertIn("self._duck_holds.discard(reason)\n    if self._duck_holds:\n      return", duck)
        self.assertIn("if entity_id in self._ducked:\n        continue", duck)
        self.assertIn("self._duck_sound_cancel = async_call_later(self.hass, seconds, self._async_sound_over)", duck)
        self.assertIn('await self.async_restore_speakers("sound")', duck)
        may = source[source.index("def panel_may_play_on"):source.index("async def _async_handle_sound_request")]
        self.assertIn("if self._panel_secured():", may)
        self.assertIn("self._released.values()", may)

    def test_answers_and_timer_sounds_reach_the_speakers(self):
        source = self.read("assist_satellite.py")
        answer = source[source.index("def _play_answer"):source.index("async def _async_send_answer")]
        self.assertIn("bridge.async_play_on_speaker(target.entity, url, speaker_level(target.volume))", answer)
        # Without "This panel" the answer stays off the panel.
        self.assertIn('answering = targets.with_role("assist")', answer)
        self.assertLess(answer.index("if not targets.panel_assist:"), answer.index("speaker.playable_url_error"))
        self.assertIn('self._async_finish_after_answer(request_id, tts_output.get("media_id"))', answer)
        finish = source[source.index("async def _async_finish_after_answer"):]
        self.assertIn("tts.async_get_media_source_audio(self.hass, media_id)", finish)
        self.assertIn("self._arm_tts_timer(request_id, seconds + ANSWER_START_S)", finish)
        timers = self.read("timer_host.py")
        sound = timers[timers.index("async def _async_play_timer_sound"):timers.index("def _bridge(self)")]
        # The panel's own choice at its boost; older firmware at the Timer volume.
        self.assertIn("level = (chime_level(target.volume, 100, boost) if boost is not None\n"
                      "                             else chime_level(target.volume, self.timer_volume()))", sound)
        self.assertIn("await bridge.async_play_on_speaker(target.entity, own_sound_path(option), level)", sound)
        self.assertIn('playing = targets.with_role("notify")', sound)
        self.assertLess(sound.index("if not targets.panel:"), sound.index("create_stream ="))

    def test_a_panel_without_a_microphone_keeps_timers(self):
        # The ESP32-S3 boards (user 2026-12-12): no satellite, yet timers,
        # the Timer sound and the Timer volume, through a timer host.
        caps = load_module("capabilities")
        data = {"capabilities": caps.normalise_capabilities({"timers": True})}
        self.assertTrue(caps.supports(data, "timers"))
        self.assertFalse(caps.supports({"capabilities": {}}, "timers"), "never inferred")
        source = self.read("__init__.py")
        self.assertIn('if supports(capabilities, "timers") and not supports(capabilities, "audio_input"):', source)
        self.assertIn("self._timer_host = PanelTimerHost(self.hass, self.entry, self.base_topic, device.id)", source)
        self.assertIn("await self._timer_host.async_stop()", source)
        platforms = source[source.index("def entry_platforms"):source.index("def _remove_stale_local_io_entities")]
        self.assertIn('elif supports(merged_capabilities_data(entry), "timers"):\n    # A panel without a microphone keeps '
                      'timers too: its Timer volume.\n    platforms.append("number")', platforms)
        self.assertIn('elif supports(capabilities, "timers") and timer_sound:', self.read("select.py"))
        self.assertIn('if ((supports(capabilities, "audio_input") or supports(capabilities, "timers"))\n'
                      '            and not supports(capabilities, "timer_settings")):', self.read("number.py"))
        for name in ("timer_sound_select.py", "timer_volume_number.py"):
            self.assertIn("target = timer_target(self.hass, self._entry_id)", self.read(name), name)
        host = self.read("timer_host.py")
        self.assertIn("class HomeTilesAssistSatellite(PanelTimersMixin, AssistSatelliteEntity):",
                      self.read("assist_satellite.py"))
        self.assertIn("class PanelTimerHost(PanelTimersMixin):", host)
        start = host[host.index("async def async_start"):host.index("async def async_stop")]
        self.assertIn('state_topic(self._base, "connected"), handle_connected', start)
        self.assertIn("voice_timers.assist_timer_topic(self._base), handle_timer_request", start)
        self.assertIn("self._register_timer_handler()", start)

    def test_the_files_need_authentication(self):
        source = self.read("sound_view.py")
        self.assertEqual(source.count("requires_auth = True"), 2)
        self.assertIn("parse_chime_name(name)", source)
        self.assertIn("voice_timers.valid_sound_file_name(name)", source)
        self.assertIn("voice_timers.sound_file_usable, path", source)


class SpeakerListKeptTest(unittest.IsolatedAsyncioTestCase):
    """The panel's speaker list survives a restart of Home Assistant (user
    2026-12-13: the media players did nothing until a switch on the Audio page
    was flipped). After the restart the panel can connect and send its list
    before its entry listens (the link takes panels at once), and a list sent
    to nobody is lost."""

    LIST = ('{"v":1,"op":"speakers","panel":true,"panel_notify":false,"panel_assist":true,'
            '"panel_lower":false,"panel_wake":true,"duck":30,"speakers":['
            '{"entity":"media_player.kitchen","volume":40,"notify":true,"assist":false,'
            '"lower":true,"wake":false},'
            '{"entity":"media_player.office","volume":60,"notify":true,"assist":true,'
            '"lower":false,"wake":false}]}')

    def test_store_data(self):
        self.assertEqual(TARGETS.speakers_store_data(self.LIST), {"request": self.LIST})
        self.assertEqual(TARGETS.speakers_store_data(self.LIST.encode()), {"request": self.LIST})
        # Only a valid speaker list is kept.
        self.assertIsNone(TARGETS.speakers_store_data('{"v":1,"op":"chime","chime":3,"repeats":1,"volume":50}'))
        self.assertIsNone(TARGETS.speakers_store_data("not json"))
        self.assertIsNone(TARGETS.speakers_store_data(b"\xff"))
        self.assertIsNone(TARGETS.speakers_store_data(None))

    def test_stored_list_reads_back_as_sent(self):
        kept = TARGETS.stored_speakers({"request": self.LIST})
        self.assertEqual(kept, TARGETS.parse_request(self.LIST)["targets"])
        self.assertEqual([s.entity for s in kept.with_role("lower")], ["media_player.kitchen"])
        self.assertEqual(kept.duck, 30)
        for bad in (None, [], {}, {"request": "not json"}, {"request": 5},
                    {"request": '{"v":1,"op":"test","entity":"media_player.kitchen","volume":4}'}):
            self.assertIsNone(TARGETS.stored_speakers(bad), bad)

    def bridge(self, stored, may_play):
        """Tab5Bridge's speaker list methods on a stand-in."""
        import ast  # noqa: PLC0415
        import types  # noqa: PLC0415

        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        bridge = next(node for node in tree.body if getattr(node, "name", None) == "Tab5Bridge")
        names = {"_apply_sound_request", "_async_load_sound_request", "_async_save_sound_request"}
        methods = [node for node in bridge.body if getattr(node, "name", None) in names]
        self.assertEqual({node.name for node in methods}, names)
        warnings = []
        scope = {"Any": object, "_LOGGER": types.SimpleNamespace(warning=lambda *args: warnings.append(args)),
                 "stored_speakers": TARGETS.stored_speakers, "speakers_store_data": TARGETS.speakers_store_data}
        cls = ast.ClassDef(name="Bridge", bases=[], keywords=[], body=methods, decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), "__init__.py", "exec"),
             scope)

        class Store:
            def __init__(self):
                self.saved = []

            async def async_load(self):
                return stored

            async def async_save(self, data):
                self.saved.append(data)

        instance = scope["Bridge"]()
        instance._sound_request = None
        instance._sound_request_saved = None
        instance._sound_store = Store()
        instance.sound_targets = TARGETS.SoundTargets()
        instance.panel_may_play_on = may_play
        instance.base_topic = "tab5/panel"
        return instance, warnings

    async def test_a_restart_keeps_the_list(self):
        bridge, warnings = self.bridge({"request": self.LIST}, lambda entity: True)
        await bridge._async_load_sound_request()
        self.assertEqual([s.entity for s in bridge.sound_targets.with_role("notify")],
                         ["media_player.kitchen", "media_player.office"])
        self.assertEqual(bridge.sound_targets.duck, 30)
        self.assertEqual(warnings, [])
        # The same list again is not written again; a changed one is.
        await bridge._async_save_sound_request(self.LIST)
        self.assertEqual(bridge._sound_store.saved, [])
        changed = self.LIST.replace('"volume":40', '"volume":45')
        await bridge._async_save_sound_request(changed)
        self.assertEqual(bridge._sound_store.saved, [{"request": changed}])

    async def test_the_release_check_follows_the_declaration(self):
        allowed = {"media_player.office"}
        bridge, warnings = self.bridge({"request": self.LIST}, lambda entity: entity in allowed)
        await bridge._async_load_sound_request()
        # The kept list goes through the release check, quietly at the start.
        self.assertEqual([s.entity for s in bridge.sound_targets.speakers], ["media_player.office"])
        self.assertEqual(warnings, [])
        # A Web Admin password set later admits the rest (declaration change).
        allowed.add("media_player.kitchen")
        bridge._apply_sound_request(log=True)
        self.assertEqual([s.entity for s in bridge.sound_targets.speakers],
                         ["media_player.kitchen", "media_player.office"])

    async def test_nothing_kept_keeps_the_defaults(self):
        bridge, _ = self.bridge(None, lambda entity: True)
        await bridge._async_load_sound_request()
        self.assertIsNone(bridge._sound_request)
        self.assertEqual(bridge.sound_targets, TARGETS.SoundTargets())

    def test_wiring(self):
        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        setup = source[source.index("async_register_sound_views(self.hass)"):]
        self.assertLess(setup.index("await self._async_load_sound_request()"),
                        setup.index("self._unsub_sound = await mqtt.async_subscribe("))
        self.assertIn("await self._async_save_sound_request(msg.payload)", source)
        declaration = source[source.index("    if changed:\n      self._panel_declaration = declaration"):]
        self.assertLess(declaration.index("self._apply_sound_request(log=True)"),
                        declaration.index("sources = self._camera_sources()"))
        self.assertIn("Store(hass, 1, sound_targets_store_key(entry.entry_id)).async_remove()", source)


if __name__ == "__main__":
    unittest.main()
