# -*- coding: utf-8 -*-
"""
test_arcade_web_api.py —— 手机端 Web API / 设备通信协议集成测试
验证点：
1. ESP32 硬件权威模式响应与状态回显 (Hardware Authority)
2. 设备离线 / 指令失败时诚实报错，严禁冒充成功 (Error Transparency)
3. 非法游戏编号严格校验拒绝 (Validation)
4. 本地模拟器模式明确标注 source: "simulator" 与 simulated: True
5. 心跳链路与 HUD 状态同步
"""

import unittest
from concurrent.futures import ThreadPoolExecutor
import threading
from unittest.mock import patch
import json
from arcade_runner import ArcadeSession
from arcade.base_cartridge import (
    STATE_TITLE,
    STATE_PLAYING,
    STATE_PAUSED,
    STATE_GAMEOVER,
    CTRL_ARCADE_AB,
    CTRL_DPAD_4WAY,
)


class MockOnlineEsp32Controller:
    """模拟在线的真实 ESP32-S3 灯板"""
    def __init__(self):
        self.port = "COM9"
        self.control_connected = True
        self.sent_payloads = []
        self.current_gid = 1
        self.current_state = 0
        self.score = 120
        self.high_score = 500

    def command_result(self, payload: dict) -> dict:
        self.sent_payloads.append(payload)
        cmd = payload.get("cmd", "")
        action = payload.get("action", "")

        if cmd == "frame":
            return {
                "status": "ok",
                "pixels": "ff0000" * 256,
                "frame_id": 42,
                "frame_source": "hardware_pwm"
            }

        if cmd == "arcade":
            if action == "select":
                gid = payload.get("game_id", 0)
                if gid not in (1, 33, 41):
                    return {"status": "error", "error": "invalid_game_id"}
                self.current_gid = gid
                self.current_state = 0
                return {
                    "status": "ok",
                    "arcade": {
                        "active": True,
                        "game_id": gid,
                        "name": "超级马里奥" if gid == 1 else ("经典贪吃蛇" if gid == 33 else "俄罗斯方块"),
                        "state": 0,
                        "score": 0,
                        "high_score": self.high_score,
                        "lives": 3,
                        "control_type": CTRL_DPAD_4WAY if gid == 33 else CTRL_ARCADE_AB
                    }
                }
            elif action == "start":
                self.current_state = 1
            elif action == "pause":
                self.current_state = 2
            elif action == "resume":
                self.current_state = 1
            elif action == "reset":
                self.current_state = 0
            elif action == "exit":
                self.current_state = self.current_gid = 0

            return {
                "status": "ok",
                "arcade": {
                    "active": bool(self.current_gid),
                    "game_id": self.current_gid,
                    "state": self.current_state,
                    "score": self.score,
                    "high_score": self.high_score,
                    "lives": 3,
                    "control_type": CTRL_DPAD_4WAY if self.current_gid == 33 else CTRL_ARCADE_AB
                }
            }
        return {"status": "ok"}


class MockOfflineController:
    """模拟已断开的设备"""
    def __init__(self):
        self.port = "COM9"
        self.control_connected = False

    def command_result(self, payload: dict) -> dict:
        return {"status": "error", "error": "device_offline"}


class TestArcadeWebApi(unittest.TestCase):
    def test_legacy_key_failure_clears_held_and_edge_bits(self):
        for offline in (True, False):
            for key, mask in [('a', 16), ('right', 2)]:
                board = MockOnlineEsp32Controller()
                session = ArcadeSession(board)
                session.select_game(1)
                session.start()
                board.control_connected = not offline
                with patch.object(board, 'command_result', return_value={'status': 'error'}):
                    self.assertEqual(session.key('right', True)['status'], 'error')
                self.assertEqual((session.keys_down, session.keys_pressed), (0, 0))
                board.control_connected = True
                self.assertEqual(session.key(key, True)['status'], 'ok')
                event = board.sent_payloads[-1]
                self.assertEqual((event['down'], event['pressed']), (mask, mask))

    def test_hardware_selection_stops_incompatible_vision_after_manual_hold(self):
        from multimodal_hub import MultimodalHub

        controller = MockOnlineEsp32Controller()
        controller.pet_context = lambda *args: True
        controller.track = lambda *args: True

        def send(payload):
            if payload.get("cmd") == "mode":
                controller.mode = payload["val"]
            return True

        controller.send_json = send
        session = ArcadeSession(controller)
        hub = MultimodalHub(controller)
        hub.arbiter.clock = lambda: 100
        hub.start_remote("fingertip")
        self.assertEqual(session.select_game(33, force_simulation=True)["status"], "ok")
        self.assertTrue(hub.automatic_enabled)
        self.assertEqual(session.select_game(33)["status"], "ok")
        controller.mode = 32
        self.assertEqual(session.start()["status"], "ok")
        self.assertEqual(session.heartbeat()["status"], "ok")
        hub.arbiter.clock = lambda: 116
        self.assertTrue(hub.arbiter.allows_automatic())
        hub.process({"hand": {"x": 0.1, "y": 0.5}}, now=116)
        self.assertEqual(controller.mode, 32)
        self.assertFalse(hub.automatic_enabled)


    def test_cartridge_state_does_not_hide_the_actual_display_mode(self):
        device = MockOnlineEsp32Controller()
        command_result = device.command_result
        session = ArcadeSession(controller=device)
        session.select_game(33)
        session.start()
        session.pause()
        # A loaded cartridge survives a timer. Its state alone cannot prove
        # what is actually being rendered, even after a successful control.
        device.command_result = lambda command: dict(command_result(command), mode=25)
        for command in (session.resume, session.heartbeat, session.get_frame):
            with self.subTest(command=command.__name__):
                self.assertEqual(command()["mode"], 25)

    def test_01_hardware_authority_mode(self):
        ctrl = MockOnlineEsp32Controller()
        session = ArcadeSession(controller=ctrl)

        # 1. 硬件模式选卡
        res = session.select_game(1)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source"], "esp32_hardware")
        self.assertFalse(res["simulated"])
        self.assertEqual(session.status["game_id"], 1)

        # 2. 验证得分与高分来自 ESP32 回包而非本地自编
        self.assertEqual(session.status["high_score"], 500)

        # 3. 硬件生命周期
        start_res = session.start()
        self.assertEqual(start_res["status"], "ok")
        self.assertEqual(start_res["source"], "esp32_hardware")
        self.assertEqual(session.status["state"], STATE_PLAYING)

    def test_02_invalid_game_id_rejection(self):
        ctrl = MockOnlineEsp32Controller()
        session = ArcadeSession(controller=ctrl)

        res = session.select_game(999)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"], "invalid_game_id")

    def test_03_device_offline_no_fake_success(self):
        ctrl = MockOfflineController()
        session = ArcadeSession(controller=ctrl)

        # 在硬件离线时，非模拟模式下严禁冒充成功
        res = session.select_game(1, force_simulation=False)
        self.assertEqual(res["status"], "error")

    def test_04_explicit_simulator_mode_clear_tag(self):
        ctrl = MockOfflineController()
        session = ArcadeSession(controller=ctrl)

        # 显式申请模拟模式
        res = session.select_game(33, force_simulation=True)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source"], "simulator")
        self.assertTrue(res["simulated"])
        self.assertTrue(session.status["simulated"])

    def test_05_frame_source_distinction(self):
        ctrl = MockOnlineEsp32Controller()
        session = ArcadeSession(controller=ctrl)
        session.select_game(1)

        frame_res = session.get_frame()
        self.assertEqual(frame_res["source"], "hardware_pwm")
        self.assertFalse(frame_res["simulated"])
        self.assertEqual(len(frame_res["hex"]), 768 * 2)


class RoundConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.board = MockOnlineEsp32Controller()
        self.session = ArcadeSession(self.board)

    def test_successful_exit_retires_selection_once_on_each_source(self):
        for simulated in (False, True):
            with self.subTest(simulated=simulated):
                s = self.session
                receipt = s.select_game(33, force_simulation=simulated)["game_status"]
                self.assertEqual(s.start()["status"], "ok")
                self.assertEqual(s.stop()["status"], "ok")
                generation = s.selection
                self.assertGreater(generation, receipt["selection"])
                self.assertFalse(s.is_running)
                self.assertEqual(s.stop()["status"], "ok")
                self.assertEqual(s.selection, generation)
                sent = len(self.board.sent_payloads)
                for operation in (s.start, s.pause, s.reset, s.stop):
                    self.assertEqual(s.web_control(receipt, operation)["error"], "stale_arcade")
                self.assertEqual(len(self.board.sent_payloads), sent)
                self.assertFalse(s.is_running)
                if simulated:
                    self.assertEqual(s.web_control(s.status, s.start)["status"], "ok")
                    self.assertTrue(s.is_running)

    def test_reselection_or_exit_between_select_and_start_never_controls_new_game(self):
        from light_controller import LightController

        for target in (33, 41, None):
            with self.subTest(target=target):
                s = self.session
                select = s.select_game

                def interleave(gid):
                    receipt = select(gid)
                    if target is None:
                        s.stop()
                    else:
                        select(target)
                    return receipt

                self.board.sent_payloads.clear()
                with patch("arcade_runner.get_arcade_session", return_value=s), \
                        patch.object(s, "select_game", side_effect=interleave):
                    result = LightController.start_arcade(self.board, 33)
                self.assertEqual(result["error"], "stale_arcade")
                self.assertNotIn("start", [p.get("action") for p in self.board.sent_payloads])
                self.assertEqual(s.status["game_id"], target or 0)
                self.assertEqual(s.status["state"], STATE_TITLE)

    def test_unconfirmed_exit_preserves_last_ack_until_new_status(self):
        s = self.session
        s.select_game(33)
        s.start()
        original = s.status
        for reply in ({"status": "error", "error": "nack"},
                      {"status": "ok", "arcade": {"active": True, "game_id": 33, "state": 1}}):
            with patch.object(self.board, "command_result", return_value=reply):
                self.assertEqual(s.stop()["status"], "error")
            self.assertIs(s.status, original)
            self.assertTrue(s.get_frame()["running"])
        self.board.control_connected = False
        self.assertEqual(s.stop()["error"], "device_offline")
        self.board.control_connected = True
        self.assertTrue(s.get_frame()["running"])
        self.board.current_gid = self.board.current_state = 0
        self.assertEqual(s.read_status()["game_status"]["game_id"], 0)
        self.assertFalse(s.get_frame()["running"])
        self.board.current_gid = 41
        self.board.current_state = STATE_PAUSED
        self.assertEqual(s.read_status()["game_status"]["state"], STATE_PAUSED)
        self.assertTrue(s.get_frame()["running"])

    def test_late_frame_requires_the_original_selection_even_for_same_game(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            for change in ("same", "other", "exit", "none", "close"):
                with self.subTest(change=change):
                    s = self.session
                    s.select_game(33)
                    s.start()
                    entered, release = threading.Event(), threading.Event()
                    send = self.board.command_result

                    def delay_frame(payload):
                        response = send(payload)
                        if payload["cmd"] == "frame":
                            entered.set()
                            if not release.wait(3):
                                raise TimeoutError("control held the lock while waiting for pixels")
                        return response

                    with patch.object(self.board, "command_result", side_effect=delay_frame):
                        future = pool.submit(s.get_frame)
                        try:
                            self.assertTrue(entered.wait(2))
                            if change in ("same", "other"):
                                s.select_game(33 if change == "same" else 41)
                            elif change == "exit":
                                s.stop()
                            elif change == "close":
                                s._close()
                        finally:
                            release.set()
                        frame = future.result(3)
                    if change == "none":
                        self.assertEqual(frame["hex"], "ff0000" * 256)
                    else:
                        self.assertEqual((frame["error"], frame["hex"]), ("stale_frame", ""))


if __name__ == "__main__":
    unittest.main()
