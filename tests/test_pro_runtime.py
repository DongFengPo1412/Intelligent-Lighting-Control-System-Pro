"""Offline contracts: no board, serial discovery, camera, model or speaker access."""

import io
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parents[1] / "pc-agent-vision"))
from memory_store import MemoryStore
from mcp_server import McpSession
from network_audio import packet, receive, WiFiPcmClient
from music_engine import MusicFeatures
from visual_features import GazeCalibration
from conversation_session import ConversationSession
from multimodal_hub import ControlArbiter
from simulator import SimulatedController, SilentVoice
from xiaozhi_bridge import XiaoZhiConnection, OpusCodec


@contextmanager
def task_directory():
    # Retain generated fixtures in the task cache for inspection/recovery.
    base_dir = os.environ.get("KURISU_TEST_TMP") or tempfile.gettempdir()
    yield tempfile.mkdtemp(dir=base_dir)


class RuntimeContracts(unittest.TestCase):
    def test_echo_reset_drops_previous_playback_reference_and_adaptation(self):
        from echo_cancellation import EchoCanceller
        echo = EchoCanceller(taps=4, delay_samples=8)
        echo.feed_reference(bytes(32))
        echo.weights.fill(1)
        echo.history.fill(1)
        echo.reset()
        self.assertFalse(echo.weights.any())
        self.assertFalse(echo.history.any())
        self.assertEqual(list(echo.reference), [0.0]*8)

    def test_audio_abort_fences_old_tcp_before_udp_and_settles_counters(self):
        import types
        order = []
        def command(payload):
            order.append(payload['cmd'])
            return dict(status='ok', audio_rx=100, audio_played=80, audio_dropped=20, audio_errors=0)
        client = WiFiPcmClient(types.SimpleNamespace(command_result=command))
        def send(kind, marker):
            self.assertEqual(kind, 5)
            order.append('tcp_echo')
            client._barriers[marker].set()
        client._send = send
        self.assertTrue(client.abort(.5))
        self.assertEqual(order[:2], ['tcp_echo', 'audio_abort'])
        self.assertGreaterEqual(order.count('status'), 2)

    def test_audio_abort_requires_retired_samples_across_wrap_and_timeout(self):
        import types
        pending = dict(status="ok", audio_rx=479, audio_played=0xFFFFFFFF,
                       audio_dropped=0, audio_errors=0)
        ctrl = types.SimpleNamespace(command_result=Mock(return_value=pending))
        client = WiFiPcmClient(ctrl)
        client._send = lambda kind, marker: client._barriers[marker].set()
        # Neither a stable 480-sample backlog nor a quiet/unconfirmed block is idle.
        self.assertFalse(client.abort(.25))
        self.assertEqual(client.last_error, "audio_abort_drain_timeout")
        for completed in (dict(pending, audio_played=479), dict(pending, audio_dropped=480)):
            ctrl.command_result = Mock(side_effect=[pending] * 8 + [completed] * 20)
            self.assertTrue(client.abort(1.5))
            self.assertGreater(ctrl.command_result.call_count, 9)
        self.assertFalse(client._barriers or client.play_lock.locked())

    def test_audio_abort_without_tcp_barrier_ack_cannot_report_ready(self):
        import types
        client = WiFiPcmClient(types.SimpleNamespace(
            command_result=lambda cmd: self.fail('UDP abort must wait for TCP barrier')))
        client._send = lambda *args: None
        self.assertFalse(client.abort(.02))
        self.assertEqual(client.last_error, 'audio_abort_barrier_timeout')
        self.assertEqual(client._barriers, {})

    def test_audio_abort_waits_for_old_producer_with_finite_budget(self):
        import types
        client = WiFiPcmClient(types.SimpleNamespace())
        client.play_lock.acquire()
        try:
            self.assertFalse(client.abort(.02))
            self.assertEqual(client.last_error, 'audio_abort_producer_timeout')
        finally:
            client.play_lock.release()

    def test_cancelled_turn_cannot_restart_network_pcm_after_new_wake(self):
        import threading
        import types
        cancelled = threading.Event()
        cancelled.set()
        client = WiFiPcmClient(types.SimpleNamespace())
        client.connect = lambda: self.fail('Cancelled PCM must not connect')
        self.assertFalse(client.play(bytes(64), cancelled=cancelled))

    def test_turn_cancellation_stops_next_pcm_segment(self):
        import threading
        import types
        cancelled = threading.Event()
        sent = []
        client = WiFiPcmClient(types.SimpleNamespace(_mic_enabled=False,
            enable_mic=lambda value: True, command_result=lambda payload: dict(
                status='ok', audio_rx=0, audio_played=0, audio_dropped=0, audio_errors=0)))
        client.connect = lambda: True
        def send(kind, data):
            sent.append(data)
            cancelled.set()
        client._send = send
        self.assertFalse(client.play(bytes(2048), chunk_samples=32, cancelled=cancelled))
        self.assertEqual(len(sent), 1)

    def test_pcm_retries_busy_telemetry_without_sending_blind_or_accepting_busy_as_ack(self):
        import types
        busy = dict(status="error", error="telemetry_busy")
        before = dict(status="ok", audio_rx=0xFFFFFFFD, audio_played=0xFFFFFFFC, audio_dropped=1, audio_errors=2)
        after = dict(before, audio_rx=61, audio_played=60)
        status = Mock(side_effect=[busy, busy, before, busy, after])
        ctrl = types.SimpleNamespace(_mic_enabled=False, enable_mic=lambda _: True, command_result=status)
        client = WiFiPcmClient(ctrl)
        client.connect = lambda: True
        sent = []
        client._send = lambda kind, data: sent.append((status.call_count, len(data)))
        self.assertTrue(client.play(bytes(128)))
        self.assertEqual(sent, [(3, 128)])
        self.assertEqual(status.call_count, 5)
        client._send = lambda kind, marker: client._barriers[marker].set()
        ctrl.command_result = Mock(side_effect=[{"status": "ok"}, busy, busy] + [after] * 12)
        self.assertTrue(client.abort(.8))
        self.assertGreaterEqual(ctrl.command_result.call_count, 5)

    def test_busy_audio_status_times_out_or_cancels_without_first_packet(self):
        import threading
        import types
        busy = dict(status="error", error="telemetry_busy")
        ctrl = types.SimpleNamespace(_mic_enabled=True, enable_mic=Mock(return_value=True))
        client = WiFiPcmClient(ctrl)
        client.connect = lambda: True
        client._send = Mock()
        turn = threading.Event()
        ctrl.command_result = Mock(side_effect=lambda _: turn.set() or busy)
        self.assertFalse(client.play(bytes(128), cancelled=turn))
        self.assertEqual(ctrl.command_result.call_count, 1)
        ctrl.command_result = Mock(return_value=busy)
        with patch("network_audio.time") as clock:
            clock.monotonic.side_effect = (i * .1 for i in range(100))
            self.assertFalse(client.play(bytes(128)))
        self.assertGreater(ctrl.command_result.call_count, 1)
        self.assertEqual(client.last_error, "audio_baseline_unavailable")
        client._send.assert_not_called()
        self.assertFalse(client.play_lock.locked())
        self.assertEqual([c.args[0] for c in ctrl.enable_mic.call_args_list], [False, True] * 2)
        client._send = lambda kind, marker: client._barriers[marker].set()
        ctrl.command_result = lambda q: {"status": "ok"} if q["cmd"] == "audio_abort" else busy
        self.assertFalse(client.abort(.09))
        self.assertEqual(client.last_error, "audio_abort_drain_timeout")
        self.assertFalse(client._barriers or client.play_lock.locked())

    def test_pcm_rejects_incomplete_or_non_uint32_counters_at_either_end(self):
        import types
        from network_audio import audio_counters

        before = dict(status="ok", audio_rx=0, audio_played=0, audio_dropped=0, audio_errors=0)
        after = dict(before, audio_rx=64, audio_played=64)
        for key in ("audio_rx", "audio_played", "audio_dropped", "audio_errors"):
            for value in (None, True, -1, 2**32, 0.0, "0"):
                with self.subTest(key=key, value=value):
                    self.assertIsNone(audio_counters(dict(before, **{key: value})))
        ctrl = types.SimpleNamespace(_mic_enabled=False, enable_mic=lambda _: True)
        client = WiFiPcmClient(ctrl)
        client.connect = lambda: True
        for initial, final, writes in (({"status": "ok"}, after, 0),
                                       (before, dict(status="ok", audio_rx=64, audio_played=64), 1),
                                       (before, dict(after, audio_dropped=1), 1)):
            with self.subTest(initial=initial, final=final):
                ctrl.command_result = Mock(side_effect=[initial, final])
                client._send = Mock()
                self.assertFalse(client.play(bytes(128)))
                self.assertEqual(client._send.call_count, writes)

    def test_mir_all_bands_have_fft_bins_and_silence_stays_dark(self):
        import numpy as np
        m = MusicFeatures()
        self.assertEqual(m.analyze(np.zeros(m.size), 0)["bands"], [0] * 16)
        self.assertTrue(np.all(np.diff(m.band_edges) > 0))
        for i, (lo, hi) in enumerate(zip(m.band_edges, m.band_edges[1:])):
            k = (lo + hi - 1) // 2
            wave = np.sin(2 * np.pi * k * np.arange(m.size) / m.size)
            self.assertGreater(m.analyze(wave, i * .1)["bands"][i], 0)
        self.assertEqual(m.analyze(np.zeros(m.size), 2)["bands"], [0] * 16)

    def test_incremental_pcm_uses_one_counter_check_and_one_mic_pause(self):
        import types
        sent = []
        mic = []
        queries = []
        def status(payload):
            queries.append(payload)
            count = sum(map(len, sent)) // 2
            return dict(status='ok', audio_rx=count, audio_played=count, audio_dropped=0, audio_errors=0)
        ctrl = types.SimpleNamespace(_mic_enabled=True, enable_mic=lambda state: mic.append(state) or True,
                                     command_result=status)
        client = WiFiPcmClient(ctrl)
        client.connect = lambda: True
        def send(kind, data):
            self.assertTrue(client.playback_active)
            sent.append(data)
        client._send = send
        self.assertTrue(client.play_stream(iter([bytes(64), bytes(96)])))
        self.assertFalse(client.playback_active)
        self.assertEqual(b''.join(sent), bytes(160))
        self.assertEqual(len(queries), 2)
        self.assertEqual(mic, [False, True])

    def test_incremental_pcm_never_accepts_missing_final_samples(self):
        import types
        sent = []
        def status(payload):
            count = sum(map(len, sent)) // 2
            return dict(status='ok', audio_rx=count, audio_played=max(0,count-1), audio_dropped=0, audio_errors=0)
        ctrl = types.SimpleNamespace(_mic_enabled=False, enable_mic=lambda state: True, command_result=status)
        client = WiFiPcmClient(ctrl)
        client.connect = lambda: True
        client._send = lambda kind, data: sent.append(data)
        self.assertFalse(client.play_stream(iter([bytes(64), bytes(96)])))
        self.assertEqual(client.last_error['expected'], 80)

    def test_silent_voice_volume_control_remains_available(self):
        voice = SilentVoice()
        voice.set_volume(0)
        self.assertEqual(voice.volume, 0)
        voice.set_volume(70)
        self.assertEqual(voice.volume, 70)
        self.assertTrue(voice.is_silent)

    def test_memory_survives_restart_and_can_be_forgotten(self):
        with task_directory() as d:
            p = Path(d) / "memory.sqlite3"
            m = MemoryStore(p)
            key = m.remember("主人喜欢蓝色海洋灯光")
            m.append_turn("user", "你好")
            m.close()
            m = MemoryStore(p)
            self.assertEqual(m.search("蓝色海洋")[0]["id"], key)
            self.assertEqual(m.recent_turns(), [{"role": "user", "content": "你好"}])
            self.assertTrue(m.forget(key))
            self.assertEqual(m.search("蓝色海洋"), [])
            m.close()

    def test_preference_update_preserves_document_lore_and_third_party_preferences(self):
        with task_directory() as d:
            p = Path(d) / "memory.sqlite3"
            m = MemoryStore(p)
            try:
                doc_other = m.remember("甲最喜欢的颜色是红色。", kind="document")
                doc_self_text = m.remember("我最喜欢的颜色是深蓝色。", kind="document")
                doc_liked_text = m.remember("我也喜欢纯白色。", kind="document")
                lore_other = m.remember("牧濑红莉栖喜欢的颜色是酒红色。", kind="lore")
                fact_other = m.remember("乙最喜欢的颜色是黄色。", kind="fact")
                m.remember_preference("我最喜欢的食物是黑巧克力。")
                m.remember("最喜欢蓝色", kind="preference")

                m.remember_preference("我最喜欢的颜色是墨绿色。")
                m.remember_preference("我改喜欢墨绿色了，不再喜欢深蓝色。")
                m.remember_preference("我不再喜欢纯白色了。")
                m.remember_preference("我不再喜欢红色了。")

                by_id = {r["id"]: r for r in m.list()}
                self.assertEqual(by_id[doc_other]["text"], "甲最喜欢的颜色是红色。")
                self.assertEqual(by_id[doc_other]["kind"], "document")
                self.assertEqual(by_id[doc_self_text]["text"], "我最喜欢的颜色是深蓝色。")
                self.assertEqual(by_id[doc_liked_text]["text"], "我也喜欢纯白色。")
                self.assertEqual(by_id[lore_other]["text"], "牧濑红莉栖喜欢的颜色是酒红色。")
                self.assertEqual(by_id[fact_other]["text"], "乙最喜欢的颜色是黄色。")
                self.assertEqual(by_id["pref:food:favorite"]["text"], "我最喜欢的食物是黑巧克力。")
                self.assertEqual(by_id["pref:color:favorite"]["text"], "我最喜欢的颜色是墨绿色。")
                self.assertFalse(any(r["text"] == "最喜欢蓝色" for r in by_id.values()))
            finally:
                m.close()

    def test_mcp_initialization_validation_and_failure(self):
        calls = []
        tools = [
            {
                "name": "lamp",
                "parameters": {
                    "type": "object",
                    "properties": {"mode": {"type": "integer", "minimum": 0, "maximum": 31}},
                    "required": ["mode"],
                    "additionalProperties": False,
                },
            }
        ]
        s = McpSession(tools, lambda n, a: calls.append((n, a)) or {"status": "error"})

        def request(method, params={}):
            return s.dispatch(dict(jsonrpc="2.0", id=7, method=method, params=params))

        self.assertIn("error", request("tools/list"))
        self.assertIn("result", request("initialize", {"protocolVersion": "2025-06-18"}))
        self.assertEqual(request("tools/list")["result"]["tools"][0]["name"], "lamp")
        self.assertIn("error", request("tools/call", {"name": "lamp", "arguments": {"mode": True}}))
        self.assertFalse(calls)
        self.assertTrue(
            request("tools/call", {"name": "lamp", "arguments": {"mode": 26}})["result"]["isError"]
        )
        self.assertIsNone(s.dispatch(dict(jsonrpc="2.0", method="notifications/initialized")))

    def test_network_pcm_handles_fragmentation_and_rejects_bad_samples(self):
        class Fragmented:
            def __init__(self, data):
                self.data = io.BytesIO(data)

            def recv(self, n):
                return self.data.read(min(n, 2))

        payload = b"\0\0\xff\x7f"
        self.assertEqual(receive(Fragmented(packet(2, payload))), (2, payload))
        with self.assertRaises(ValueError):
            receive(Fragmented(packet(2, b"x")))
        with self.assertRaises(ConnectionError):
            receive(Fragmented(packet(2, payload)[:-1]))

    def test_continuous_turn_and_explicit_end(self):
        s = ConversationSession()
        self.assertTrue(s.after_reply())
        self.assertTrue(s.should_end("结束对话。"))
        self.assertFalse(s.should_end("不要结束对话"))
        self.assertFalse(ConversationSession(False).after_reply())

    def test_explicit_input_temporarily_blocks_automatic_modes(self):
        clock = [0]
        a = ControlArbiter(lambda: clock[0])
        a.claim_user(10)
        self.assertFalse(a.allows_automatic())
        clock[0] = 11
        self.assertTrue(a.allows_automatic())

    def test_gaze_calibration_requires_noncollinear_points(self):
        g = GazeCalibration()
        error = g.fit(
            [
                [0, 0, 0.1, 0.2],
                [1, 0, 0.9, 0.2],
                [0, 1, 0.1, 0.8],
                [1, 1, 0.9, 0.8],
                [0.5, 0.5, 0.5, 0.5],
            ]
        )
        self.assertLess(error, 1e-8)
        for x in g.predict(0.5, 0.5):
            self.assertAlmostEqual(x, 0.5)
        with self.assertRaises(ValueError):
            g.fit([[0, 0, 0, 0]] * 5)

    def test_mir_distinguishes_transient_and_steady_signal(self):
        import numpy as np

        m = MusicFeatures()
        wave = np.sin(np.arange(1024) * 2 * np.pi * 440 / 16000) * 0.2
        first = m.analyze(wave, 0)
        steady = m.analyze(wave, 0.1)
        self.assertTrue(first["onset"])
        self.assertFalse(steady["onset"])
        self.assertEqual(len(first["bands"]), 16)
        self.assertTrue(all(0 <= v <= 15 for v in first["bands"]))

    def test_memory_reindexes_when_embedding_provider_changes(self):
        with task_directory() as d:
            p = Path(d) / "m.db"
            m = MemoryStore(p)
            key = m.remember("散步")
            m.close()

            class Semantic:
                name = "test-semantic"

                def __call__(self, text):
                    return [1.0, 0.0] if text in ("散步", "漫步") else [0.0, 1.0]

            m = MemoryStore(p, embed=Semantic())
            self.assertEqual(m.search("漫步")[0]["id"], key)
            m.close()

    def test_reference_echo_filter_converges_on_synthetic_linear_echo(self):
        import numpy as np
        from echo_cancellation import EchoCanceller

        x = np.random.default_rng(17).normal(0, 0.08, 4800)
        reference = (x * 32767).astype("<i2").tobytes()
        mic = (x * 0.45 * 32767).astype("<i2").tobytes()
        e = EchoCanceller(taps=16, delay_samples=0)
        e.feed_reference(reference)
        residual = np.frombuffer(e.process(mic), dtype="<i2").astype(float)
        self.assertLess(
            np.mean(residual[-1000:] ** 2),
            np.mean(np.frombuffer(mic, dtype="<i2").astype(float)[-1000:] ** 2) * 0.02,
        )

    def test_extended_controls_reject_nonfinite_and_malformed_inputs(self):
        c = SimulatedController()
        calls = []
        c.send_json = lambda p: calls.append(p) or True
        for value in (float("nan"), float("inf"), -0.1, 1.1, True):
            with self.assertRaises(ValueError):
                c.track(value, 0.5)
        with self.assertRaises(ValueError):
            c.difficulty(0.5, "yes")
        with self.assertRaises(ValueError):
            c.canvas("00" * 767)
        self.assertFalse(calls)

    def test_simulated_gamma_uses_the_firmware_integer_transfer(self):
        with patch.dict(os.environ, {"KURISU_RENDERER_WASM": ""}):
            c = SimulatedController()
            c.canvas("808080" * 256)
            c.set_mode(29)
            self.assertEqual(c.frame()["pixels"][:6], "0a0a0a")
            self.assertTrue(c.send_json({"cmd": "gamma", "enable": True}))
            self.assertEqual(c.frame()["pixels"][:6], "040404")
            self.assertFalse(c.send_json({"cmd": "gamma", "enable": 1}))

    def test_vision_arbitration_and_calibrated_game_input(self):
        from multimodal_hub import MultimodalHub

        c = SimulatedController()
        calls = []
        c.snake_move = lambda x, y: calls.append((x, y)) or True
        h = MultimodalHub(c)
        c.mode = 19
        h.mode = "gaze_game"
        h.process({"present": True, "gaze_x": 0.1, "gaze_y": 0.5, "calibrated": False}, 100)
        h.process({"present": True, "gaze_x": 0.1, "gaze_y": 0.5, "calibrated": False}, 101)
        self.assertFalse(calls)
        h.process({"present": True, "gaze_x": 0.1, "gaze_y": 0.5, "calibrated": True}, 102)
        h.process({"present": True, "gaze_x": 0.1, "gaze_y": 0.5, "calibrated": True}, 103)
        self.assertEqual(calls, [(-1, 0)])

    def test_opus_round_trip_is_real_codec_without_playback(self):
        import numpy as np

        codec = OpusCodec(60)
        wave = (np.sin(np.arange(9600) * 0.17) * 5000).astype("<i2").tobytes()
        packets = list(codec.encode(wave))
        decoded = b"".join(codec.decode(p) for p in packets)
        self.assertEqual(len(packets), 10)
        self.assertGreater(len(decoded) // 2, 9000)
        self.assertGreater(
            np.sqrt(np.mean(np.frombuffer(decoded, dtype="<i2").astype(float) ** 2)), 1000
        )

    @unittest.skipUnless(
        os.environ.get("KURISU_TEST_RENDERER_WASM"), "Offline C++ renderer was not built"
    )
    def test_real_cpp_renderer_feeds_modes_canvas_and_games(self):
        with patch.dict(
            os.environ, {"KURISU_RENDERER_WASM": os.environ.get("KURISU_TEST_RENDERER_WASM", "")}
        ):
            c = SimulatedController()
            try:
                for mode in (1, 4, 10, 17, 19, 21, 23, 24, 26, 27, 28, 29, 30, 31):
                    self.assertTrue(c.set_mode(mode))
                    frame = c.frame()
                    self.assertEqual(len(frame["pixels"]), 1536)
                    self.assertEqual(frame["frame_source"], "simulation_cpp_pwm")
                c.canvas("ff0000" * 256)
                c.set_mode(29)
                self.assertEqual(c.frame()["pixels"], "140000" * 256)
            finally:
                c.close()

    def test_manual_mode_disables_visual_takeover_until_reenabled(self):
        from multimodal_hub import MultimodalHub

        c = SimulatedController()
        h = MultimodalHub(c)
        h.mode = "fingertip"
        c.set_mode(1)
        h.arbiter.until = 0
        h.process({"present": True, "hand": {"x": 0.5, "y": 0.5}}, 100)
        self.assertEqual(c.mode, 1)
        self.assertFalse(h.automatic_enabled)


class XiaoZhiContracts(unittest.IsolatedAsyncioTestCase):
    def connection(self):
        import types

        class Socket:
            def __init__(self):
                self.messages = []
                self.audio = []

            async def send_json(self, v):
                self.messages.append(v)

            async def send_bytes(self, v):
                self.audio.append(v)

        class Codec:
            def __init__(self, ms):
                pass

            def decode(self, data):
                return b"\x00\x10" * 960

            def encode(self, data):
                yield b"opus-test-packet"

        self.ws = Socket()
        self.calls = []
        agent = types.SimpleNamespace(
            chat=lambda text, **kwargs: self.calls.append((text, kwargs)) or "回答"
        )
        voice = types.SimpleNamespace(synthesize_to_pcm=lambda text: bytes(1920))
        return XiaoZhiConnection(
            self.ws, agent, voice, lambda pcm: "蓝灯", [], lambda *a: None, Codec
        )

    async def hello(self, c):
        await c.text(
            dict(
                type="hello",
                version=1,
                transport="websocket",
                audio_params=dict(format="opus", sample_rate=16000, channels=1, frame_duration=60),
            )
        )

    async def test_requires_handshake_and_rejects_other_binary_versions(self):
        c = self.connection()
        with self.assertRaises(ValueError):
            await c.text({"type": "listen", "state": "start"})
        with self.assertRaises(ValueError):
            await c.text(dict(type="hello", version=3, audio_params={}))
        await self.hello(c)
        self.assertEqual(self.ws.messages[0]["audio_params"]["format"], "opus")
        await c.close()

    async def test_manual_audio_to_agent_to_opus_and_abort(self):
        c = self.connection()
        await self.hello(c)
        await c.text(dict(type="listen", state="start", mode="manual"))
        for _ in range(4):
            await c.binary(b"encoded")
        await c.text(dict(type="listen", state="stop"))
        await c.reply_task
        self.assertEqual(self.calls[0][0], "蓝灯")
        self.assertFalse(self.calls[0][1]["speak"])
        self.assertEqual(self.ws.audio, [b"opus-test-packet"])
        self.assertEqual(self.ws.messages[-1]["state"], "stop")
        await c.text({"type": "abort"})
        self.assertTrue(c.cancel.is_set())
        await c.close()

    async def test_bidirectional_mcp_device_request_correlation(self):
        import asyncio

        c = self.connection()
        await self.hello(c)
        task = asyncio.create_task(c.request_device("tools/list"))
        await asyncio.sleep(0)
        rid = self.ws.messages[-1]["payload"]["id"]
        await c.text(dict(type="mcp", payload=dict(jsonrpc="2.0", id=rid, result={"tools": []})))
        self.assertEqual(await task, {"tools": []})
        self.assertFalse(c.pending)
        await c.close()


class ControllerRestartTests(unittest.IsolatedAsyncioTestCase):
    async def test_environment_preview_skips_device_startup(self):
        import light_controller
        import web_server
        from aiohttp.test_utils import TestClient, TestServer

        with task_directory() as tmp, patch.dict(os.environ, {
            "KURISU_DATA_DIR": tmp, "KURISU_SIMULATE": "1", "KURISU_MUSIC_DIR": "",
        }), patch.object(light_controller, "_controller_instance", None), \
                patch.object(light_controller, "LightController") as constructor, \
                patch("wifi_gateway.get_wifi_gateway") as gateway:
            app = web_server.create_app(simulate=False)
            self.assertTrue(app["simulate"])
            async with TestClient(TestServer(app)):
                self.assertIsInstance(web_server.controller, SimulatedController)
                constructor.assert_not_called()
                gateway.assert_not_called()
            self.assertIsNone(light_controller._controller_instance)

    async def test_startup_error_releases_only_the_failed_service_controller(self):
        import light_controller
        import web_server

        with patch.object(light_controller, "_controller_instance", None), \
                patch.object(web_server, "KurisuAgent", side_effect=RuntimeError("agent failed")):
            app = web_server.create_app(simulate=True)
            with self.assertRaisesRegex(RuntimeError, "agent failed"):
                await web_server.on_startup(app)
            self.assertTrue(app["cleanup_state"]["controller_closed"])
            self.assertIsNone(light_controller._controller_instance)
            failed = web_server.controller
            replacement = light_controller.get_light_controller(simulate=True)
            try:
                light_controller.release_light_controller(failed)
                self.assertIs(light_controller.get_light_controller(), replacement)
            finally:
                replacement.close()
                light_controller.release_light_controller(replacement)

    async def test_simulation_then_normal_start_uses_a_fresh_controller(self):
        import light_controller
        import web_server
        from aiohttp.test_utils import TestClient, TestServer

        with task_directory() as tmp, patch.dict(os.environ, {
            "KURISU_DATA_DIR": tmp, "KURISU_SIMULATE": "0", "KURISU_MUSIC_DIR": "",
        }), patch.object(light_controller, "_controller_instance", None), \
                patch.object(light_controller, "LightController") as constructor, \
                patch.object(web_server, "get_local_ip", return_value="127.0.0.1"), \
                patch("wifi_gateway.get_wifi_gateway"), patch("service_discovery.ServiceAdvertisement"), \
                patch.object(web_server, "background_model_warmup"):
            constructor.return_value.wait_for_control.return_value = False
            async with TestClient(TestServer(web_server.create_app(simulate=True, no_audio=True))):
                preview = web_server.controller
                self.assertIsInstance(preview, SimulatedController)
                self.assertIs(light_controller.get_light_controller(), preview)
                constructor.assert_not_called()
            self.assertIsNone(light_controller._controller_instance)
            if preview.renderer:
                self.assertTrue(preview.renderer.closed)
            async with TestClient(TestServer(web_server.create_app(simulate=False, no_audio=True))):
                constructor.assert_called_once_with()
                self.assertIs(web_server.controller, constructor.return_value)
                self.assertIs(light_controller.get_light_controller(), web_server.controller)
            constructor.return_value.close.assert_called_once_with()
            self.assertIsNone(light_controller._controller_instance)


class WebContracts(unittest.IsolatedAsyncioTestCase):
    async def test_unified_entry_delivers_all_local_assets_and_legacy_alias(self):
        from html.parser import HTMLParser

        class Assets(HTMLParser):
            paths = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag in ('script', 'img', 'link'):
                    path = attrs.get('src') or attrs.get('href')
                    if path:
                        self.paths.append(path)

        response = await self.client.get('/')
        self.assertEqual(response.status, 200)
        html = await response.text()
        parser = Assets()
        parser.feed(html)
        for path in set(parser.paths):
            self.assertFalse(path.startswith(('http:', 'https:')), path)
            asset = await self.client.get('/' + path)
            self.assertEqual(asset.status, 200, path)
        for page in ('overview', 'lights', 'music', 'interaction', 'settings'):
            self.assertIn('id="page-' + page + '"', html)
        alias = await (await self.client.get('/pro.html')).text()
        self.assertIn('pro.js', alias)
        self.assertNotIn('id="musicFile"', alias)

    async def test_music_visual_selection_reaches_player(self):
        import web_server
        with patch.object(web_server.pro_api.music,'play') as play:
            response=await self.client.post('/api/pro/music-upload?visual=spectrum',data=b'fixture')
            self.assertEqual(response.status,200)
            play.assert_called_once_with(b'fixture',False)
        with patch.object(web_server.pro_api.music,'play') as play:
            response=await self.client.post('/api/pro/music-upload',data=b'fixture')
            self.assertEqual(response.status,200)
            play.assert_called_once_with(b'fixture',True)

    async def test_bad_visual_is_rejected_before_decoding_or_downloading(self):
        response=await self.client.post('/api/pro/music-upload?visual=bad',data=b'fixture')
        self.assertEqual(response.status,400)
        self.assertIn('visual',(await response.json())['error'])
        response=await self.client.post('/api/pro/music',json=dict(url='http://invalid.invalid/song.wav',visual='bad'))
        self.assertEqual(response.status,400)

    async def asyncSetUp(self):
        base_dir = os.environ.get("KURISU_TEST_TMP") or tempfile.gettempdir()
        self.tmp = tempfile.mkdtemp(dir=base_dir)
        # Static frame fixtures are independent of the optional C++ renderer suite.
        self.env = patch.dict(os.environ, {
            "KURISU_DATA_DIR": self.tmp, "KURISU_SIMULATE": "1", "KURISU_RENDERER_WASM": "",
        })
        self.env.start()
        from aiohttp.test_utils import TestClient, TestServer
        import web_server

        self.client = TestClient(TestServer(web_server.create_app(simulate=True)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()

    async def test_canvas_and_frame_are_connected_in_simulation(self):
        r = await self.client.post("/api/pro/canvas", json={"hex": "ff0000" * 256})
        self.assertEqual(r.status, 200)
        r = await self.client.get("/api/pro/frame")
        data = await r.json()
        self.assertEqual(data["frame_source"], "simulation_pwm")
        self.assertEqual(len(data["pixels"]), 1536)
        self.assertEqual(data["pixels"][:6], "140000")

    async def test_http_mcp_session_routes_to_controller(self):
        r = await self.client.post(
            "/mcp", json=dict(jsonrpc="2.0", id=1, method="initialize", params={})
        )
        self.assertEqual(r.status, 200)
        sid = r.headers["Mcp-Session-Id"]
        r = await self.client.post(
            "/mcp",
            headers={"Mcp-Session-Id": sid},
            json=dict(
                jsonrpc="2.0",
                id=2,
                method="tools/call",
                params={"name": "set_light_mode", "arguments": {"mode": 26}},
            ),
        )
        self.assertFalse((await r.json())["result"]["isError"])
        self.assertEqual((await (await self.client.get("/api/pro/frame")).json())["mode"], 26)

    async def test_memory_and_invalid_canvas_http(self):
        r = await self.client.post("/api/pro/memory", json={"text": "喜欢紫色"})
        self.assertEqual(r.status, 200)
        r = await self.client.get("/api/pro/memory")
        self.assertEqual((await r.json())[0]["text"], "喜欢紫色")
        r = await self.client.post("/api/pro/canvas", json={"hex": "bad"})
        self.assertEqual(r.status, 400)

    async def test_simulation_never_opens_sensor_or_uses_xiaozhi_when_disabled(self):
        r = await self.client.post("/api/pro/vision", json={"enabled": True})
        self.assertEqual(r.status, 400)
        r = await self.client.get("/xiaozhi/v1/")
        self.assertEqual(r.status, 503)
        r = await self.client.get("/pro.html")
        self.assertEqual(r.status, 200)
        r = await self.client.post("/api/pro/difficulty", json={"level": True, "adaptive": True})
        self.assertEqual(r.status, 400)


class RealtimeClockAndWeatherTests(unittest.TestCase):
    def test_system_clock_snapshot_includes_today_and_tomorrow(self):
        from datetime import datetime, timezone, timedelta
        from realtime_context import format_clock_prompt_section, system_clock_snapshot

        tz = timezone(timedelta(hours=8))
        snap = system_clock_snapshot(datetime(2026, 11, 7, 15, 38, 5, tzinfo=tz))
        self.assertEqual(snap["date"], "2026-11-07")
        self.assertEqual(snap["date_cn"], "2026年11月7日")
        self.assertEqual(snap["weekday_cn"], "星期六")
        self.assertEqual(snap["time_cn"], "15点38分")
        self.assertEqual(snap["tomorrow_date"], "2026-11-08")
        self.assertEqual(snap["tomorrow_date_cn"], "2026年11月8日")
        self.assertEqual(snap["tomorrow_weekday_cn"], "星期日")
        prompt = format_clock_prompt_section(snap)
        self.assertIn("2026年11月7日（星期六）15点38分", prompt)
        self.assertIn("2026年11月8日（星期日", prompt)

    def test_weather_city_extraction_and_error_formatting(self):
        from realtime_context import (
            extract_weather_city,
            format_weather_prompt_section,
            is_time_or_date_query,
            is_weather_query,
        )

        self.assertTrue(is_time_or_date_query("现在是几点？"))
        self.assertTrue(is_time_or_date_query("明天是几月几号星期几？"))
        self.assertTrue(is_weather_query("北京今天天气怎么样？"))
        self.assertEqual(extract_weather_city("北京今天天气怎么样？"), "北京")
        self.assertEqual(extract_weather_city("帮我查一下上海明天的气温"), "上海")
        self.assertIsNone(extract_weather_city("助手，今天外面天气怎么样？"))

        ok_prompt = format_weather_prompt_section({
            "status": "ok",
            "city": "北京",
            "observed_at": "2026-11-07T15:30",
            "weather_desc": "晴朗",
            "temperature_c": 5,
            "today_max_c": 6,
            "today_min_c": 1,
            "humidity_pct": 70,
            "tomorrow_date": "2026-11-08",
            "tomorrow_desc": "多云",
            "tomorrow_max_c": 7,
            "tomorrow_min_c": 0,
        })
        self.assertIn("北京", ok_prompt)
        self.assertIn("5度", ok_prompt)
        err_prompt = format_weather_prompt_section({
            "status": "error",
            "city": "北京",
            "error": "TimeoutError: timed out",
        })
        self.assertIn("实时联网天气查询失败", err_prompt)

    def test_clear_memory_accepts_sensevoice_trailing_punctuation(self):
        import tempfile
        from kurisu_agent import KurisuAgent
        from memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as tmp:
            mem = MemoryStore(path=os.path.join(tmp, "mem.sqlite3"))
            try:
                mem.remember_preference("请记住我最喜欢的颜色是墨绿色。")
                self.assertEqual(len(mem.list()), 1)

                class SilentStub:
                    chinese_first = False
                    last_tts_error = None
                    def speak(self, *args, **kwargs):
                        pass

                agent = KurisuAgent(
                    api_base="http://127.0.0.1:11434/v1",
                    model="kurisu",
                    controller=Mock(port="TEST"),
                    voice=SilentStub(),
                    memory=mem,
                )
                reply = agent.chat("清空记忆。", speak=False)
                self.assertIn("已清空保存的记忆", reply)
                self.assertEqual(len(mem.list()), 0)
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
