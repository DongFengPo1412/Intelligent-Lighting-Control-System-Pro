"""Offline preview boundaries. All device and network probes are substitutes."""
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
