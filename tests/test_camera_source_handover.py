"""Camera ownership across concurrent control pages, without camera hardware."""

import asyncio
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))
from access_control import AccessPolicy
from advanced_api import ProApi
from multimodal_hub import MultimodalHub


class CameraHandoverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = AccessPolicy(token="test" * 8, trust_private=False)
        self.api = object.__new__(ProApi)
        self.api.controller = SimpleNamespace(port="test", send_json=lambda _: True)
        self.hub = self.api.vision = MultimodalHub(self.api.controller)
        self.hub._capture = lambda: self.hub.stop_event.wait(10)
        self.addCleanup(self.hub.stop)

    async def request(self, source, enabled=True, session_id=None, **options):
        async def body():
            return dict(source=source, enabled=enabled, session_id=session_id, **options)

        req = SimpleNamespace(
            method="POST", match_info={"action": "vision"}, json=body,
            app={"access_policy": self.policy}, host="localhost", remote="127.0.0.1",
            headers={}, cookies={}, query={}, secure=False,
        )
        response = await asyncio.wait_for(self.api.handle(req), 5)
        return response.status, json.loads(response.text)

    def assert_active(self, response, source):
        status, data = response
        self.assertEqual(status, 200, data.get("error"))
        self.assertTrue(self.hub.started)
        self.assertEqual(self.hub.source, source)
        self.assertTrue(data["running"])
        self.assertEqual(data["source"], source)
        self.assertEqual(data["session_id"], self.hub.active_session_id)
        cap = self.policy._vision_caps[data["vision_token"]]
        self.assertFalse(cap["revoked"])
        self.assertEqual((cap["source"], cap["session_id"]), (source, data["session_id"]))

    def assert_rejected(self, response):
        status, data = response
        self.assertIn(status, (400, 409), data.get("error"))
        self.assertNotIn("vision_token", data)
        self.assertIsNone(data.get("session_id"))

    async def pending_ack(self, source):
        waiting, release = threading.Event(), threading.Event()

        def send(_):
            waiting.set()
            return release.wait(5)

        self.api.controller.send_json = send
        self.addCleanup(release.set)
        pending = asyncio.create_task(self.request(source))
        self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
        return pending, release

    async def test_phone_waiting_for_display_cannot_replace_pc_worker(self):
        # Wake the PC request only once the phone has reached the display lock.
        lock = self.hub.display_lock
        queued = threading.Event()

        class DisplayLock:
            def __enter__(self):
                if not lock.acquire(blocking=False):
                    queued.set()
                    if not lock.acquire(timeout=5):
                        raise TimeoutError("Display lock was not released")

            def __exit__(self, *args):
                lock.release()

        self.hub.display_lock = DisplayLock()
        pc, release = await self.pending_ack("camera")
        phone = asyncio.create_task(self.request("remote"))
        try:
            self.assertTrue(await asyncio.to_thread(queued.wait, 2))
        finally:
            release.set()
        pc_reply, phone_reply = await asyncio.gather(pc, phone)
        self.assert_rejected(phone_reply)
        self.assert_active(pc_reply, "camera")
        self.assertTrue(self.hub.thread.is_alive())
        self.assertEqual((await self.request("camera", False))[0], 200)
        self.assertFalse(self.hub.thread.is_alive())
        self.assert_active(await self.request("remote"), "remote")

    async def test_full_stop_cancels_phone_start_waiting_for_ack(self):
        phone, release = await self.pending_ack("remote")
        try:
            self.assertEqual((await self.request("camera", False))[0], 200)
        finally:
            release.set()
        self.assert_rejected(await phone)
        self.assertFalse(self.hub.started)
        self.assertIsNone(self.hub.active_session_id)
        self.assert_active(await self.request("remote"), "remote")

    async def test_delayed_pc_stop_cannot_interrupt_a_replacement(self):
        old = await self.request("camera")
        self.assert_active(old, "camera")
        sid = old[1]["session_id"]
        pending, release = asyncio.Event(), asyncio.Event()
        dispatch = asyncio.to_thread

        async def delay_stop(fn, *args, **kwargs):
            if fn == self.hub.stop:
                pending.set()
                await asyncio.wait_for(release.wait(), 5)
            return await dispatch(fn, *args, **kwargs)

        with patch.object(asyncio, "to_thread", delay_stop):
            stop = asyncio.create_task(self.request("camera", False, sid))
            try:
                await asyncio.wait_for(pending.wait(), 2)
                replacement = await self.request("camera", mode="fingertip")
                self.assert_active(replacement, "camera")
            finally:
                release.set()
            status, reply = await stop
        self.assertEqual(status, 200)
        self.assertTrue(reply["running"])
        self.assert_active(replacement, "camera")
        self.assertTrue(self.hub.thread.is_alive())

        new_sid = replacement[1]["session_id"]
        status, reply = await self.request("camera", False, new_sid)
        self.assertEqual(status, 200)
        self.assertFalse(reply["running"])
        self.assertFalse(self.hub.thread.is_alive())
        phone = await self.request("remote")
        await self.request("camera", False, new_sid)
        self.assert_active(phone, "remote")

    async def test_stale_phone_stop_preserves_new_camera(self):
        phone = await self.request("remote")
        self.assert_active(phone, "remote")
        pc = await self.request("camera")
        self.assert_active(pc, "camera")
        status, _ = await self.request("remote", False, phone[1]["session_id"])
        self.assertIn(status, (200, 400, 409))
        self.assert_active(pc, "camera")
        self.assertTrue(self.hub.thread.is_alive())

    async def test_camera_index_cannot_redirect_an_existing_phone_session(self):
        phone = await self.request("remote")
        self.assert_active(phone, "remote")
        for alias in ("remote", -1, "phone"):
            with self.subTest(camera=alias):
                self.assert_rejected(await self.request("camera", camera=alias))
                self.assert_active(phone, "remote")

    async def test_delayed_start_cannot_claim_another_session(self):
        for first in ("remote", "camera"):
            with self.subTest(first=first):
                # Pause after publication but before the API can issue a token.
                published, resume = asyncio.Event(), asyncio.Event()
                dispatch = asyncio.to_thread

                async def delayed(fn, *args, **kwargs):
                    result = await dispatch(fn, *args, **kwargs)
                    if fn in (self.hub.start, self.hub.start_remote) and not published.is_set():
                        published.set()
                        await asyncio.wait_for(resume.wait(), 5)
                    return result

                with patch.object(asyncio, "to_thread", delayed):
                    old = asyncio.create_task(self.request(first))
                    try:
                        await asyncio.wait_for(published.wait(), 2)
                        old_sid = self.hub.active_session_id
                        new = await self.request("camera")
                        self.assert_active(new, "camera")
                        self.assertNotEqual(new[1]["session_id"], old_sid)
                    finally:
                        resume.set()
                    reply = await old
                if reply[0] == 200:
                    self.assertEqual(reply[1]["source"], first)
                    self.assertEqual(reply[1]["session_id"], old_sid)
                    self.assertNotEqual(reply[1].get("vision_token"), new[1]["vision_token"])
                else:
                    self.assert_rejected(reply)
                self.assert_active(new, "camera")
                self.assertEqual((await self.request("camera", False))[0], 200)
