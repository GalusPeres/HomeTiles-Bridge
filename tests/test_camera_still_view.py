"""The large view of a Camera tile as a picture every so many seconds (HomeTiles #215).

A webcam one only wants to look at: popup and full screen show a still at the
tile's interval in place of the video, also of a camera that has a stream.
"""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
from unittest import mock

import test_local_camera_popup as popup
from test_local_camera_popup import ENTITY, OTHER, SNAPSHOT, FakeProcess
from test_local_camera_stream import jpeg

FULL = (1280, 800, 24, "full", 90, "contain")


class StillViewTest(unittest.IsolatedAsyncioTestCase):
    get_image = popup.PopupLiveViewerTest.get_image
    spawn = popup.PopupLiveViewerTest.spawn
    send_frame = popup.PopupLiveViewerTest.send_frame
    send_control = popup.PopupLiveViewerTest.send_control
    wait_for = popup.PopupLiveViewerTest.wait_for

    async def asyncSetUp(self):
        await popup.PopupLiveViewerTest.asyncSetUp(self)
        self.sources = 0

    async def asyncTearDown(self):
        await popup.PopupLiveViewerTest.asyncTearDown(self)

    async def stream_source(self, hass, entity_id):
        self.sources += 1
        return "https://camera.local/live.m3u8"

    async def test_a_camera_with_a_stream_is_shown_as_pictures(self):
        for view in ((752, 424, 30), FULL):
            with self.subTest(view=view):
                session = await self.manager.async_create_session("viewer", OTHER, *view, still=60)
                self.assertIsNone(session.source)
                self.assertEqual(session.still_every, 60)
                self.assertEqual(session.first_image, SNAPSHOT)
        self.assertEqual(self.sources, 0, "its stream is never asked for")
        # Without the wish the video as ever.
        session = await self.manager.async_create_session("viewer", OTHER, 752, 424, 30)
        self.assertEqual((session.source, session.still_every), ("https://camera.local/live.m3u8", None))

    async def test_another_panels_camera_is_not_kept_awake_for_it(self):
        session = await self.manager.async_create_session("viewer", ENTITY, 752, 424, 24, still=10)
        self.assertIsNone(session.live)
        self.assertEqual(self.published, [])

    async def test_a_camera_without_any_picture_plays_its_stream(self):
        async def nothing(hass, entity_id, **kwargs):
            raise RuntimeError("no picture yet")

        with mock.patch.object(self.module, "async_get_image", nothing):
            session = await self.manager.async_create_session("viewer", OTHER, 752, 424, 30, still=60)
        self.assertEqual((session.source, session.still_every), ("https://camera.local/live.m3u8", None))

    async def test_only_the_tiles_own_seconds(self):
        for wrong in (2, 61, 0, -5, "60", 10.5, True, [60]):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "camera_invalid_stream_request"):
                await self.manager.async_create_session("viewer", OTHER, 752, 424, 30, still=wrong)

    async def test_the_panel_gets_the_picture(self):
        session = await self.manager.async_create_session("viewer", OTHER, 752, 424, 30, still=60)
        await self.manager.async_take_session(session.token)
        task = asyncio.create_task(self.connection._async_stream(session, None, None))
        await self.wait_for(lambda: self.sent)
        self.assertNotIn("https://camera.local/live.m3u8", self.commands[0])
        await self.manager.async_stop_device("viewer")
        await asyncio.wait_for(task, 2)


class StillRhythmTest(unittest.IsolatedAsyncioTestCase):
    get_image = popup.StillFeederTest.get_image
    feed = popup.StillFeederTest.feed

    async def asyncSetUp(self):
        await popup.StillFeederTest.asyncSetUp(self)

    async def asyncTearDown(self):
        await popup.StillFeederTest.asyncTearDown(self)

    def session(self, every):
        session = popup.StillFeederTest.session(self)
        session.still_every = every
        return session

    async def test_one_picture_right_away_then_one_per_interval(self):
        process = await self.feed(self.session(60), 0.6)
        self.assertEqual(self.calls, 1, "the first one may be older: the one of now at once, then a minute nothing")
        self.assertEqual(process.written[0], b"first")
        self.assertEqual(set(process.written[1:]), {self.returned[0]})
        # In fractions of a second for the test: three more intervals.
        self.calls = 0
        await self.feed(self.session(0.2), 0.7)
        self.assertIn(self.calls, (3, 4))

    async def test_a_picture_that_did_not_come_is_tried_again_soon(self):
        self.error = RuntimeError("camera offline")
        with mock.patch.object(self.module, "CAMERA_STILL_EVERY_RETRY_S", 0.1):
            await self.feed(self.session(60), 0.35)
        self.assertIn(self.calls, (3, 4))


class PictureOfNowTest(unittest.IsolatedAsyncioTestCase):
    """Home Assistant's still of a camera with only a stream is that stream's last key frame, also an old one."""

    def setUp(self):
        from test_local_camera_stream import load_camera_stream_module
        self.module = load_camera_stream_module()
        self.manager = self.module.CameraStreamManager(popup.FakeHass())
        self.waited = []
        self.camera = types.SimpleNamespace(use_stream_for_stills=True)

        async def stream_image(camera, wait_for_next_keyframe=False):
            self.waited.append((camera, wait_for_next_keyframe))
            await asyncio.sleep(self.key_frame_after)
            return jpeg(80)

        self.key_frame_after = 0
        ha, components = types.ModuleType("homeassistant"), types.ModuleType("homeassistant.components")
        camera, helper = (types.ModuleType(f"homeassistant.components.{name}") for name in ("camera", "camera.helper"))
        helper.get_camera_from_entity_id = lambda hass, entity_id: self.camera
        helper.async_get_stream_image = stream_image
        camera.helper, components.camera = helper, camera
        self.modules = mock.patch.dict(sys.modules, {
            "homeassistant": ha, "homeassistant.components": components,
            "homeassistant.components.camera": camera, "homeassistant.components.camera.helper": helper})
        self.modules.start()
        self.addCleanup(self.modules.stop)

        async def get_image(hass, entity_id, **kwargs):
            return types.SimpleNamespace(content=b"old")
        patcher = mock.patch.object(self.module, "async_get_image", get_image)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_next_key_frame_is_waited_for(self):
        image = await self.manager._async_get_still_of_now(OTHER, 1)
        self.assertEqual(image.content, jpeg(80))
        self.assertEqual(self.waited, [(self.camera, True)])

    async def test_without_one_the_picture_there_is(self):
        self.key_frame_after = 5
        image = await self.manager._async_get_still_of_now(OTHER, 0.05)
        self.assertEqual(image.content, b"old")

    async def test_a_camera_with_pictures_of_its_own_is_asked_directly(self):
        self.camera.use_stream_for_stills = False
        image = await self.manager._async_get_still_of_now(OTHER, 1)
        self.assertEqual((image.content, self.waited), (b"old", []))


if __name__ == "__main__":
    unittest.main()
