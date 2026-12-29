"""Offline preview boundaries. All device and network probes are substitutes."""
import asyncio
import threading
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1] / "pc-agent-vision"
sys.path.insert(0, str(ROOT))
import advanced_api
import arcade_runner
import web_server


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_does_not_probe_devices_or_start_conversation_services(self):
        for env in ("0", "1"):
            with self.subTest(env=env), patch.dict(os.environ, KURISU_SIMULATE=env), \
                    patch.object(cv2, "VideoCapture") as camera, \
                    patch("urllib.request.build_opener") as network, \
                    patch("realtime_context.fetch_live_weather") as weather:
                app = web_server.create_app(simulate=env == "0", no_audio=True)
                async with TestClient(TestServer(app)) as client:
                    devices = await client.get("/api/pro/camera/devices")
                    self.assertEqual(await devices.json(), {"devices": [], "simulated": True})
                    camera.assert_not_called()
                    before = web_server.agent.model_status
                    retry = await client.post("/api/retry_warmup")
                    self.assertEqual((await retry.json())["status"], "skipped")
                    self.assertIsNone(app.get("warmup_task"))
                    self.assertEqual(web_server.agent.model_status, before)
                    for message in ("你好", "停止游戏", "打开游戏，算了", "不要启动贪吃蛇",
                                    "贪吃蛇怎么玩，北京天气如何？", "再见", "打开红灯"):
                        reply = await client.post("/api/chat", json={"message": message})
                        self.assertEqual(reply.status, 200)
                    self.assertEqual(web_server.controller.status()["mode"], 1)
                    weather.assert_not_called()
                    network.assert_not_called()

    async def test_arcade_cold_start_and_service_restart(self):
        previous = None
        for endpoint, payload in (
            ("chat", {"message": "我要玩贪吃蛇"}),
            ("mode", {"mode": 19}),
            ("game", {"game": "snake", "action": "start"}),
            ("arcade", {"action": "start"}),
        ):
            with self.subTest(endpoint=endpoint):
                app = web_server.create_app(simulate=True, no_audio=True)
                async with TestClient(TestServer(app)) as client:
                    session = arcade_runner.get_arcade_session(web_server.controller)
                    self.assertIsNot(session, previous)
                    self.assertEqual(session.read_status()["game_status"]["game_id"], 0)
                    self.assertIsNone(session.task)
                    if endpoint == "arcade":
                        await client.post("/api/arcade", json={"action": "select", "game_id": 33})
                    reply = await client.post("/api/" + endpoint, json=payload)
                    self.assertEqual(reply.status, 200)
                    task = session.task
                    self.assertIsNotNone(task)
                    self.assertEqual(session.status["game_id"], 33)
                    self.assertEqual(session.status["state"], 1)
                    start = session.get_frame()["hex"]
                    await client.post("/api/arcade", json={"action": "key", "key": "up", "down": True})
                    for _ in range(60):
                        await asyncio.sleep(0.025)
                        if session.current_cartridge._snake[0][1] < 7:
                            break
                    self.assertLess(session.current_cartridge._snake[0][1], 7)
                    self.assertNotEqual(session.get_frame()["hex"], start)
                    await client.post("/api/mode", json={"mode": 21})
                    self.assertEqual(session.status["game_id"], 41)
                    self.assertIs(session.task, task)
                    self.assertFalse(task.done())
                self.assertTrue(task.done())
                self.assertFalse(session.is_running)
                self.assertIsNone(arcade_runner._session)
                self.assertTrue(app["cleanup_state"]["exit_complete"])
                previous = session

    async def test_arcade_exit_and_readbacks_do_not_restart_simulation(self):
        app = web_server.create_app(simulate=True, no_audio=True)
        async with TestClient(TestServer(app)) as client:
            session = arcade_runner.get_arcade_session(web_server.controller)
            for endpoint in ("arcade", "game"):
                with self.subTest(endpoint=endpoint):
                    await client.post("/api/mode", json={"mode": 21})
                    old = session.task
                    stop = await client.post("/api/" + endpoint, json={"action": "stop", "game": "tetris"})
                    self.assertEqual((await stop.json())["game_status"]["state"], 0)
                    for route in ("arcade", "game"):
                        status = await client.post("/api/" + route, json={"game": "tetris", "action": "status"})
                        self.assertEqual((await status.json())["game_status"]["state"], 0)
                    rejected = await client.post("/api/game", json={"game": "snake", "action": "status"})
                    self.assertEqual(rejected.status, 409)
                    frame = await (await client.get("/api/arcade/frame")).json()
                    self.assertFalse(frame["running"])
                    self.assertEqual(frame["status"]["state"], 0)
                    self.assertTrue(old.done())
                    self.assertIsNone(session.task)
                    await client.post("/api/arcade", json={"action": "start"})
                    self.assertFalse(session.task.done())
                    self.assertIsNone(session._simulator_step(0.05, old))
                    await client.post("/api/arcade", json={"action": "exit"})
            self.assertIsNone(session.task)

    async def test_same_game_reselection_rejects_stale_input_and_pause(self):
        app = web_server.create_app(simulate=True, no_audio=True)
        async with TestClient(TestServer(app)) as client:
            service = (await (await client.get("/api/status")).json())["arcade_service"]
            for gid, mode, title in ((33, 19, "贪吃蛇"), (41, 21, "俄罗斯方块")):
                with self.subTest(gid=gid):
                    await client.post("/api/mode", json={"mode": mode})
                    first = await (await client.get("/api/arcade/frame")).json()
                    old = {k: first["status"][k] for k in ("service_id", "selection", "game_id", "simulated")}
                    self.assertEqual(old["service_id"], service)
                    self.assertEqual(old["game_id"], gid)
                    await client.post("/api/arcade", json={"action": "pause", "expected_game": old})
                    await client.post("/api/chat", json={"message": "我要玩" + title})
                    status = await (await client.post("/api/arcade", json={"action": "status"})).json()
                    current = status["game_status"]
                    self.assertEqual((current["game_id"], current["state"]), (gid, 1))
                    self.assertGreater(current["selection"], old["selection"])
                    for action in ("pause", "heartbeat", "reset", "input", "exit"):
                        reply = await client.post("/api/arcade", json={
                            "expected_game": old, "action": action, "down": 4, "pressed": 4
                        })
                        self.assertEqual(reply.status, 409)
                        self.assertEqual((await reply.json())["error"], "stale_arcade")
                    self.assertEqual(arcade_runner.get_arcade_session().status["state"], 1)
                    fresh = dict(old, selection=current["selection"])
                    reply = await client.post("/api/arcade", json={"action": "pause", "expected_game": fresh})
                    self.assertEqual((await reply.json())["game_status"]["state"], 2)

    async def test_empty_preview_and_commands_from_a_previous_service(self):
        previous = None
        for _ in range(2):
            app = web_server.create_app(simulate=True, no_audio=True)
            async with TestClient(TestServer(app)) as client:
                frame = await (await client.get("/api/arcade/frame")).json()
                self.assertTrue(frame["simulated"] and frame["status"]["simulated"])
                self.assertFalse(frame["running"])
                self.assertEqual(frame["hex"], "")
                self.assertEqual(frame["source"], "simulator")
                service = frame["status"]["service_id"]
                if previous:
                    self.assertNotEqual(previous, service)
                    reply = await client.post("/api/arcade", json={
                        "action": "select", "game_id": 33, "service_id": previous
                    })
                    self.assertEqual(reply.status, 409)
                    self.assertIsNone(arcade_runner.get_arcade_session().task)
                previous = service

    async def test_probe_isolates_failure_and_closes_every_opened_handle(self):
        app = web.Application()
        api = SimpleNamespace(controller=SimpleNamespace(port="test"))
        advanced_api.register(app, lambda: api)
        async with TestClient(TestServer(app)) as client:
            for failure in ("read", "open", "empty", "release"):
                cameras = [Mock() for _ in range(3)]
                for cap in cameras:
                    cap.isOpened.return_value = failure != "empty"
                    cap.read.return_value = (True, object())
                cameras[1].isOpened.return_value = False
                if failure == "read":
                    cameras[0].read.side_effect = RuntimeError("read")
                elif failure == "release":
                    cameras[0].release.side_effect = RuntimeError("release")
                elif failure == "open":
                    cameras[0] = RuntimeError("open")
                with self.subTest(failure=failure), patch.object(cv2, "VideoCapture", side_effect=cameras):
                    response = await client.get("/api/pro/camera/devices")
                    ids = [item["id"] for item in (await response.json())["devices"]]
                    self.assertEqual(ids, {"read": [2], "open": [2], "empty": [], "release": [0, 2]}[failure])
                    for cap in cameras:
                        if isinstance(cap, Mock):
                            cap.release.assert_called_once_with()

    def test_bind_defaults_and_explicit_host(self):
        for env, args, expected in (
            ("0", ["--simulate"], "127.0.0.1"), ("1", [], "127.0.0.1"),
            ("0", [], "0.0.0.0"), ("1", ["--host", "127.0.0.2"], "127.0.0.2"),
        ):
            with self.subTest(env=env, args=args), patch.dict(os.environ, KURISU_SIMULATE=env), \
                    patch.object(sys, "argv", ["web_server.py", *args]), \
                    patch("access_control.load_access_token", return_value="t" * 48), \
                    patch.object(web, "run_app") as start:
                runpy.run_path(str(ROOT / "web_server.py"), run_name="__main__")
                self.assertEqual(start.call_args.kwargs["host"], expected)
                self.assertEqual(start.call_args.args[0]["bind_host"], expected)

    async def test_delayed_web_start_is_rejected_after_confirmed_exit(self):
        app = web_server.create_app(simulate=True, no_audio=True)
        async with TestClient(TestServer(app)) as client:
            for gid in (33, 41):
                for action in ("exit", "stop"):
                    with self.subTest(game=gid, action=action):
                        selected = await client.post("/api/arcade", json={"action": "select", "game_id": gid})
                        old = (await selected.json())["game_status"]
                        stopped = await client.post("/api/arcade", json={"action": action, "expected_game": old})
                        current = (await stopped.json())["game_status"]
                        self.assertGreater(current["selection"], old["selection"])
                        late = await client.post("/api/arcade", json={"action": "start", "expected_game": old})
                        self.assertEqual(late.status, 409)
                        self.assertFalse((await (await client.get("/api/arcade/frame")).json())["running"])
                        fresh = await client.post("/api/arcade", json={"action": "start", "expected_game": current})
                        self.assertEqual((await fresh.json())["game_status"]["state"], 1)

    async def test_chat_and_mode_do_not_start_a_newer_web_selection(self):
        app = web_server.create_app(simulate=True, no_audio=True)
        async with TestClient(TestServer(app)) as client:
            s = arcade_runner.get_arcade_session(web_server.controller)
            select = s.select_game
            for route, data in (("mode", {"mode": 19}), ("chat", {"message": "我要玩贪吃蛇"})):
                with self.subTest(route=route):
                    entered, release = threading.Event(), threading.Event()

                    def delayed(gid, **kwargs):
                        result = select(gid, **kwargs)
                        if gid == 33:
                            entered.set()
                            if not release.wait(5):
                                raise TimeoutError("selection was never released")
                        return result

                    with patch.object(s, "select_game", side_effect=delayed):
                        pending = asyncio.ensure_future(client.post("/api/" + route, json=data))
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                            selected = await client.post("/api/arcade", json={"action": "select", "game_id": 41})
                            self.assertEqual((await selected.json())["game_status"]["state"], 0)
                        finally:
                            release.set()
                        response = await pending
                        body = await response.json()
                    self.assertEqual((s.status["game_id"], s.status["state"]), (41, 0))
                    if route == "mode":
                        self.assertEqual((response.status, body["error"]), (409, "stale_arcade"))
                    else:
                        self.assertIn("对局已切换", body["reply"])

    async def test_explicit_simulation_never_starts_hardware_and_failed_switch_keeps_preview(self):
        from test_arcade_web_api import MockOnlineEsp32Controller

        board = MockOnlineEsp32Controller()
        app = web.Application()
        app.router.add_post("/api/arcade", web_server.handle_arcade)
        s = arcade_runner.bind_web_arcade(board, None)
        self.addAsyncCleanup(arcade_runner.release_web_arcade, s)
        with patch.object(web_server, "controller", board), patch.object(board, "_arbiter", Mock(), create=True):
            async with TestClient(TestServer(app)) as client:
                await client.post("/api/arcade", json={"action": "select", "game_id": 33})
                board.sent_payloads.clear()
                board._arbiter.reset_mock()
                rejected = await client.post("/api/arcade", json={"action": "start", "simulated": True})
                self.assertEqual(rejected.status, 409)
                self.assertEqual(s.start(force_simulation=True)["error"], "simulation_not_selected")
                self.assertFalse(board.sent_payloads)
                board._arbiter.claim_user.assert_not_called()
                normal = await client.post("/api/arcade", json={"action": "start"})
                self.assertFalse((await normal.json())["simulated"])
                self.assertEqual([p["action"] for p in board.sent_payloads], ["start"])
                board.sent_payloads.clear()
                await client.post("/api/arcade", json={"action": "select", "game_id": 41, "simulated": True})
                preview = await client.post("/api/arcade", json={"action": "start", "simulated": True})
                self.assertTrue((await preview.json())["simulated"])
                self.assertFalse(board.sent_payloads)
                task, selected = s.task, s.selection
                self.assertIsNotNone(task)
                for connected in (False, True):
                    board.control_connected = connected
                    with patch.object(board, "command_result", return_value={"status": "error", "error": "nack"}):
                        attempt = await client.post("/api/arcade", json={"action": "select", "game_id": 33})
                    self.assertEqual(attempt.status, 503)
                    self.assertIs(s.task, task)
                    self.assertFalse(task.done())
                    frame = s.get_frame()
                    self.assertTrue(frame["running"] and frame["simulated"])
                    self.assertEqual(frame["status"]["selection"], selected)
                    self.assertEqual((frame["status"]["game_id"], frame["status"]["state"]), (41, 1))
