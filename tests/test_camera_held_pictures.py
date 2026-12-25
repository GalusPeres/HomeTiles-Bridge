"""A video's pictures held to a size instead of all at one quality (user 2026-12-25).

Calm pictures were coarser than they had to be, and those with much in them so
large that they came late: 85 KB in a full screen, of which a P4 takes 20 a
second instead of 30, and 15 KB on the ESP32-S3, which decodes 12 of those a
second and 16 of 8 KB.
"""

from __future__ import annotations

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
    """-q:v, -lmax, -maxrate, -bufsize of each output, in KB for the last."""
    outputs, current = [], {}
    for name, value in zip(command, command[1:]):
        if name in ("-q:v", "-lmax", "-maxrate"):
            current[name] = value
        elif name == "-bufsize":
            current[name] = int(value) / 8192
        elif name == "-flush_packets":
            outputs.append(current)
            current = {}
    return outputs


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
        popup = {"-q:v": "8", "-lmax": "18*QP2LAMBDA", "-maxrate": "2000M", "-bufsize": 44}
        full = {"-q:v": "9", "-lmax": "15*QP2LAMBDA", "-maxrate": "2000M", "-bufsize": 60}
        software = {"-q:v": "11", "-lmax": "20*QP2LAMBDA", "-maxrate": "2000M", "-bufsize": 12}
        plain = {"-q:v": "11"}
        self.assertEqual(await self.command_of(POPUP, FULL), [popup, full])
        self.assertEqual(await self.command_of(FULL, POPUP), [full, popup])
        self.assertEqual(await self.command_of(POPUP), [popup])
        # The S3, whichever view it asks for first.
        self.assertEqual(await self.command_of(S3_POPUP, S3_FULL, fps=20, window=2), [software, software])
        self.assertEqual(await self.command_of(S3_FULL, S3_POPUP, fps=20, window=2), [software, software])
        # As before: a panel on a slower transport, an older one, one with its own quality.
        self.assertEqual(await self.command_of(POPUP, FULL, window=2), [plain, plain])
        self.assertEqual(await self.command_of(POPUP, FULL, chunk=8192), [plain, plain])
        self.assertEqual(await self.command_of(POPUP, window=None, chunk=None), [plain])
        self.assertEqual(await self.command_of(POPUP, FULL, quality=5), [{"-q:v": "5"}] * 2)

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

    async def fall_behind(self, process):
        """FFmpeg's reports a second and more behind the clock."""
        for at in range(1, 200):
            if process.returncode is not None:
                return
            for line in (f"frame={at}", f"out_time_us={at * 1000}", "progress=continue"):
                process.stderr.queue.put_nowait(line.encode() + b"\n")
            await asyncio.sleep(0.01)

    async def test_a_host_that_is_too_slow_for_it_gets_one_quality(self):
        self.module.CAMERA_STREAM_MAX_LAG_SECONDS = 0.05
        for opening in (1, 2):
            self.processes.clear()
            self.commands.clear()
            task = await self.panel("a", POPUP, FULL)
            await self.wait_for(lambda: self.processes)
            self.assertEqual([len(o) for o in options(self.commands[0])], [4, 4])
            self.processes[0].stdout.queue.put_nowait(quality_jpeg(8, 20000))
            await self.wait_for(lambda: self.frames("a"))
            await self.fall_behind(self.processes[0])
            await self.wait_for(lambda: len(self.processes) == 2)
            # The other view stays ready.
            self.assertEqual(options(self.commands[1]), [{"-q:v": "11"}] * 2)
            if opening == 1:
                # Still too slow: then without it, as before.
                self.processes[1].stdout.queue.put_nowait(quality_jpeg(11, 20000))
                await asyncio.sleep(0.02)
                await self.fall_behind(self.processes[1])
                await self.wait_for(lambda: len(self.processes) == 3)
                self.assertEqual(options(self.commands[2]), [{"-q:v": "11"}])
            await self.close_panel("a", task)
            await self.wait_for(lambda: self.manager._broadcasts == {})
        # Twice is enough: from the start from now on.
        self.assertEqual(await self.command_of(POPUP, FULL), [{"-q:v": "11"}] * 2)

    async def test_a_source_without_a_rate_gets_one_quality(self):
        # In either view, though only the shown one is looked at.
        for shown in (True, False):
            self.manager._held_lags.clear()
            self.processes.clear()
            self.commands.clear()
            FakeSecondPipe.made = []
            task = await self.panel("a", POPUP, FULL)
            await self.wait_for(lambda: self.processes and FakeSecondPipe.made)
            queue = (self.processes[0].stdout if shown else FakeSecondPipe.made[0].pipe).queue
            worst = 18 if shown else 15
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
            self.assertEqual(options(self.commands[1]), [{"-q:v": "11"}] * 2)
            await self.close_panel("a", task)
            await self.wait_for(lambda: self.manager._broadcasts == {})
            self.assertEqual(await self.command_of(POPUP), [{"-q:v": "11"}])

    async def test_a_camera_that_is_away_is_no_reason_for_good(self):
        task = await self.panel("a", POPUP)
        await self.wait_for(lambda: self.processes)
        self.processes[0].terminate()
        await self.wait_for(lambda: len(self.processes) == 2)
        self.assertEqual(options(self.commands[1]), [{"-q:v": "11"}])
        await self.close_panel("a", task)
        await self.wait_for(lambda: self.manager._broadcasts == {})
        self.assertEqual((await self.command_of(POPUP))[0]["-q:v"], "8")


@unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
class RealFfmpegTest(unittest.TestCase):
    def pictures(self, source, module, seconds=2, **view):
        session = types.SimpleNamespace(
            source=source, fps=30, rotate=0, window=4, chunk_bytes=32768, jpeg_quality=None,
            **{"width": 752, "height": 424, "view": "popup", "fit": "cover", **view})
        command = module.CameraStreamConnection._ffmpeg_command("ffmpeg", session, 11)
        command[command.index("pipe:1"):command.index("pipe:1")] = ["-t", str(seconds)]
        ran = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
        self.assertEqual(ran.returncode, 0, ran.stderr[-2000:])
        return [(module.jpeg_quality_of(jpeg), len(jpeg)) for jpeg in module.JpegFrameParser().feed(ran.stdout)]

    def test_calm_pictures_are_better_and_none_is_too_large(self):
        module = load_camera_stream_module()
        with tempfile.TemporaryDirectory() as folder:
            made = {}
            for name, picture in (("calm", "smptehdbars=s=1280x720:r=25"),
                                  ("busy", "testsrc2=s=1280x720:r=25,noise=alls=60:allf=t")):
                made[name] = str(Path(folder) / f"{name}.mp4")
                subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", picture, "-t", "2", "-c:v", "libx264",
                                "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p", made[name]], check=True)
            calm = self.pictures(made["calm"], module)
            self.assertGreaterEqual(len(calm), 48)
            self.assertEqual({quality for quality, _ in calm}, {8})
            busy = self.pictures(made["busy"], module)
            self.assertGreaterEqual(len(busy), 48)
            self.assertTrue(all(8 < quality <= 18 for quality, _ in busy), busy[:5])
            fits = [size <= 44 * 1024 for quality, size in busy if quality < 18]
            self.assertTrue(all(fits))
            full = self.pictures(made["busy"], module, width=800, height=1280, view="full", fit="contain")
            self.assertTrue(all(9 < quality <= 15 for quality, _ in full), full[:5])

    def test_a_source_of_very_many_pictures_a_second_shows_as_expected(self):
        module = load_camera_stream_module()
        source = "testsrc2=s=64x36:r=90000"
        session = types.SimpleNamespace(source=source, fps=30, width=752, height=424, view="popup", rotate=0, fit="cover",
                                        window=4, chunk_bytes=32768, jpeg_quality=None)
        command = module.CameraStreamConnection._ffmpeg_command("ffmpeg", session, 11)
        at = command.index("-i")
        command[at:at] = ["-f", "lavfi", "-t", "0.6"]
        ran = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
        self.assertEqual(ran.returncode, 0, ran.stderr[-2000:])
        found = [(module.jpeg_quality_of(jpeg), len(jpeg)) for jpeg in module.JpegFrameParser().feed(ran.stdout)]
        self.assertGreater(len(found), 12)
        # The sign the Bridge goes by (_watch_rate).
        self.assertTrue(all(quality == 18 and size < 22 * 1024 for quality, size in found[-5:]), found)


if __name__ == "__main__":
    unittest.main()
