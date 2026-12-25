"""A Camera tile's video (tile_video.py, docs-dev/images.md).

The panel sets the pace: two pictures on their way at most, always the newest,
the next one only after the panel said it is done with one.
"""

from __future__ import annotations

import asyncio
import types
import unittest
from unittest import mock

from test_camera_stream_lag import ENTITY, SOURCE, FakeHass, FakeProcess
from test_images import BROKER, IMAGES, PREFIX, Session
from test_link_protocol import load_link_module
from test_local_camera_stream import jpeg, load_camera_stream_module

VIDEO = load_link_module("tile_video")
TOPIC = f"{PREFIX}/camera/door/image/416x304/live"


class Camera:
    """The camera's stream: only its newest picture waits."""

    def __init__(self):
        self.queue = asyncio.Queue(maxsize=1)
        self.closed = False

    def picture(self, data):
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(data)

    async def next(self):
        return await self.queue.get()

    def close(self):
        self.closed = True


class TileVideoTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.broker = BROKER.LinkBroker()
        self.cameras = []
        self.stream = True
        self.stills = []
        self.allowed = {"camera.door"}

        def video(session, topic, parsed):
            async def join():
                if not self.stream:
                    return None
                self.cameras.append(Camera())
                return self.cameras[-1]

            async def still(budget):
                self.stills.append(budget)
                return b"\xff\xd8still"
            return VIDEO.TileVideo(
                self.broker, session, topic, name=parsed.entity_id, join=join, still=still,
                payload=lambda key, data: IMAGES.build_payload(key, parsed.width, parsed.height, data))

        self.service = IMAGES.ImageService(
            self.broker, source=lambda entity: IMAGES.Source(None, None, 10.0), render=None,
            allowed=lambda session, entity: entity in self.allowed,
            track=lambda entities, changed: (lambda: None), video=video)

    async def asyncTearDown(self):
        self.service.stop()

    async def settle(self):
        for _ in range(20):
            await asyncio.sleep(0)

    def panel(self, name="PANEL1"):
        session = Session(name)
        self.broker.attach(session)
        return session

    def shown(self, session, topic=TOPIC):
        self.assertTrue(self.broker.panel_publish(session, f"{session.base}/stat/tile_video", topic.encode(), False))

    @staticmethod
    def pictures(session):
        return [payload.split(b"\n", 1)[1] for _topic, payload, _retain in session.received]

    async def feed(self, *pictures):
        for picture in pictures:
            self.cameras[-1].picture(picture)
            await self.settle()

    async def test_the_panel_sets_the_pace_and_gets_the_newest(self):
        panel = self.panel()
        self.broker.panel_subscribe(panel, TOPIC)
        await self.settle()
        await self.feed(b"1", b"2", b"3", b"4", b"5")
        self.assertEqual(self.pictures(panel), [b"1", b"2"], "two on their way, no more")
        self.shown(panel)
        await self.settle()
        self.assertEqual(self.pictures(panel), [b"1", b"2", b"5"], "the newest, 3 and 4 are gone")
        self.assertEqual(self.broker.retained(TOPIC), None, "video is not retained")
        keys = [payload.split(b" ")[1] for _topic, payload, _retain in panel.received]
        self.assertEqual(len(set(keys)), 3)
        self.assertTrue(panel.received[0][1].startswith(b"HTIMG1 0000000000000001 416x304\n"))

    async def test_another_topics_answer_does_not_count(self):
        panel = self.panel()
        self.broker.panel_subscribe(panel, TOPIC)
        await self.settle()
        await self.feed(b"1", b"2", b"3")
        self.shown(panel, f"{PREFIX}/camera/yard/image/416x304/live")
        await self.settle()
        self.assertEqual(len(panel.received), 2)

    async def test_a_lost_answer_does_not_stop_the_video(self):
        with mock.patch.object(VIDEO, "SHOWN_TIMEOUT_S", 0.03):
            panel = self.panel()
            self.broker.panel_subscribe(panel, TOPIC)
            await self.settle()
            await self.feed(b"1", b"2", b"3")
            await asyncio.sleep(0.05)
            self.assertEqual(self.pictures(panel), [b"1", b"2", b"3"])

    async def test_each_panel_has_its_own_pace_and_end(self):
        first, second = self.panel("PANEL1"), self.panel("PANEL2")
        self.broker.panel_subscribe(first, TOPIC)
        await self.settle()
        self.broker.panel_subscribe(second, TOPIC)
        await self.settle()
        one, two = self.cameras
        for data in (b"1", b"2", b"3"):
            one.picture(data)
            two.picture(data)
            await self.settle()
        self.shown(first)
        await self.settle()
        self.assertEqual((len(first.received), len(second.received)), (3, 2))
        self.broker.panel_unsubscribe(first, TOPIC)
        await self.settle()
        self.assertTrue(one.closed)
        self.assertFalse(two.closed)
        self.broker.detach(second)
        await self.settle()
        self.assertTrue(two.closed, "a panel that left lets go of the camera")

    async def test_a_camera_the_panel_may_not_see_sends_nothing(self):
        self.allowed.clear()
        panel = self.panel()
        self.broker.panel_subscribe(panel, TOPIC)
        await self.settle()
        self.assertEqual(self.cameras, [])
        self.allowed.add("camera.door")
        self.service.recheck()
        await self.settle()
        self.assertEqual(len(self.cameras), 1)
        self.allowed.clear()
        self.service.recheck()
        await self.settle()
        self.assertTrue(self.cameras[0].closed)

    async def test_the_stream_is_joined_again_after_its_end(self):
        with mock.patch.object(VIDEO, "REJOIN_S", 0.01):
            panel = self.panel()
            self.broker.panel_subscribe(panel, TOPIC)
            await self.settle()
            await self.feed(b"1", None)
            self.assertTrue(self.cameras[0].closed)
            await asyncio.sleep(0.03)
            await self.feed(b"2")
            self.assertEqual(self.pictures(panel), [b"1", b"2"])

    async def test_a_camera_without_a_stream_sends_its_stills(self):
        self.stream = False
        panel = self.panel()
        self.broker.panel_subscribe(panel, TOPIC)
        with mock.patch.object(VIDEO, "STILL_EVERY_S", 0.01):
            await asyncio.sleep(0.05)
        self.assertGreater(len(self.stills), 1)
        self.assertEqual(len(panel.received), 1, "the same still is not sent again")


class SharedStreamTest(unittest.IsolatedAsyncioTestCase):
    """The tile's place in the camera's shared FFmpeg (camera_stream.py)."""

    async def test_the_tile_joins_ffmpeg_in_its_own_size(self):
        module = load_camera_stream_module()
        manager = module.CameraStreamManager(FakeHass())
        commands, processes = [], []

        async def stream_source(hass, entity_id):
            return SOURCE if entity_id == ENTITY else None

        async def spawn(*command, **kwargs):
            commands.append(command)
            processes.append(FakeProcess())
            return processes[-1]

        with (
            mock.patch.object(module, "async_get_stream_source", stream_source),
            mock.patch.object(module, "get_ffmpeg_manager", lambda hass: types.SimpleNamespace(binary="ffmpeg")),
            mock.patch.object(module.asyncio, "create_subprocess_exec", spawn),
        ):
            self.assertIsNone(await manager.async_tile_video("camera.still", 416, 304, 15, "cover", 7, 0))
            video = await manager.async_tile_video(ENTITY, 416, 304, 15, "cover", 7, 0)
            for _ in range(10):
                await asyncio.sleep(0)
            command = commands[0]
            filters = command[command.index("-vf") + 1]
            self.assertIn("floor(t*15)", filters)
            self.assertIn("scale=416:304:force_original_aspect_ratio=increase", filters)
            self.assertIn("crop=416:304", filters)
            self.assertEqual(command[command.index("-q:v") + 1], "7")
            processes[0].stdout.queue.put_nowait(jpeg(1))
            self.assertEqual(await asyncio.wait_for(video.next(), 1), jpeg(1))
            video.close()
            self.assertEqual(manager._broadcasts, {}, "nobody watches: FFmpeg stops")
            for _ in range(20):
                await asyncio.sleep(0)


if __name__ == "__main__":
    unittest.main()
