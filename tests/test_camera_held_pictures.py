"""A video's pictures compressed by their content instead of all at one quality
(user 2026-12-25).

Calm pictures were coarser than they had to be, and those with much in them so
large that they came late: 85 KB in a full screen, of which a P4 takes 20 a
second instead of 30, and 15 KB on the ESP32-S3, which decodes 12 of those a
second and 16 of 8 KB.
"""

from __future__ import annotations

import ast
import asyncio
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

import test_camera_stream_shared as shared
from test_camera_stream_lag import ENTITY
from test_camera_stream_ready import FULL, POPUP, FakeSecondPipe
from test_local_camera_stream import load_camera_stream_module

S3_POPUP = [448, 252]
S3_FULL = [480, 480, 0, "inside"]


def quality_jpeg(quality, size):
    """A JPEG as FFmpeg's begins, with this quality in its table."""
    table = bytes([8] + [16 * quality // 8] * 63)
    head = b"\xff\xd8\xff\xdb\x00\x43\x00" + table
    return head + b"\x01" * (size - len(head) - 2) + b"\xff\xd9"


def options(command):
    """Each output's quality: a number, or (best, KB a picture, worst)."""
    outputs = []
    for part in " ".join(command).split("-c:v mjpeg")[1:]:
        words = part.split()
        given = {name: words[i + 1] for i, name in enumerate(words[:-1]) if name.startswith("-")}
        if "-q:v" in given:
            assert "-b:v" not in given
            outputs.append(int(given["-q:v"]))
            continue
        assert given["-b:v"] == given["-maxrate"] and given["-bufsize"] == given["-rc_init_occupancy"]
        assert given["-lmin"] == given["-qmin"] + "*QP2LAMBDA" and given["-lmax"] == given["-qmax"] + "*QP2LAMBDA"
        assert int(given["-bufsize"]) == 1.5 * int(given["-b:v"]) / RATE
        outputs.append((int(given["-qmin"]), int(given["-b:v"]) / RATE / 8192, int(given["-qmax"])))
    return outputs


RATE = 50  # what FFmpeg says it takes the camera for
SAID = [
    b"[info] Input #0, rtsp, from 'rtsp://user:secret@192.0.2.1/live':",
    b"[info]   Stream #0:0: Video: mjpeg, yuvj420p, 1920x1080, 7 fps, 7 tbr, 90k tbn",
    b"[h264 @ 0x5] [warning] co located POCs unavailable",
    b"[info] Output #0, image2pipe, to 'pipe:1':",
    b"[info]   Stream #0:0: Video: mjpeg, yuvj420p(pc, progressive), 752x424 [SAR 1:1 DAR 16:9], q=2-31, 200 kb/s, 50 fps, 50 tbn",
]


SETUP = Path(__file__).resolve().parents[1] / "custom_components/tab5_lvgl/__init__.py"


class FakeStore:
    """Home Assistant's Store, its file a dict that outlives a restart."""

    files: dict = {}
    broken = False

    def __init__(self, hass, version, key):
        self.key = key

    async def async_load(self):
        if FakeStore.broken:
            raise ValueError("not JSON")
        return self.files.get(self.key)

    def async_delay_save(self, data, delay):
        assert 0 < delay < 60
        self.files[self.key] = data()


class HeldPicturesTest(unittest.IsolatedAsyncioTestCase):
    wait_for = shared.SharedStreamTest.wait_for
    frames = shared.SharedStreamTest.frames

    async def asyncSetUp(self):
        FakeSecondPipe.made = []
        await shared.SharedStreamTest.asyncSetUp(self)
        self.module.CAMERA_PIPELINE_LINGER_SECONDS = 0.0
        self.module.SecondPipe = FakeSecondPipe

    async def asyncTearDown(self):
        await shared.SharedStreamTest.asyncTearDown(self)

    async def panel(self, device, view, also=None, fps=30, window=4, chunk=32768, quality=None):
        width, height, *turned = view
        session = await self.manager.async_create_session(
            device, ENTITY, width, height, fps, "full" if turned else None, *(turned or (0, None)),
            window, chunk, quality, None, also)
        await self.manager.async_take_session(session.token)
        return asyncio.create_task(self.connection._async_stream(session, None, device))

    async def close_panel(self, device, task):
        await self.manager.async_stop_device(device)
        await asyncio.wait_for(task, 3)

    async def command_of(self, *view, **options_):
        self.processes.clear()
        self.commands.clear()
        task = await self.panel("a", *view, **options_)
        await self.wait_for(lambda: self.commands)
        command = list(self.commands[0])
        await self.close_panel("a", task)
        await self.wait_for(lambda: self.manager._broadcasts == {})
        return options(command)

    async def test_what_each_panel_gets(self):
        self.manager.note_frame_rate(ENTITY, RATE)
        popup, full, software = (8, 40, 18), (9, 54, 20), (11, 12, 20)
        self.assertEqual(await self.command_of(POPUP, FULL), [popup, full])
        self.assertEqual(await self.command_of(FULL, POPUP), [full, popup])
        self.assertEqual(await self.command_of(POPUP), [popup])
        # The S3, whichever view it asks for first.
        self.assertEqual(await self.command_of(S3_POPUP, S3_FULL, fps=20, window=2), [software, software])
        self.assertEqual(await self.command_of(S3_FULL, S3_POPUP, fps=20, window=2), [software, software])
        # The larger S3 panels in their own size: 800x480 and, upright, 480x800 turned,
        # 1024x600 asks for 592 rows. Twice as much for the full screen, not the popup.
        larger = (11, 24, 20)
        for full in ([800, 480, 0, "inside"], [800, 480, 180, "inside"], [1024, 592, 0, "inside"]):
            self.assertEqual(await self.command_of(S3_POPUP, full, window=2), [software, larger])
            self.assertEqual(await self.command_of(full, S3_POPUP, window=2), [larger, software])
        self.assertEqual(await self.command_of([480, 480, 180, "inside"], S3_POPUP, window=2), [software, software])
        # Turned by a quarter the picture is 480 wide: 480x270 as on the small ones.
        self.assertEqual(await self.command_of([800, 480, 90, "inside"], S3_POPUP, window=2), [software, software])
        # As before: a panel on a slower transport, an older one, one with its own quality.
        self.assertEqual(await self.command_of(POPUP, FULL, window=2), [11, 11])
        self.assertEqual(await self.command_of(POPUP, FULL, chunk=8192), [11, 11])
        self.assertEqual(await self.command_of(POPUP, window=None, chunk=None), [11])
        self.assertEqual(await self.command_of(POPUP, FULL, quality=5), [5, 5])
        # A rate it cannot be told by.
        self.manager._frame_rates[ENTITY] = 90000.0
        self.assertEqual(await self.command_of(POPUP, FULL), [11, 11])

    async def after_a_restart(self):
        """A new manager as the setup makes it, with what the last one saved."""
        tree = ast.parse(SETUP.read_text(encoding="utf-8"))
        keep = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_async_keep_camera_rates")
        body = [ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), keep]
        scope = {"Store": FakeStore, "_LOGGER": self.module._LOGGER,
                 "CAMERA_RATES_STORE_KEY": self.module.CAMERA_RATES_STORE_KEY,
                 "CAMERA_RATES_SAVE_DELAY_S": self.module.CAMERA_RATES_SAVE_DELAY_S}
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(SETUP), "exec"), scope)
        manager = self.module.CameraStreamManager(self.manager.hass)
        await scope["_async_keep_camera_rates"](None, manager)
        return manager

    async def test_the_rates_outlive_a_restart(self):
        FakeStore.files = {}
        first = await self.after_a_restart()
        self.assertIsNone(first.frame_rate(ENTITY))
        first.note_frame_rate(ENTITY, 50.0)
        first.note_frame_rate("camera.b", 25.0)
        first.note_frame_rate("camera.b", None)  # told by it, it went wrong
        second = await self.after_a_restart()
        self.assertEqual((second.frame_rate(ENTITY), second.frame_rate("camera.b")), (50.0, None))
        # A camera set to another rate meanwhile, and one tried again.
        second.note_frame_rate(ENTITY, 30.0)
        second.note_frame_rate("camera.b", 20.0)
        third = await self.after_a_restart()
        self.assertEqual((third.frame_rate(ENTITY), third.frame_rate("camera.b")), (30.0, 20.0))
        # The first video after the restart is held to its size already.
        self.manager._frame_rates = {}
        self.manager.load_frame_rates({ENTITY: 50.0})
        self.assertEqual(await self.command_of(S3_POPUP, S3_FULL, window=2), [(11, 12, 20), (11, 12, 20)])

    async def test_a_store_that_makes_no_sense(self):
        for stored in (None, [], "x", {ENTITY: "50"}, {ENTITY: True}, {ENTITY: -5}, {ENTITY: float("nan")}, {5: 50.0}):
            FakeStore.files = {self.module.CAMERA_RATES_STORE_KEY: stored}
            self.assertEqual((await self.after_a_restart())._frame_rates, {}, stored)
        FakeStore.files = {self.module.CAMERA_RATES_STORE_KEY: {f"camera.{i}": 25.0 for i in range(500)}}
        self.assertEqual(len((await self.after_a_restart()).known_frame_rates()), self.module.CAMERA_RATES_MAX)
        FakeStore.broken = True
        try:
            with self.assertLogs(self.module._LOGGER, "WARNING"):
                self.assertEqual((await self.after_a_restart())._frame_rates, {})
        finally:
            FakeStore.broken = False

    async def test_the_rate_is_learned_from_the_first_stream(self):
        task = await self.panel("a", POPUP, FULL)
        await self.wait_for(lambda: self.processes)
        self.assertEqual(options(self.commands[0]), [11, 11])
        with self.assertLogs(self.module._LOGGER, "DEBUG") as logs:
            for line in SAID:
                self.processes[0].stderr.queue.put_nowait(line + b"\n")
            await self.wait_for(lambda: self.manager.frame_rate(ENTITY))
        self.assertEqual(self.manager.frame_rate(ENTITY), 50.0)
        self.assertFalse(any("secret" in record.getMessage() for record in logs.records))
        self.processes[0].stdout.queue.put_nowait(quality_jpeg(11, 20000))
        await self.wait_for(lambda: self.frames("a"))
        await self.close_panel("a", task)
        await self.wait_for(lambda: self.manager._broadcasts == {})
        self.assertEqual(await self.command_of(POPUP, FULL), [(8, 40, 18), (9, 54, 20)])

    async def test_panels_that_get_other_pictures_do_not_share_them(self):
        one = await self.panel("a", POPUP)
        await self.wait_for(lambda: len(self.processes) == 1)
        two = await self.panel("b", POPUP, window=1, chunk=None)
        await self.wait_for(lambda: len(self.processes) == 2)
        three = await self.panel("c", POPUP)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.processes), 2)
        for device, task in (("a", one), ("b", two), ("c", three)):
            await self.close_panel(device, task)

    async def test_a_wrong_rate_ends_it_for_this_camera(self):
        # In either view, though only the shown one is looked at.
        for shown in (True, False):
            self.manager._frame_rates.clear()
            self.manager.note_frame_rate(ENTITY, RATE)
            self.processes.clear()
            self.commands.clear()
            FakeSecondPipe.made = []
            task = await self.panel("a", POPUP, FULL)
            await self.wait_for(lambda: self.processes and FakeSecondPipe.made)
            queue = (self.processes[0].stdout if shown else FakeSecondPipe.made[0].pipe).queue
            worst = 18 if shown else 20
            self.processes[0].stdout.queue.put_nowait(quality_jpeg(8, 20000))
            # Much in the picture, and calm ones in between: that is what it is for.
            for _ in range(40):
                queue.put_nowait(quality_jpeg(worst, 43000))
            for _ in range(3):
                for _ in range(29):
                    queue.put_nowait(quality_jpeg(worst, 9000))
                queue.put_nowait(quality_jpeg(worst - 1, 9000))
            await asyncio.sleep(0.05)
            self.assertIsNone(self.processes[0].returncode)
            for _ in range(30):
                queue.put_nowait(quality_jpeg(worst, 9000))
            await self.wait_for(lambda: len(self.processes) == 2)
            self.assertEqual(options(self.commands[1]), [11, 11])
            await self.close_panel("a", task)
            await self.wait_for(lambda: self.manager._broadcasts == {})
            # Whatever FFmpeg says next time.
            self.manager.note_frame_rate(ENTITY, 25.0)
            self.assertEqual(await self.command_of(POPUP), [11])

    async def test_a_camera_that_is_away_is_no_reason_for_good(self):
        self.manager.note_frame_rate(ENTITY, RATE)
        task = await self.panel("a", POPUP)
        await self.wait_for(lambda: self.processes)
        self.processes[0].terminate()
        await self.wait_for(lambda: len(self.processes) == 2)
        self.assertEqual(options(self.commands[1]), [11])
        await self.close_panel("a", task)
        await self.wait_for(lambda: self.manager._broadcasts == {})
        self.assertEqual(await self.command_of(POPUP), [(8, 40, 18)])


@unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
class RealFfmpegTest(unittest.TestCase):
    """What FFmpeg says and does with it, for cameras that name their rate and not."""

    def setUp(self):
        self.module = load_camera_stream_module()

    def run_view(self, source, rate, blind=False, seconds=None, **view):
        session = types.SimpleNamespace(
            source=str(source), entity_id=ENTITY, fps=30, rotate=0, window=4, chunk_bytes=32768, jpeg_quality=None,
            **{"width": 752, "height": 424, "view": "popup", "fit": "cover", **view})
        command = self.module.CameraStreamConnection._ffmpeg_command("ffmpeg", session, 11, rate=rate)
        at = command.index("-i")
        if blind:  # as for a camera (rtsp)
            command[at:at] = ["-fflags", "nobuffer", "-probesize", "32", "-analyzeduration", "0"]
        if seconds:
            command[at:at] = ["-f", "lavfi", "-t", str(seconds)]
        ran = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
        self.assertEqual(ran.returncode, 0, ran.stderr[-2000:])
        pictures = [(self.module.jpeg_quality_of(jpeg), len(jpeg))
                    for jpeg in self.module.JpegFrameParser().feed(ran.stdout)]
        return pictures, asyncio.run(self.learned(ran.stderr))

    async def learned(self, said):
        """The rate the Bridge takes from it, through its own reader."""
        rates = {}
        connection = self.module.CameraStreamConnection.__new__(self.module.CameraStreamConnection)
        connection._manager = types.SimpleNamespace(note_frame_rate=rates.__setitem__)
        reader = asyncio.StreamReader()
        reader.feed_data(said)
        reader.feed_eof()
        await connection._async_log_ffmpeg_stderr(
            types.SimpleNamespace(entity_id=ENTITY), types.SimpleNamespace(stderr=reader), False, watch_lag=False)
        return rates.get(ENTITY)

    def test_calm_pictures_are_better_and_busy_ones_small_enough(self):
        with tempfile.TemporaryDirectory() as folder:
            made = {}
            for name, picture in (("calm", "smptehdbars=s=1280x720:r=20"),
                                  ("busy", "testsrc2=s=1280x720:r=20,noise=alls=17:allf=t")):
                made[name] = Path(folder) / f"{name}.ts"
                subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", picture, "-t", "4", "-c:v", "libx264",
                                "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", "-f", "mpegts", str(made[name])],
                               check=True)
            for blind in (False, True):
                with self.subTest(blind=blind):
                    plain, rate = self.run_view(made["busy"], None, blind)
                    self.assertTrue(rate and 10 <= rate <= 100, rate)
                    self.assertEqual({quality for quality, _ in plain}, {11})
                    calm, again = self.run_view(made["calm"], rate, blind)
                    self.assertEqual(again, rate)
                    self.assertGreaterEqual(len(calm), 70)
                    self.assertEqual({quality for quality, _ in calm[2:]}, {8})
                    busy, _ = self.run_view(made["busy"], rate, blind, width=1280, height=720)
                    late = [size for _, size in busy[20:]]
                    before = sum(size for _, size in self.run_view(made["busy"], None, blind, width=1280, height=720)[0]) / len(busy)
                    self.assertGreater(before, 50 * 1024)
                    self.assertLess(sum(late) / len(late), 44 * 1024, busy[-5:])
                    self.assertGreater(sum(late) / len(late), 28 * 1024, busy[-5:])

    def test_a_source_of_very_many_pictures_a_second_shows_as_expected(self):
        source = "testsrc2=s=64x36:r=90000"
        # Never told by it (more bits a second than FFmpeg takes) ...
        found, rate = self.run_view(source, 90000.0, seconds=0.3)
        self.assertEqual((rate, {quality for quality, _ in found}), (90000.0, {11}))
        # ... and with a wrong one the sign the Bridge goes by (_watch_rate).
        found, _ = self.run_view(source, 50.0, seconds=0.6)
        self.assertGreater(len(found), 12)
        self.assertTrue(all(quality >= 18 and size < 20 * 1024 for quality, size in found[-5:]), found)


if __name__ == "__main__":
    unittest.main()
