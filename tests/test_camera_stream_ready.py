"""A camera's picture is there sooner (user 2026-12-25).

Opening took about a second, going to the full screen and back up to two: the
Bridge started FFmpeg only once the panel had connected, and the other view had
its own FFmpeg, which waited for the camera's next key frame. Now FFmpeg starts
with the request, the panel's other view comes out of the same one, and who
joins gets the newest frame at once.
"""

from __future__ import annotations

import asyncio
import io
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import test_camera_stream_shared as shared
from test_camera_stream_lag import ENTITY, ScriptedPipe
from test_local_camera_stream import jpeg, load_camera_stream_module

POPUP = [752, 424]
FULL = [800, 1280, 270, "contain"]


class FakeSecondPipe:
    """The pipe beside stdout, without file descriptors."""

    made: list["FakeSecondPipe"] = []

    def __init__(self):
        self.pipe = ScriptedPipe()
        self.url = "pipe:9"
        self.spawn_options = {"pass_fds": (9,)}
        self.closed = False
        FakeSecondPipe.made.append(self)

    async def async_reader(self):
        return self.pipe

    def close(self):
        self.closed = True


class ReadyTest(unittest.IsolatedAsyncioTestCase):
    wait_for = shared.SharedStreamTest.wait_for
    frames = shared.SharedStreamTest.frames

    async def asyncSetUp(self):
        FakeSecondPipe.made = []
        await shared.SharedStreamTest.asyncSetUp(self)
        self.module.CAMERA_PIPELINE_LINGER_SECONDS = 0.3
        self.module.SecondPipe = FakeSecondPipe

    async def asyncTearDown(self):
        await shared.SharedStreamTest.asyncTearDown(self)

    async def session(self, device, full=False, also=True):
        width, height, *view = FULL if full else POPUP
        return await self.manager.async_create_session(
            device, ENTITY, width, height, 30, "full" if full else None, *(view or (0, None)),
            also=(POPUP if full else FULL) if also else None)

    async def open_panel(self, device, **options):
        session = await self.session(device, **options)
        await self.manager.async_take_session(session.token)
        return asyncio.create_task(self.connection._async_stream(session, None, device))

    async def close_panel(self, device, task):
        await self.manager.async_stop_device(device)
        await asyncio.wait_for(task, 3)

    async def test_ffmpeg_starts_with_the_request(self):
        session = await self.session("a")
        await self.wait_for(lambda: self.processes)
        await self.manager.async_take_session(session.token)
        # Its first frame is there before the panel has connected.
        first = jpeg(64)
        self.processes[0].stdout.queue.put_nowait(first)
        await asyncio.sleep(0.02)
        task = asyncio.create_task(self.connection._async_stream(session, None, "a"))
        await self.wait_for(lambda: self.frames("a") == [first])
        self.assertEqual(len(self.processes), 1)
        await self.close_panel("a", task)

    async def test_a_panel_that_never_comes_ends_it(self):
        self.module.CAMERA_SESSION_TTL_SECONDS = 0.1
        await self.session("a")
        await self.wait_for(lambda: self.processes and self.processes[0].returncode is not None)
        self.assertEqual(self.manager._broadcasts, {})

    async def test_a_tap_on_the_video_finds_the_other_view_running(self):
        for start_full in (False, True):
            with self.subTest(start_full=start_full):
                self.processes.clear()
                self.commands.clear()
                self.sent.clear()
                FakeSecondPipe.made = []
                before = await self.open_panel("a", full=start_full)
                await self.wait_for(lambda: self.processes and FakeSecondPipe.made)
                command = list(self.commands[0])
                graph = command[command.index("-filter_complex") + 1]
                self.assertEqual(graph.count("select="), 1, "thinned once, before the split")
                thinned, shown, other = graph.split(";")
                self.assertTrue(thinned.endswith("split=2[in0][in1]"), graph)
                self.assertEqual("transpose=2" in shown, start_full)
                self.assertEqual("transpose=2" in other, not start_full)
                self.assertEqual(command[-1], "pipe:9")
                self.assertIn("pipe:1", command)

                self.processes[0].stdout.queue.put_nowait(jpeg(64))
                other_frame = jpeg(70)
                FakeSecondPipe.made[0].pipe.queue.put_nowait(other_frame)
                await self.wait_for(lambda: self.frames("a"))
                self.assertEqual(self.frames("a"), [jpeg(64)], "each view its own frames")

                # The tap: the same panel asks for the other view.
                tapped = await self.open_panel("a", full=not start_full)
                await self.wait_for(lambda: self.frames("a")[-1] == other_frame)
                await asyncio.wait_for(before, 3)
                self.assertEqual(len(self.processes), 1)
                # Shown for longer than the linger: nothing ends it.
                await asyncio.sleep(0.4)
                self.assertIsNone(self.processes[0].returncode)
                await self.close_panel("a", tapped)
                await self.wait_for(lambda: self.processes[0].returncode is not None)
                await self.wait_for(lambda: FakeSecondPipe.made[0].closed)
                await self.wait_for(lambda: self.manager._broadcasts == {})

    async def test_a_host_that_cannot_keep_up_delivers_the_shown_view_alone(self):
        for full in (False, True):
            with self.subTest(full=full):
                self.processes.clear()
                self.commands.clear()
                task = await self.open_panel("a")
                await self.wait_for(lambda: self.processes)
                if full:
                    before = task
                    task = await self.open_panel("a", full=True)
                    await asyncio.wait_for(before, 3)
                with self.assertLogs(self.module._LOGGER, "INFO") as logs:
                    self.processes[0].terminate()  # as the lag guard does, or FFmpeg refused
                    await self.wait_for(lambda: len(self.processes) == 2)
                self.assertTrue(any("without its other view" in r.getMessage() for r in logs.records))
                command = list(self.commands[1])
                self.assertNotIn("-filter_complex", command)
                self.assertEqual("transpose=2" in command[command.index("-vf") + 1], full)
                frame = jpeg(66)
                self.processes[1].stdout.queue.put_nowait(frame)
                await self.wait_for(lambda: self.frames("a")[-1:] == [frame])
                self.assertEqual(len(self.manager._broadcasts), 1)
                await self.close_panel("a", task)
                await self.wait_for(lambda: self.processes[1].returncode is not None)
                await self.wait_for(lambda: self.manager._broadcasts == {})

    async def test_a_second_output_that_cannot_be_read_never_holds_the_shown_one_up(self):
        async def broken(_pipe):
            raise OSError("no such pipe")

        with mock.patch.object(FakeSecondPipe, "async_reader", broken):
            task = await self.open_panel("a")
            await self.wait_for(lambda: self.processes)
            self.processes[0].stdout.queue.put_nowait(jpeg(64))
            # FFmpeg would block on it: ended, and started again without.
            await self.wait_for(lambda: len(self.processes) == 2)
        self.assertNotIn("-filter_complex", self.commands[1])
        frame = jpeg(66)
        self.processes[1].stdout.queue.put_nowait(frame)
        await self.wait_for(lambda: self.frames("a")[-1:] == [frame])
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.processes), 2)
        await self.close_panel("a", task)

    async def test_an_older_panel_gets_the_stream_as_before(self):
        task = await self.open_panel("a", also=False)
        await self.wait_for(lambda: self.processes)
        self.assertIn("-vf", self.commands[0])
        self.assertEqual(FakeSecondPipe.made, [])
        await self.close_panel("a", task)

    async def test_an_other_view_that_makes_no_sense_is_left_aside(self):
        view = self.manager._other_view
        self.assertEqual(view(FULL, "popup", 30), self.module.OtherView(800, 1280, "full", 270, "contain"))
        self.assertEqual(view(POPUP, "full", 30), self.module.OtherView(752, 424, "popup", 0, "cover"))
        for bad in (None, "x", 5, [], [752], [752, 424, 0], [10, 10, 0, "contain"], [800, 1280, 45, "contain"],
                    [800, 1280, 270, "stretched"], ["a", "b"], POPUP):
            self.assertIsNone(view(bad, "popup", 30), bad)
        self.assertIsNone(view(FULL, "full", 30))


@unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
class RealFfmpegTest(unittest.TestCase):
    def test_both_views_come_out_of_one_ffmpeg(self):
        from PIL import Image

        module = load_camera_stream_module()
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / "clip.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=20:d=2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
            session = types.SimpleNamespace(source=str(clip), fps=30, width=752, height=424, view="popup", rotate=0,
                                            fit="cover")
            other = types.SimpleNamespace(source=str(clip), fps=30, width=800, height=1280, view="full", rotate=270,
                                          fit="contain")
            second = Path(folder) / "other.mjpeg"
            command = module.CameraStreamConnection._ffmpeg_command("ffmpeg", session, 11, other, str(second))
            ran = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
            self.assertEqual(ran.returncode, 0, ran.stderr[-2000:])
            for data, size in ((ran.stdout, (752, 424)), (second.read_bytes(), (800, 1280))):
                frames = list(module.JpegFrameParser().feed(data))
                self.assertGreaterEqual(len(frames), 38)
                self.assertEqual(Image.open(io.BytesIO(frames[0])).size, size)


@unittest.skipIf(os.name == "nt", "file descriptors are not handed on there")
class SecondPipeTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_child_writes_and_its_end_is_seen(self):
        module = load_camera_stream_module()
        pipe = module.SecondPipe()
        fd = pipe.url.removeprefix("pipe:")
        process = await asyncio.create_subprocess_exec("sh", "-c", f"echo frames >&{fd}", **pipe.spawn_options)
        reader = await pipe.async_reader()
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"frames\n")
        await process.wait()
        pipe.close()


if __name__ == "__main__":
    unittest.main()
