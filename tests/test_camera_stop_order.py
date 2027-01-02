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

    async def test_cleanup_still_stops_playback_and_scan_after_camera_error(self):
        from unittest.mock import Mock
        self.api.life_task = None
        self.api.playback = Mock()
        scan = self.api.scan_task = asyncio.create_task(asyncio.sleep(60))
        with patch.object(self.hub, "stop", side_effect=RuntimeError("camera busy")):
            with self.assertRaisesRegex(RuntimeError, "camera busy"):
                await self.api.stop_tasks()
        self.api.playback.stop.assert_called_once_with(False)
        self.assertTrue(scan.cancelled())
        self.assertIsNone(self.api.scan_task)

    async def test_active_library_scan_is_signalled_and_joined(self):
        from unittest.mock import Mock
        started = threading.Event()

        def scan(*, cancelled):
            started.set()
            cancelled.wait(5)

        self.api.library = SimpleNamespace(root="test", scan=scan)
        self.api.playback = Mock()
        self.api.scan_task = None
        with patch.object(self.api, "_life_clock", new=lambda: asyncio.sleep(0)):
            self.api.start()
            self.assertTrue(started.wait(1))
            await self.api.stop_tasks()
        self.assertTrue(self.api._stop_scan.is_set())
        self.assertFalse(self.api._scan_worker.is_alive())

    def test_restart_waits_for_actual_resource_release(self):
        import web_server as server
        import light_controller as controllers

        memory = SimpleNamespace(closed=False)
        controller = object()
        with patch.multiple(server, shutting_down=True, controller=controller,
                            agent=SimpleNamespace(memory=memory)), \
                patch.object(controllers, "_controller_instance", controller):
            with self.assertRaisesRegex(RuntimeError, "active controller"):
                server.create_app(simulate=True)
            self.assertTrue(server.shutting_down)
            controllers.release_light_controller(controller)
            with self.assertRaisesRegex(RuntimeError, "memory store"):
                server.create_app(simulate=True)
            self.assertTrue(server.shutting_down)
            memory.closed = True
            server.check_reinit_allowed()

    def test_calibration_rechecks_capture_at_commit_and_preserves_last_fit(self):
        import tempfile

        hub = self.hub
        hub.start_remote()
        points = [[x, y, x, y] for x in (.1, .5, .9) for y in (.1, .5, .9)]
        changed = [[x, y, y, x] for x, y, _, _ in points]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gaze.json"
            context = hub.status()["calibration_context"]
            hub.calibrate(points, path, expected=context)
            saved, active = path.read_bytes(), hub.features.gaze.to_payload()
            with patch.object(Path, "replace", side_effect=OSError("disk full")):
                with self.assertRaises(RuntimeError):
                    hub.calibrate(changed, path, expected=context)
            self.assertEqual(saved, path.read_bytes())
            self.assertEqual(active, hub.features.gaze.to_payload())

            write = Path.write_text
            def switch_before_commit(file, *args, **kwargs):
                write(file, *args, **kwargs)
                hub.start_remote(rotation=90)

            with patch.object(Path, "write_text", switch_before_commit):
                with self.assertRaises(ValueError):
                    hub.calibrate(changed, path, expected=context)
            self.assertEqual(saved, path.read_bytes())
            self.assertEqual(active, hub.features.gaze.to_payload())
            self.assertEqual(list(path.parent.iterdir()), [path])
            hub.calibrate(changed, path, expected=hub.status()["calibration_context"])
            self.assertNotEqual(saved, path.read_bytes())
            self.assertEqual(hub.features.gaze.profile["rotation"], 90)

    async def test_shutdown_holds_resources_until_all_device_threads_exit(self):
        import web_server as server
        from unittest.mock import Mock
        import os

        for kind in ("vision", "music", "barge", "handoff"):
            with self.subTest(kind=kind):
                release = threading.Event()
                worker = threading.Thread(target=release.wait, args=(8,), daemon=True)
                controller, memory = Mock(), Mock(closed=False)
                memory.close.side_effect = lambda: setattr(memory, "closed", True)
                listener = SimpleNamespace(stop=lambda _: kind != "barge",
                                           has_live_threads=lambda: kind == "barge",
                                           _barge_thread=worker if kind == "barge" else None)
                api = object.__new__(ProApi)
                api.agent = SimpleNamespace(memory=memory)
                api.vision, api.music, api.playback = Mock(), Mock(), Mock()
                api.life_task = api.scan_task = None
                if kind == "handoff":
                    api.vision._pending_capture = worker
                elif kind != "barge":
                    getattr(api, kind).thread = worker
                state = {"retained_resources": {}}
                app = {"cleanup_state": state, "warmup_state": {"abort_event": threading.Event(), "thread": None}}
                with patch.multiple(server, listener=listener, pro_api=api, agent=api.agent,
                                    controller=controller, shutting_down=False), \
                        patch.object(server, "release_light_controller"), \
                        patch.dict(os.environ, KURISU_DEFERRED_CLEANUP_TIMEOUT="0.03"):
                    worker.start()
                    try:
                        await server.on_cleanup(app)
                        await asyncio.to_thread(state["deferred_cleanup_thread"].join, 1)
                        self.assertFalse(state["exit_complete"])
                        memory.close.assert_not_called()
                        controller.close.assert_not_called()
                        with self.assertRaises(RuntimeError):
                            server.check_reinit_allowed()
                    finally:
                        release.set()
                        worker.join(1)
                        if "late_cleanup_thread" in state:
                            state["late_cleanup_thread"].join(1)
                    self.assertTrue(state["exit_complete"])
                    memory.close.assert_called_once()
                    controller.close.assert_called_once()
