"""Unit tests for Group 2: Multimodal Hub Arbiter Priority, Session Lifecycles, and Voice Arcade."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure repo packages can be imported
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "pc-agent-vision"))

from arcade_catalog import resolve_arcade_game, find_arcade_games
from multimodal_hub import ControlArbiter, MultimodalHub
from semantic_control import exact_plan, to_wire, from_wire, validate_plan, describe_action
from light_tools import execute_tool, LIGHT_TOOL_DEFINITIONS


class TestVisionSessionAndArbiter(unittest.TestCase):
    """Issue 3: Remote frames must respect user manual priority, lifecycle sessions, and reject late frames."""

    def test_remote_frame_does_not_clear_manual_hold(self):
        controller = MagicMock()
        controller.send_json.return_value = True
        controller.mode = 2  # e.g., manual Blue light
        hub = MultimodalHub(controller)

        # Establish remote session
        sid = hub.start_remote(mode="fingertip")

        # User claims manual priority for 15 seconds
        fake_time = 1000.0
        hub.arbiter.clock = lambda: fake_time
        hub.arbiter.claim_user(15)

        self.assertFalse(hub.arbiter.allows_automatic(), "User manual priority should be active")
        self.assertEqual(hub.arbiter.until, 1015.0)

        # Create a small valid JPEG for process_remote_frame
        import cv2
        import numpy as np
        img = np.zeros((40, 40, 3), dtype=np.uint8)
        _, enc = cv2.imencode(".jpg", img)
        raw_jpeg = enc.tobytes()

        sent_commands = []
        controller.send_json.side_effect = lambda payload: sent_commands.append(payload) or True

        self.assertTrue(hub.status()["awaiting_first_frame"])
        hub.process_remote_frame(raw_jpeg, mode="fingertip", session_id=sid)
        self.assertFalse(hub.status()["awaiting_first_frame"])
        self.assertFalse(hub.stop_remote(sid, pending_only=True))

        # Mode tracking attribute is updated
        self.assertEqual(hub.mode, "fingertip")

        # Manual hold must NOT be cleared
        self.assertEqual(hub.arbiter.until, 1015.0, "arbiter.until must not be reset to 0 by remote frame")
        self.assertFalse(hub.arbiter.allows_automatic(), "Automatic control must remain disallowed")

        # Hardware mode must NOT have been switched to fingertip (26) during user hold
        mode_switches = [c for c in sent_commands if c.get("cmd") == "mode"]
        self.assertEqual(len(mode_switches), 0, "Hardware mode must not be preempted by remote frame")

    def test_stop_rejects_late_frames_and_does_not_reactivate(self):
        """Calling stop() must revoke the session; late frames must raise and not resurrect started."""
        controller = MagicMock()
        controller.send_json.return_value = True
        hub = MultimodalHub(controller)

        # Start a remote session
        sid = hub.start_remote(mode="pet")
        self.assertTrue(hub.started)
        self.assertEqual(hub.source, "remote")

        import cv2
        import numpy as np
        img = np.zeros((40, 40, 3), dtype=np.uint8)
        _, enc = cv2.imencode(".jpg", img)
        raw_jpeg = enc.tobytes()

        # Stop the session
        hub.stop()
        self.assertFalse(hub.started, "Hub must not be started after stop()")
        self.assertEqual(hub.source, "none")
        self.assertIsNone(hub.active_session_id)

        # Submitting late frame after stop() must be rejected
        with self.assertRaises(RuntimeError) as ctx:
            hub.process_remote_frame(raw_jpeg, mode="fingertip", session_id=sid)
        self.assertIn("stopped", str(ctx.exception).lower())

        # started must REMAINS False, mode must NOT become fingertip
        self.assertFalse(hub.started, "Hub must remain stopped after late frame rejection")
        self.assertEqual(hub.mode, "pet", "Mode must not be overwritten by late frame")

    def test_stale_session_id_rejected(self):
        """Frames with mismatched or stale session IDs must be rejected."""
        controller = MagicMock()
        hub = MultimodalHub(controller)

        # Session 1
        sid1 = hub.start_remote(mode="pet")
        hub.stop()

        # Session 2
        sid2 = hub.start_remote(mode="pet")
        self.assertNotEqual(sid1, sid2)

        import cv2
        import numpy as np
        img = np.zeros((40, 40, 3), dtype=np.uint8)
        _, enc = cv2.imencode(".jpg", img)
        raw_jpeg = enc.tobytes()

        # Frame with old sid1 must be rejected
        with self.assertRaises(RuntimeError) as ctx:
            hub.process_remote_frame(raw_jpeg, mode="pet", session_id=sid1)
        self.assertIn("session", str(ctx.exception).lower())

    def test_local_camera_rejects_remote_frames(self):
        """When local PC camera is active, remote frames must be rejected."""
        controller = MagicMock()
        controller.send_json.return_value = True
        hub = MultimodalHub(controller)
        hub.source = "camera"
        hub.started = True

        import cv2
        import numpy as np
        img = np.zeros((40, 40, 3), dtype=np.uint8)
        _, enc = cv2.imencode(".jpg", img)
        raw_jpeg = enc.tobytes()

        with self.assertRaises(RuntimeError) as ctx:
            hub.process_remote_frame(raw_jpeg, mode="fingertip")
        self.assertIn("local camera", str(ctx.exception).lower())

    def test_missing_session_id_rejected(self):
        """Frames without session_id must be rejected when remote session is active."""
        controller = MagicMock()
        controller.send_json.return_value = True
        hub = MultimodalHub(controller)
        sid = hub.start_remote(mode="fingertip")

        import cv2
        import numpy as np
        img = np.zeros((40, 40, 3), dtype=np.uint8)
        _, enc = cv2.imencode(".jpg", img)
        raw_jpeg = enc.tobytes()

        # None session_id -> rejected
        with self.assertRaises(RuntimeError) as ctx:
            hub.process_remote_frame(raw_jpeg, mode="fingertip", session_id=None)
        self.assertIn("missing", str(ctx.exception).lower())

        # Empty session_id -> rejected
        with self.assertRaises(RuntimeError) as ctx:
            hub.process_remote_frame(raw_jpeg, mode="fingertip", session_id="")
        self.assertIn("missing", str(ctx.exception).lower())


class TestArcadeVoiceResolution(unittest.TestCase):
    """Issue 4: Voice resolution covering canonical 100 cartridges and aliases."""

    def test_resolve_arcade_game(self):
        self.assertEqual(resolve_arcade_game("mario"), (1, "超级马里奥"))
        self.assertEqual(resolve_arcade_game("超级马里奥"), (1, "超级马里奥"))
        self.assertEqual(resolve_arcade_game("#001"), (1, "超级马里奥"))
        self.assertEqual(resolve_arcade_game(1), (1, "超级马里奥"))
        self.assertEqual(resolve_arcade_game("1"), (1, "超级马里奥"))

        self.assertEqual(resolve_arcade_game("snake"), (33, "贪吃蛇"))
        self.assertEqual(resolve_arcade_game("贪吃蛇"), (33, "贪吃蛇"))
        self.assertEqual(resolve_arcade_game(33), (33, "贪吃蛇"))

        self.assertEqual(resolve_arcade_game("tetris"), (41, "俄罗斯方块"))
        self.assertEqual(resolve_arcade_game("俄罗斯方块"), (41, "俄罗斯方块"))
        self.assertEqual(resolve_arcade_game(41), (41, "俄罗斯方块"))

        self.assertEqual(resolve_arcade_game("pong"), (20, "双人乒乓"))
        self.assertEqual(resolve_arcade_game("双人乒乓"), (20, "双人乒乓"))

        self.assertEqual(resolve_arcade_game("breakout"), (21, "经典打砖块"))
        self.assertEqual(resolve_arcade_game("打砖块"), (21, "经典打砖块"))

        self.assertEqual(resolve_arcade_game("赛车")[0], 74)
        self.assertEqual(resolve_arcade_game("切水果")[0], 92)
        self.assertEqual(resolve_arcade_game("青蛙过河")[0], 97)

        # Reserved lighting words must never resolve as arcade games
        self.assertIsNone(resolve_arcade_game("红灯"))
        self.assertIsNone(resolve_arcade_game("绿灯"))
        self.assertIsNone(resolve_arcade_game("蓝灯"))
        self.assertIsNone(resolve_arcade_game("呼吸极光"))
        self.assertIsNone(resolve_arcade_game("invalid_game_name_xyz"))
        self.assertIsNone(resolve_arcade_game(999))


class TestSemanticGamePlan(unittest.TestCase):
    """Issue 4: Fast-path semantic planning with Codex regression fixes."""

    def test_codex_four_regressions(self):
        """The 4 specific false-positive regressions reported by Codex."""
        # 1. "切换到红灯" must switch to Red Light (mode 1), NOT game #018
        p1 = exact_plan("切换到红灯")
        self.assertEqual(p1, {"kind": "control", "actions": [{"tool": "set_light_mode", "value": 1}]})

        # 2. "马里奥是什么" is a knowledge question, must NOT start #001
        p2 = exact_plan("马里奥是什么")
        self.assertEqual(p2, {"kind": "chat", "actions": []})

        # 3. "我不想玩马里奥了" is a negation, must NOT start #001
        p3 = exact_plan("我不想玩马里奥了")
        self.assertEqual(p3, {"kind": "chat", "actions": []})

        # 4. "马里奥还是贪吃蛇" mentions multiple games, must ask for clarification
        p4 = exact_plan("马里奥还是贪吃蛇")
        self.assertEqual(p4, {"kind": "clarify", "actions": []})

    def test_codex_latest_regressions(self):
        """The 3 new regressions identified by Codex: questions, exclusions, and conditional hesitations."""
        # 1. "打开打砖块吗" -> question/chat, NOT game 21
        self.assertEqual(exact_plan("打开打砖块吗"), {"kind": "chat", "actions": []})
        self.assertEqual(exact_plan("启动打砖块吗？"), {"kind": "chat", "actions": []})

        # 2. "启动不是马里奥的游戏" -> exclusion/negation/chat, NOT game 1
        self.assertEqual(exact_plan("启动不是马里奥的游戏"), {"kind": "chat", "actions": []})

        # 3. "开启贪吃蛇但先不要启动" -> conditional negation/chat, NOT game 33
        self.assertEqual(exact_plan("开启贪吃蛇但先不要启动"), {"kind": "chat", "actions": []})

    def test_positive_game_launches(self):
        p1 = exact_plan("启动马里奥")
        self.assertEqual(p1, {"kind": "control", "actions": [{"tool": "start_game", "value": 1}]})

        p2 = exact_plan("玩超级马里奥")
        self.assertEqual(p2, {"kind": "control", "actions": [{"tool": "start_game", "value": 1}]})

        p3 = exact_plan("玩俄罗斯方块")
        self.assertEqual(p3, {"kind": "control", "actions": [{"tool": "start_game", "value": 41}]})

        p4 = exact_plan("打开贪吃蛇")
        self.assertEqual(p4, {"kind": "control", "actions": [{"tool": "start_game", "value": 33}]})

        p5 = exact_plan("来局双人乒乓吧")
        self.assertEqual(p5, {"kind": "control", "actions": [{"tool": "start_game", "value": 20}]})

        p6 = exact_plan("启动打砖块")
        self.assertEqual(p6, {"kind": "control", "actions": [{"tool": "start_game", "value": 21}]})

        p7 = exact_plan("启动第1款游戏")
        self.assertEqual(p7, {"kind": "control", "actions": [{"tool": "start_game", "value": 1}]})

        p8 = exact_plan("玩第41个游戏")
        self.assertEqual(p8, {"kind": "control", "actions": [{"tool": "start_game", "value": 41}]})

        p9 = exact_plan("打开#041")
        self.assertEqual(p9, {"kind": "control", "actions": [{"tool": "start_game", "value": 41}]})

    def test_negations_return_chat(self):
        self.assertEqual(exact_plan("不要玩游戏"), {"kind": "chat", "actions": []})
        self.assertEqual(exact_plan("别打开马里奥"), {"kind": "chat", "actions": []})
        self.assertEqual(exact_plan("不想玩游戏了"), {"kind": "chat", "actions": []})
        self.assertEqual(exact_plan("不用玩俄罗斯方块"), {"kind": "chat", "actions": []})
        self.assertEqual(exact_plan("别玩打砖块"), {"kind": "chat", "actions": []})
        self.assertEqual(exact_plan("不要玩切水果"), {"kind": "chat", "actions": []})

    def test_ambiguity_returns_clarify(self):
        self.assertEqual(exact_plan("玩游戏"), {"kind": "clarify", "actions": []})
        self.assertEqual(exact_plan("我想玩游戏"), {"kind": "clarify", "actions": []})
        self.assertEqual(exact_plan("打开游戏"), {"kind": "clarify", "actions": []})
        self.assertEqual(exact_plan("来局游戏吧"), {"kind": "clarify", "actions": []})
        self.assertEqual(exact_plan("启动街机"), {"kind": "clarify", "actions": []})

    def test_wire_and_describe(self):
        action = {"tool": "start_game", "value": 1}
        wire = to_wire("control", [action])
        self.assertEqual(wire["game_id"], 1)
        plan = from_wire(wire)
        self.assertEqual(plan["actions"], [action])

        zh, ja = describe_action(action)
        self.assertIn("超级马里奥", zh)
        self.assertIn("スーパーマリオ", ja)


@patch.dict(os.environ, {"KURISU_AUDIO_TRANSPORT": "wifi"})
@patch("light_controller.LightController.auto_detect_port", new=lambda self: "TEST")
class TestLightControllerArcadeExecution(unittest.TestCase):
    """Issue 4: LightController.start_arcade and tool execution with offline handling."""

    def test_start_arcade_and_execute_tool_success(self):
        from light_controller import LightController

        controller = LightController(port="SIMULATION")
        res = controller.start_arcade("mario")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["game_id"], 1)
        self.assertEqual(res["game_name"], "超级马里奥")

        mock_ctrl = MagicMock()
        mock_ctrl.start_arcade.return_value = {
            "status": "ok",
            "game_id": 1,
            "game_name": "超级马里奥",
            "source": "simulator",
            "simulated": True,
        }
        with patch("light_tools.get_light_controller", return_value=mock_ctrl):
            t_res = execute_tool("start_game", {"game": "超级马里奥"})
            self.assertEqual(t_res["status"], "success")
            self.assertEqual(t_res["game_id"], 1)
            mock_ctrl.start_arcade.assert_called_once_with("超级马里奥")

    def test_start_arcade_device_offline(self):
        from light_controller import LightController

        controller = MagicMock()
        controller.port = "COM3"
        controller.control_connected = False
        controller.is_connected = False
        controller._lock = MagicMock()
        controller.send_json.return_value = False

        real_start_arcade = LightController.start_arcade.__get__(controller, LightController)
        res = real_start_arcade("mario")

        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"], "device_offline")

        mock_ctrl = MagicMock()
        mock_ctrl.start_arcade.return_value = {
            "status": "error",
            "error": "device_offline",
            "message": "ESP32 硬件灯板未连接或网络离线，请先检查 Wi-Fi 连接",
        }
        with patch("light_tools.get_light_controller", return_value=mock_ctrl):
            t_res = execute_tool("start_game", {"game": "mario"})
            self.assertEqual(t_res["status"], "error")

    def test_unknown_game(self):
        from light_controller import LightController
        controller = LightController(port="SIMULATION")
        res = controller.start_arcade("unknown_xyz")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"], "unknown_game")

    def test_actual_arcade_session_hardware_start_ack_validation(self):
        """Use actual ArcadeSession to test startup ACK validation:
        1. Missing game_id -> error 'missing_game_id'
        2. Mismatched game_id -> error 'cartridge_mismatch'
        3. State not running -> error 'not_running'
        4. Valid ACK -> status 'ok'
        """
        from light_controller import LightController
        import arcade_runner

        ctrl = LightController()
        session = arcade_runner.get_arcade_session(ctrl)
        orig_hw = session.is_hardware_available
        orig_send = session._send_esp32_command
        orig_sim = session.simulated_mode

        try:
            session.is_hardware_available = lambda: True
            session.simulated_mode = False

            # Case 1: Start ACK lacks game_id (only status: ok)
            session._send_esp32_command = lambda cmd: (
                {"status": "ok", "arcade": {"game_id": 1, "state": 0}} if cmd.get("action") == "select"
                else ({"status": "ok"} if cmd.get("action") == "start"
                else {"status": "ok"})
            )
            res1 = ctrl.start_arcade(1)
            self.assertEqual(res1.get("status"), "error")
            self.assertEqual(res1.get("error"), "missing_game_id")

            # Case 2: Start ACK confirms mismatched game_id (target 1, confirmed 2)
            session._send_esp32_command = lambda cmd: (
                {"status": "ok", "arcade": {"game_id": 1, "state": 0}} if cmd.get("action") == "select"
                else ({"status": "ok", "arcade": {"game_id": 2, "state": 1}} if cmd.get("action") == "start"
                else {"status": "ok"})
            )
            res2 = ctrl.start_arcade(1)
            self.assertEqual(res2.get("status"), "error")
            self.assertEqual(res2.get("error"), "cartridge_mismatch")

            # Case 3: Start ACK state not running (state 0 != 1)
            session._send_esp32_command = lambda cmd: (
                {"status": "ok", "arcade": {"game_id": 1, "state": 0}} if cmd.get("action") == "select"
                else ({"status": "ok", "arcade": {"game_id": 1, "state": 0}} if cmd.get("action") == "start"
                else {"status": "ok"})
            )
            res3 = ctrl.start_arcade(1)
            self.assertEqual(res3.get("status"), "error")
            self.assertEqual(res3.get("error"), "not_running")

            # Case 4: Start ACK confirms matching game_id 1 and state 1
            session._send_esp32_command = lambda cmd: (
                {"status": "ok", "arcade": {"game_id": 1, "state": 0}} if cmd.get("action") == "select"
                else ({"status": "ok", "arcade": {"game_id": 1, "state": 1}} if cmd.get("action") == "start"
                else {"status": "ok"})
            )
            res4 = ctrl.start_arcade(1)
            self.assertEqual(res4.get("status"), "ok")
            self.assertEqual(res4.get("game_id"), 1)
            self.assertEqual(res4.get("game_name"), "超级马里奥")
        finally:
            session.is_hardware_available = orig_hw
            session._send_esp32_command = orig_send
            session.simulated_mode = orig_sim

    def test_countdown_stopping_and_negation_separation(self):
        """Regression test: '停止倒计时' must not be intercepted by arcade negation filters."""
        # Countdown stop variants
        for phrase in ("停止倒计时", "帮我停止倒计时", "关掉倒计时", "取消计时吧", "结束沙漏", "请暂停倒计时一下"):
            res = exact_plan(phrase)
            self.assertEqual(
                res,
                {"kind": "control", "actions": [{"tool": "stop_countdown", "value": 0}]},
                f"Phrase '{phrase}' must resolve to stop_countdown tool"
            )

        # Game negations and exclusions must still return chat
        game_negations = (
            "打开打砖块吗",
            "启动打砖块吗？",
            "启动不是马里奥的游戏",
            "开启贪吃蛇但先不要启动",
            "我不想玩马里奥了",
            "不要玩游戏",
            "别打开马里奥",
        )
        for neg in game_negations:
            res = exact_plan(neg)
            self.assertEqual(res, {"kind": "chat", "actions": []}, f"Game negation '{neg}' must route to chat")

    def test_advanced_api_remote_vision_lifecycle(self):
        """Verify ProApi vision handler starts remote session without dict collisions,
        returns HTTP 200 with session_id, accepts frames, stops cleanly, and rejects late frames."""
        import asyncio
        import json
        import cv2
        import numpy as np
        from advanced_api import ProApi
        from light_controller import LightController

        ctrl = LightController()
        # Non-simulation port so camera/vision is allowed
        ctrl.port = "COM99"
        ctrl.send_json = MagicMock(return_value=True)
        mock_agent = MagicMock()
        mock_agent.memory = {}
        mock_voice = MagicMock()

        api = ProApi(controller=ctrl, agent=mock_agent, voice=mock_voice)

        class FakeRequest:
            def __init__(self, action, payload):
                self.match_info = {"action": action}
                self.method = "POST"
                self._payload = payload
                self.app = {}

            async def json(self):
                return self._payload

        async def run_lifecycle():
            # 1. Start remote vision session via ProApi.handle
            req_start = FakeRequest("vision", {"enabled": True, "source": "remote", "mode": "pet"})
            resp_start = await api.handle(req_start)
            self.assertEqual(resp_start.status, 200, "Remote vision start must return HTTP 200")
            body_start = json.loads(resp_start.body.decode("utf-8"))
            self.assertTrue(body_start.get("running"))
            session_id = body_start.get("session_id")
            self.assertIsNotNone(session_id, "Response must include valid session_id")

            # 2. Process remote frame with valid session_id
            img = np.zeros((40, 40, 3), dtype=np.uint8)
            _, enc = cv2.imencode(".jpg", img)
            raw_jpeg = enc.tobytes()

            api.vision.process_remote_frame(raw_jpeg, mode="pet", session_id=session_id)
            self.assertTrue(api.vision.started)

            # 3. Stop remote vision session via ProApi.handle
            req_stop = FakeRequest("vision", {"enabled": False})
            resp_stop = await api.handle(req_stop)
            self.assertEqual(resp_stop.status, 200)
            body_stop = json.loads(resp_stop.body.decode("utf-8"))
            self.assertFalse(body_stop.get("running"))
            self.assertIsNone(body_stop.get("session_id"))

            # 4. Late frame with former session_id must be rejected
            with self.assertRaises(RuntimeError):
                api.vision.process_remote_frame(raw_jpeg, mode="pet", session_id=session_id)

        asyncio.run(run_lifecycle())

    def test_pc_camera_running_phone_rejected_pc_camera_keeps_running(self):
        """Regression test for Codex P1:
        When PC camera is running, a phone camera start request is rejected with HTTP 400,
        and the running PC camera is NOT stopped (it continues running)."""
        import asyncio
        import json
        from advanced_api import ProApi
        from light_controller import LightController

        ctrl = LightController()
        ctrl.port = "COM99"
        ctrl.send_json = MagicMock(return_value=True)
        mock_agent = MagicMock()
        mock_agent.memory = {}
        mock_voice = MagicMock()

        api = ProApi(controller=ctrl, agent=mock_agent, voice=mock_voice)

        # Simulate active local PC camera thread
        fake_thread = MagicMock()
        fake_thread.is_alive.return_value = True
        api.vision.thread = fake_thread
        api.vision.started = True
        api.vision.source = "camera"
        api.vision.stop_event.clear()

        class FakeRequest:
            def __init__(self, action, payload):
                self.match_info = {"action": action}
                self.method = "POST"
                self._payload = payload
                self.app = {}

            async def json(self):
                return self._payload

        async def run_test():
            req_phone = FakeRequest("vision", {"enabled": True, "source": "remote", "mode": "pet"})
            resp_phone = await api.handle(req_phone)

            # 1. Phone start request MUST be rejected
            self.assertEqual(resp_phone.status, 400, "Phone start request must return HTTP 400 when PC camera is running")
            body = json.loads(resp_phone.body.decode("utf-8"))
            self.assertIn("Stop the local camera before starting remote session", body.get("error", ""))

            # 2. PC camera MUST CONTINUE RUNNING completely unaffected!
            self.assertTrue(api.vision.started, "PC camera must remain running (started == True)")
            self.assertEqual(api.vision.source, "camera", "Vision source must remain 'camera'")
            self.assertFalse(api.vision.stop_event.is_set(), "stop_event must not be set")
            fake_thread.join.assert_not_called()

        asyncio.run(run_test())

    def test_phone_permission_denied_only_closes_remote_session(self):
        """Regression test for Codex P1:
        When backend starts a remote session, but phone permissions are denied,
        stopping the remote session revokes ONLY that remote session, and does not touch local camera."""
        import asyncio
        import json
        from advanced_api import ProApi
        from light_controller import LightController

        ctrl = LightController()
        ctrl.port = "COM99"
        ctrl.send_json = MagicMock(return_value=True)
        mock_agent = MagicMock()
        mock_agent.memory = {}
        mock_voice = MagicMock()

        api = ProApi(controller=ctrl, agent=mock_agent, voice=mock_voice)

        class FakeRequest:
            def __init__(self, action, payload):
                self.match_info = {"action": action}
                self.method = "POST"
                self._payload = payload
                self.app = {}

            async def json(self):
                return self._payload

        async def run_test():
            # 1. Start remote session on backend
            req_start = FakeRequest("vision", {"enabled": True, "source": "remote", "mode": "pet"})
            resp_start = await api.handle(req_start)
            self.assertEqual(resp_start.status, 200)
            body_start = json.loads(resp_start.body.decode("utf-8"))
            sid = body_start.get("session_id")
            self.assertIsNotNone(sid)
            self.assertTrue(api.vision.started)
            self.assertEqual(api.vision.source, "remote")
            self.assertEqual(api.vision.active_session_id, sid)

            # 2. Phone permission denied on frontend -> sends stop with session_id
            req_stop = FakeRequest("vision", {"enabled": False, "source": "remote", "session_id": sid})
            resp_stop = await api.handle(req_stop)
            self.assertEqual(resp_stop.status, 200)
            body_stop = json.loads(resp_stop.body.decode("utf-8"))
            self.assertFalse(body_stop.get("running"))
            self.assertIsNone(body_stop.get("session_id"))
            self.assertFalse(api.vision.started)
            self.assertEqual(api.vision.source, "none")
            self.assertIsNone(api.vision.active_session_id)

            # 3. Simulate PC camera running and ensure remote stop request cannot stop it
            fake_thread = MagicMock()
            fake_thread.is_alive.return_value = True
            api.vision.thread = fake_thread
            api.vision.started = True
            api.vision.source = "camera"
            api.vision.stop_event.clear()

            req_stale_remote_stop = FakeRequest("vision", {"enabled": False, "source": "remote", "session_id": "stale_sid_xyz"})
            resp_stale = await api.handle(req_stale_remote_stop)
            self.assertEqual(resp_stale.status, 200)
            # PC camera is STILL running
            self.assertTrue(api.vision.started)
            self.assertEqual(api.vision.source, "camera")
            self.assertFalse(api.vision.stop_event.is_set())
            fake_thread.join.assert_not_called()

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
