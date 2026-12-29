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
        self.hub._capture = self.capture
        self.addCleanup(self.hub.stop)

    def capture(self, camera=None, admit=None):
        if admit is None or admit():
            self.hub.stop_event.wait(10)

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

    async def test_ending_pc_stream_is_not_reused_during_model_or_camera_cleanup(self):
        from contextlib import nullcontext
        for stage in ("model", "camera", "frame"):
            with self.subTest(stage=stage):
                hub = self.hub
                hub._capture = MultimodalHub._capture.__get__(hub)
                fail, closing, finish = threading.Event(), threading.Event(), threading.Event()
                page = {"model": "a", "camera": "b", "frame": "c"}[stage] * 32
                released = []

                def block(where):
                    if stage == where:
                        closing.set()
                        if not finish.wait(4):
                            raise TimeoutError("cleanup barrier")

                class Camera:
                    def isOpened(self):
                        return True

                    def read(self):
                        fail.wait(4)
                        return False, None

                    def release(self):
                        released.append(True)
                        block("camera")

                class Model:
                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        block("model")

                face = hub._record_face

                def clear(*args, **kwargs):
                    if threading.current_thread() is hub.thread and not hub.started:
                        block("frame")
                    return face(*args, **kwargs)

                cv = SimpleNamespace(CAP_DSHOW=1, VideoCapture=lambda *a: Camera())
                mp = SimpleNamespace(solutions=SimpleNamespace(
                    hands=SimpleNamespace(Hands=lambda **k: nullcontext()),
                    face_mesh=SimpleNamespace(FaceMesh=lambda **k: Model())))
                with patch.dict(sys.modules, {"cv2": cv, "mediapipe": mp}), patch.object(hub, "_record_face", clear):
                    try:
                        first = await self.request("camera", mode="pet", pc_page=page, pc_order=1)
                        self.assert_active(first, "camera")
                        worker = hub.thread
                        fail.set()
                        self.assertTrue(await asyncio.to_thread(closing.wait, 2))
                        self.assertFalse(hub.status()["running"])
                        for order, switch in ((2, False), (3, True)):
                            self.assert_rejected(await self.request("camera", mode="fingertip",
                                pc_page=page, pc_order=order, pc_switch=switch))
                            self.assertIs(hub.thread, worker)
                            self.assertEqual(hub.active_session_id, first[1]["session_id"])
                    finally:
                        fail.set()
                        finish.set()
                        if hub.thread:
                            await asyncio.to_thread(hub.thread.join, 2)
                self.assertEqual(released, [True])
                self.assertFalse(worker.is_alive())
                hub._capture = self.capture
                self.assert_active(await self.request("camera", mode="pet", pc_page=page, pc_order=4), "camera")
                self.assertIsNot(hub.thread, worker)
                self.assertIsNone(hub.error)
                await asyncio.to_thread(hub.stop)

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

    def _make_fake_mp_and_jpeg(self):
        import cv2
        import numpy as np

        closed = {"hands": 0, "face": 0}
        lm_list = [SimpleNamespace(x=0.5, y=0.5, z=0.0) for _ in range(21)]

        class FakeHands:
            def process(self, _rgb):
                return SimpleNamespace(multi_hand_landmarks=[SimpleNamespace(landmark=lm_list)])

            def close(self):
                closed["hands"] += 1

        class FakeFace:
            def process(self, _rgb):
                return SimpleNamespace(multi_face_landmarks=None)

            def close(self):
                closed["face"] += 1

        fake_mp = SimpleNamespace(
            hands=SimpleNamespace(Hands=lambda **kw: FakeHands(), HAND_CONNECTIONS=[]),
            face_mesh=SimpleNamespace(FaceMesh=lambda **kw: FakeFace()),
            drawing_utils=SimpleNamespace(draw_landmarks=lambda *a, **k: None),
        )
        ok, buf = cv2.imencode(".jpg", np.zeros((32, 32, 3), dtype=np.uint8))
        self.assertTrue(ok)
        return fake_mp, buf.tobytes(), closed

    async def test_failed_pc_takeover_preserves_confirmed_remote_session(self):
        fake_mp, jpeg, closed = self._make_fake_mp_and_jpeg()
        ctrl = self.api.controller
        ctrl.mode = 1
        ctrl.track = lambda *a, **k: True
        ctrl.hand = lambda *a, **k: True
        ctrl.pet_context = lambda *a, **k: True
        ack_state = {"ok": True}

        def send_json(payload):
            if not ack_state["ok"]:
                return False
            if payload.get("cmd") == "mode":
                ctrl.mode = payload.get("val")
            return True

        ctrl.send_json = send_json

        with patch.dict(sys.modules, {"mediapipe": SimpleNamespace(solutions=fake_mp)}):
            phone = await self.request("remote", mode="fingertip")
            self.assert_active(phone, "remote")
            phone_sid = phone[1]["session_id"]
            phone_token = phone[1]["vision_token"]

            first_obs = await asyncio.to_thread(self.hub.process_remote_frame, jpeg, session_id=phone_sid)
            self.assertFalse(first_obs.get("dropped"))
            self.assertFalse(first_obs.get("stale"))
            self.assertIsNotNone(self.hub._remote_mp_handle)
            self.assertFalse(self.hub.status()["awaiting_first_frame"])
            self.assertTrue(self.hub.status()["device_command_acknowledged"])

            # 1. Missing gaze calibration -> 400, remote session preserved
            ctrl.mode = 19
            self.hub.features.gaze.coefficients = None
            status, body = await self.request("camera", mode="gaze_game")
            self.assertEqual(status, 400)
            self.assertIn("校准", body.get("error", ""))
            self.assert_active(phone, "remote")

            # 2. Incompatible gaze calibration (bound to remote, not camera) -> 400, remote session preserved
            samples = [
                [0.2, 0.2, 0.1, 0.1],
                [0.8, 0.2, 0.9, 0.1],
                [0.2, 0.8, 0.1, 0.9],
                [0.8, 0.8, 0.9, 0.9],
                [0.5, 0.5, 0.5, 0.5],
            ]
            remote_profile = self.hub.current_calibration_profile(source="remote", rotation=0, mirrored=True)
            self.hub.features.gaze.fit(samples, profile=remote_profile)
            self.hub.calibration_invalidated_reason = None
            status, body = await self.request("camera", mode="gaze_game")
            self.assertEqual(status, 400)
            self.assert_active(phone, "remote")
            self.assertIsNone(self.hub.calibration_invalidated_reason)
            self.assertTrue(self.hub.status()["calibration_valid"])

            # 3. Unsupported game for gesture_game -> 400, remote session preserved
            ctrl.mode = 1
            status, body = await self.request("camera", mode="gesture_game")
            self.assertEqual(status, 400)
            self.assertIn("街机菜单", body.get("error", ""))
            self.assert_active(phone, "remote")

            # 4. Unacknowledged board mode switch -> 503, remote session & ack state preserved
            ack_state["ok"] = False
            status, body = await self.request("camera", mode="sandbox")
            self.assertEqual(status, 503)
            self.assert_active(phone, "remote")
            self.assertTrue(self.hub.status()["device_command_acknowledged"])
            self.assertEqual(closed, {"hands": 0, "face": 0})
            ack_state["ok"] = True

            # 5. Invalid camera index in outer handler -> 400, remote session preserved
            for bad_cam in (-1, 99, "remote"):
                status, _ = await self.request("camera", mode="pet", camera=bad_cam)
                self.assertEqual(status, 400)
                self.assert_active(phone, "remote")

            # Remote session continues accepting frames after all rejected takeovers
            next_obs = await asyncio.to_thread(self.hub.process_remote_frame, jpeg, session_id=phone_sid)
            self.assertFalse(next_obs.get("dropped"))
            self.assertFalse(next_obs.get("stale"))
            self.assertFalse(self.policy._vision_caps[phone_token]["revoked"])

            # 6. Legitimate explicit PC takeover succeeds, closes remote handle, revokes old token, rejects late frames
            pc = await self.request("camera", mode="pet", camera=0)
            self.assert_active(pc, "camera")
            self.assertEqual(closed, {"hands": 1, "face": 1})
            self.assertTrue(self.policy._vision_caps[phone_token]["revoked"])
            with self.assertRaisesRegex(RuntimeError, "Local camera is active"):
                await asyncio.to_thread(self.hub.process_remote_frame, jpeg, session_id=phone_sid)

    async def test_explicit_stop_wins_over_pc_takeover_waiting_for_board_ack(self):
        phone = await self.request("remote")
        self.assert_active(phone, "remote")
        phone_sid = phone[1]["session_id"]

        pc, release = await self.pending_ack("camera")
        try:
            self.assertEqual((await self.request("camera", False))[0], 200)
        finally:
            release.set()

        self.assert_rejected(await pc)
        self.assertFalse(self.hub.started)
        self.assertEqual(self.hub.source, "none")
        self.assertIsNone(self.hub.active_session_id)
        self.assertFalse(self.hub.thread and self.hub.thread.is_alive())
        self.assertTrue(self.policy._vision_caps[phone[1]["vision_token"]]["revoked"])
        with self.assertRaises(RuntimeError):
            with self.hub.started_session("remote", phone_sid):
                self.fail("Stopped phone session was still current")

    async def test_pending_remote_timer_survives_failed_takeover_and_cancels_on_success(self):
        phone = await self.request("remote", mode="pet")
        self.assert_active(phone, "remote")
        timer = self.hub._first_frame_timer
        self.assertIsNotNone(timer)
        self.assertTrue(self.hub.status()["awaiting_first_frame"])

        self.api.controller.send_json = lambda _: False
        status, _ = await self.request("camera", mode="sandbox")
        self.assertEqual(status, 503)
        self.assert_active(phone, "remote")
        self.assertIs(self.hub._first_frame_timer, timer)
        self.assertTrue(self.hub.status()["awaiting_first_frame"])

        self.api.controller.send_json = lambda _: True
        pc = await self.request("camera", mode="pet")
        self.assert_active(pc, "camera")
        self.assertIsNone(self.hub._first_frame_timer)
        timer.function()
        self.assert_active(pc, "camera")

    async def test_camera_open_and_first_read_fail_before_phone_is_released(self):
        from contextlib import nullcontext
        from unittest.mock import Mock

        phone = await self.request("remote")
        self.hub._capture = MultimodalHub._capture.__get__(self.hub)
        self.api.controller.send_json = Mock(return_value=True)
        for opened in (False, True):
            with self.subTest(opened=opened):
                cap = Mock()
                cap.isOpened.return_value = opened
                cap.read.return_value = (False, None)
                cv = SimpleNamespace(VideoCapture=lambda *_: cap, CAP_DSHOW=1)
                models = SimpleNamespace(
                    hands=SimpleNamespace(Hands=lambda **_: nullcontext()),
                    face_mesh=SimpleNamespace(FaceMesh=lambda **_: nullcontext()),
                )
                with patch.dict(sys.modules, {"cv2": cv, "mediapipe": SimpleNamespace(solutions=models)}):
                    status, body = await self.request("camera", mode="fingertip")
                self.assertEqual(status, 503, body)
                self.assertNotIn("vision_token", body)
                self.assert_active(phone, "remote")
                self.api.controller.send_json.assert_not_called()
                cap.release.assert_called()
                self.assertFalse(self.hub._pending_capture.is_alive())

    async def test_phone_stop_during_camera_open_cancels_takeover(self):
        phone = await self.request("remote")
        opened, release = threading.Event(), threading.Event()

        def capture(camera, admit):
            opened.set()
            release.wait(3)
            if admit():
                self.hub.stop_event.wait(5)

        self.hub._capture = capture
        pending = asyncio.create_task(self.request("camera"))
        try:
            self.assertTrue(await asyncio.to_thread(opened.wait, 2))
            self.assertEqual((await self.request("remote", False, phone[1]["session_id"]))[0], 200)
        finally:
            release.set()
        self.assert_rejected(await pending)
        self.assertFalse(self.hub.started)
        self.assertFalse(self.hub._pending_capture.is_alive())
