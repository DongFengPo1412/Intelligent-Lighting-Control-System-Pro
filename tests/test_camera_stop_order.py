"""Regression tests for camera start/stop ordering without camera hardware."""
import asyncio
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))
from advanced_api import ProApi
from multimodal_hub import MultimodalHub


class CameraOrderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = object.__new__(ProApi)
        self.api.controller = SimpleNamespace(port="test", send_json=lambda _: True)
        self.hub = self.api.vision = MultimodalHub(self.api.controller)
        self.opened = threading.Event()
        self.hub._capture = self.capture
        self.addCleanup(self.hub.stop)

    def capture(self):
        self.opened.set()
        self.hub.stop_event.wait(10)

    async def request(self, enabled, mode="pet", **extra):
        async def body():
            return dict(enabled=enabled, mode=mode, source="camera", **extra)

        return await self.api.handle(SimpleNamespace(
            method="POST", match_info={"action": "vision"}, json=body, app={}
        ))

    async def start_and_check(self):
        self.assertEqual((await self.request(True)).status, 200)
        self.assertTrue(await asyncio.to_thread(self.opened.wait, 2))
        self.assertTrue(self.hub.started)

    async def test_stop_during_board_ack(self):
        for switching in (False, True):
            for ack in (False, True):
                with self.subTest(switching=switching, ack=ack):
                    if switching:
                        await self.start_and_check()
                    self.opened.clear()
                    waiting, release = threading.Event(), threading.Event()

                    def send(_):
                        waiting.set()
                        return release.wait(5) and ack

                    with patch.object(self.api.controller, "send_json", send):
                        start = asyncio.create_task(self.request(True, "fingertip"))
                        try:
                            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                            for _ in range(2):
                                self.assertEqual((await self.request(False)).status, 200)
                        finally:
                            release.set()
                        self.assertEqual((await start).status, 400 if ack else 503)
                    self.assertFalse(self.opened.is_set())
                    self.assertFalse(self.hub.started)
                    self.assertFalse(self.hub.thread and self.hub.thread.is_alive())
                    await self.start_and_check()
                    await self.request(False)

    async def test_queued_start_cannot_replace_explicit_restart(self):
        queued, release = asyncio.Event(), asyncio.Event()
        dispatch = asyncio.to_thread

        async def delayed(fn, *args, **kwargs):
            if fn == self.hub.start and not queued.is_set():
                queued.set()
                await release.wait()
            return await dispatch(fn, *args, **kwargs)

        with patch.object(asyncio, "to_thread", delayed):
            old = asyncio.create_task(self.request(True, "fingertip"))
            try:
                await asyncio.wait_for(queued.wait(), 2)
                self.assertEqual((await self.request(False)).status, 200)
                await self.start_and_check()
                sid = self.hub.active_session_id
            finally:
                release.set()
            self.assertEqual((await old).status, 400)
            self.assertEqual(self.hub.active_session_id, sid)
            self.assertEqual(self.hub.mode, "pet")
            self.assertTrue(self.hub.thread.is_alive())

    async def test_page_stop_survives_missing_ack_and_rejects_late_requests(self):
        a, b = "a" * 32, "b" * 32
        await self.request(True, pc_page=a, pc_order=1)
        old = self.hub.active_session_id
        await self.request(True, "sandbox", pc_page=a, pc_order=3)
        self.assertEqual((await self.request(True, "fingertip", pc_page=a, pc_order=2)).status, 400)
        self.assertEqual(self.hub.mode, "sandbox")
        await self.request(False, session_id=old, pc_page=a, pc_order=4)
        self.assertFalse(self.hub.started)
        await self.request(True, pc_page=b, pc_order=1)
        current = self.hub.active_session_id
        await self.request(False, pc_page=a, pc_order=6)
        self.assertEqual((await self.request(True, pc_page=a, pc_order=5)).status, 400)
        self.assertEqual((await self.request(False, pc_page=b)).status, 400)
        self.assertEqual(self.hub.active_session_id, current)
        await self.request(False, pc_page=b, pc_order=2)
        self.assertFalse(self.hub.thread.is_alive())

    async def test_cancel_page_before_first_reply_does_not_stop_another_tab(self):
        await self.request(True, pc_page="b" * 32, pc_order=1)
        current = self.hub.active_session_id
        await self.request(False, session_id="pending", pc_page="a" * 32, pc_order=2)
        self.assertEqual((await self.request(True, pc_page="a" * 32, pc_order=1)).status, 400)
        self.assertEqual(current, self.hub.active_session_id)
        self.assertTrue(self.hub.thread.is_alive())

    async def test_switch_cannot_take_over_or_restart_a_stopped_camera(self):
        a, b = "a" * 32, "b" * 32
        self.assertEqual((await self.request(True, pc_page=a, pc_order=1)).status, 200)
        for i, mode in enumerate(("sandbox", "fingertip"), 2):
            result = await self.request(True, mode, pc_page=a, pc_order=i, pc_switch=True)
            self.assertEqual(result.status, 200)
        ticket = self.hub.camera_start_ticket((a, 4))
        await self.request(True, pc_page=b, pc_order=1)
        current = self.hub.active_session_id
        with self.assertRaises(RuntimeError):
            self.hub.start("pet", ticket=ticket, page=(a, 4), switching=True)
        self.assertEqual((await self.request(True, pc_page=a, pc_order=4, pc_switch=True)).status, 400)
        self.assertEqual(current, self.hub.active_session_id)
        await self.request(False, pc_page=b, pc_order=2)
        self.assertEqual((await self.request(True, pc_page=a, pc_order=4, pc_switch=True)).status, 400)
        self.assertFalse(self.hub.thread.is_alive())
        self.assertEqual((await self.request(True, pc_switch=True)).status, 400)
        self.assertEqual((await self.request(True, pc_page=a, pc_order=5)).status, 200)

    async def test_unconfirmed_phone_timeout_only_reclaims_its_session(self):
        expired = []
        self.hub.start_remote(on_expire=expired.append)
        previous = self.hub._first_frame_timer
        self.assertTrue(self.hub.status()["awaiting_first_frame"])
        current = self.hub.start_remote(on_expire=expired.append)
        previous.function()
        self.assertEqual(expired, [])
        self.assertEqual(current, self.hub.active_session_id)
        timer = self.hub._first_frame_timer
        timer.function()
        self.assertEqual(expired, [current])
        self.assertFalse(self.hub.started)
        self.assertFalse(self.hub.status()["awaiting_first_frame"])
