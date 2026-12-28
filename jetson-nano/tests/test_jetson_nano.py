"""Unit tests for Jetson Nano Python client modules."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from protocol import (
    BIN_FULL_FRAME,
    CommandBuilder,
    crc16_ccitt,
    pack_binary_frame,
)
from canvas_stream import (
    generate_bouncing_ball,
    generate_color_wave,
    FireSimulation,
    MatrixRainAnimation,
)
from uart_transport import JetsonUartTransport
from vision_mapping import VisionMapper


class TestJetsonProtocol(unittest.TestCase):
    def test_crc16(self):
        data = b"hello world"
        # Matches binascii.crc_hqx
        self.assertEqual(crc16_ccitt(data), 0xEFEB)

    def test_binary_header_pack(self):
        payload = b"\x00\x01\x02" * 256  # 768 bytes
        packet = pack_binary_frame(
            frame_type=BIN_FULL_FRAME,
            frame_seq=42,
            payload=payload,
            offset=0,
            commit_now=True,
            auto_mode=True,
        )
        self.assertEqual(len(packet), 16 + 768)
        self.assertEqual(packet[0:4], b"\x55\xaa\x43\x46")
        self.assertEqual(packet[4], BIN_FULL_FRAME)
        self.assertEqual(packet[5], 1)  # Version

    def test_command_builder(self):
        ping_json = json.loads(CommandBuilder.ping(req_id="p1"))
        self.assertEqual(ping_json["cmd"], "ping")
        self.assertEqual(ping_json["req_id"], "p1")

        track_json = json.loads(CommandBuilder.track(0.3, 0.7, visible=True, conf=0.95))
        self.assertEqual(track_json["cmd"], "track")
        self.assertAlmostEqual(track_json["x"], 0.3)
        self.assertAlmostEqual(track_json["y"], 0.7)

        hand_json = json.loads(CommandBuilder.hand(0.5, 0.5, -0.1, pinch=True))
        self.assertEqual(hand_json["cmd"], "hand")
        self.assertTrue(hand_json["pinch"])

        arcade_in = json.loads(CommandBuilder.arcade_input(down=2, pressed=2))
        self.assertEqual(arcade_in["action"], "input")
        self.assertEqual(arcade_in["down"], 2)


class TestCanvasGenerators(unittest.TestCase):
    def test_color_wave(self):
        pixels = generate_color_wave(1.0)
        self.assertEqual(len(pixels), 256)
        for r, g, b in pixels:
            self.assertTrue(0 <= r <= 255)
            self.assertTrue(0 <= g <= 255)
            self.assertTrue(0 <= b <= 255)

    def test_bouncing_ball(self):
        pixels = generate_bouncing_ball(2.5)
        self.assertEqual(len(pixels), 256)

    def test_matrix_rain(self):
        sim = MatrixRainAnimation()
        pixels = sim.step()
        self.assertEqual(len(pixels), 256)

    def test_fire_sim(self):
        sim = FireSimulation()
        pixels = sim.step()
        self.assertEqual(len(pixels), 256)


class TestVisionMapper(unittest.TestCase):
    def setUp(self):
        self.transport = JetsonUartTransport(simulate=True)
        self.transport.connect()
        self.mapper = VisionMapper(self.transport, {
            "gesture_mappings": {
                "1": {"action": "mode", "value": 1},
                "2": {"action": "mode", "value": 2},
            }
        })

    def test_gesture_mode_dispatch(self):
        self.mapper.handle_gesture("1")
        self.mapper.handle_gesture("2")

    def test_hand_loss_key_release(self):
        # Hand visible
        self.mapper.handle_hand_frame(visible=True, x=0.5, y=0.5, mode="arcade")
        self.assertTrue(self.mapper.last_hand_visible)

        # Hand lost -> should trigger release
        self.mapper.handle_hand_frame(visible=False, mode="arcade")
        self.assertFalse(self.mapper.last_hand_visible)
        self.assertEqual(self.mapper.last_arcade_keys, 0)


class TestBoundaries(unittest.TestCase):
    def test_discrete_key_loss_and_repress(self):
        from unittest.mock import Mock
        tx = Mock()
        m = VisionMapper(tx, {"gesture_mappings": {"fist": {"action": "arcade_key", "key": "a"}}})
        m.handle_gesture("fist")
        m.handle_hand_frame(False, mode="arcade")
        self.assertEqual(m.last_arcade_keys, 0)
        self.assertEqual(json.loads(tx.send_line.call_args[0][0])["cmd"], "release_input")
        m.handle_gesture("fist")
        self.assertNotEqual(m.last_arcade_keys, 0)
        m.handle_hand_frame(True, mode="sandbox")
        self.assertEqual(m.last_arcade_keys, 0)

    def test_chunks_cover_every_byte(self):
        from canvas_stream import CanvasStreamer
        from unittest.mock import Mock
        tx = Mock()
        tx.send_line.return_value = {"status": "ok", "committed": True}
        source = [(i, 255-i, 35) for i in range(256)]
        st = CanvasStreamer(tx)
        for count in range(2, 17):
            tx.reset_mock()
            self.assertTrue(st.send_chunked_frame(source, count))
            parts = [json.loads(call[0][0]) for call in tx.send_line.call_args_list]
            self.assertEqual(len(parts), count)
            received = bytearray()
            for index, part in enumerate(parts):
                self.assertEqual(part["offset"], len(received))
                self.assertEqual(part["commit"], index == count - 1)
                received.extend(bytes.fromhex(part["hex"]))
            self.assertEqual(bytes(received), b"".join(map(bytes, source)))
        for n in (0, 1, -1, 17, 2.5):
            with self.assertRaises(ValueError):
                st.send_chunked_frame(source, n)

    def test_demos_require_start_confirmation(self):
        import main
        from unittest.mock import Mock, patch
        for reply in (None, {"status": "error"}, {"status": "ok", "active": True}):
            transport = Mock()
            transport.send_line.return_value = reply
            self.assertFalse(main.run_canvas_demo(transport))
            transport.send_raw_with_ack.assert_not_called()
            with patch.object(main, "CameraAdapter") as camera:
                self.assertFalse(main.run_vision_demo(transport, {}, True))
                camera.return_value.read_frame.assert_not_called()
                camera.return_value.release.assert_called_once()

    def test_binary_ack_isolated_by_owner_and_sequence(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        from unittest.mock import Mock
        tr = JetsonUartTransport()
        tr.is_connected = True
        tr.ser = Mock()
        sent = [threading.Event(), threading.Event()]
        pending = iter(sent)

        def write(packet):
            next(pending).set()
            return len(packet)

        def frame(owner):
            return pack_binary_frame(BIN_FULL_FRAME, 1, bytes(768), session_id=owner)

        def respond(owner, ok):
            tr._dispatch_line(json.dumps({
                "type": "bin_frame", "frame_id": 1, "frame_owner": frame(owner)[16:52].hex(),
                "status": "ok" if ok else "error", "committed": ok,
            }))

        tr.ser.write.side_effect = write
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(tr.send_raw_with_ack, frame("A"), 1, 2)
            self.assertTrue(sent[0].wait(1))
            second = pool.submit(tr.send_raw_with_ack, frame("B"), 1, 2)
            self.assertTrue(sent[1].wait(1))
            respond("A", False)
            self.assertFalse(first.result()["committed"])
            respond("A", False)  # delayed old ACK
            self.assertFalse(second.done())
            respond("B", True)
            self.assertTrue(second.result()["committed"])
        self.assertFalse(tr._request_events)
        self.assertFalse(tr._pending_requests)

    def test_uart_cleanup(self):
        from unittest.mock import Mock
        tr = JetsonUartTransport(simulate=True)
        tr.connect()
        for _ in range(3000):
            tr.send_line('{"cmd":"ping"}', wait_reply=True)
        self.assertFalse(tr._request_events)
        tr.simulate = False
        tr.ser = Mock()
        tr.ser.write.return_value = 1
        self.assertIsNone(tr.send_line('{"cmd":"ping"}', wait_reply=True))
        self.assertFalse(tr._request_events)
        self.assertFalse(tr.is_connected)
        tr.is_connected = tr._running = True
        tr.ser.read.side_effect = OSError("disconnected")
        tr._reader_loop()
        self.assertFalse(tr._running or tr.is_connected)


class TestCanvasStreamerAck(unittest.TestCase):
    def test_uart_transport_alias(self):
        from uart_transport import UartTransport, JetsonUartTransport
        self.assertIs(UartTransport, JetsonUartTransport)

    def test_streamer_ack_distinction(self):
        from canvas_stream import CanvasStreamer

        class FakeTransport:
            def __init__(self, reply):
                self.reply = reply
            def send_raw_with_ack(self, pkt, expected_frame_seq, timeout=1.0):
                return self.reply
            def send_line(self, line, wait_reply=True, timeout=1.0):
                return self.reply

        # When overridden by user manual control
        tr_overridden = FakeTransport({"status": "ok", "committed": True, "displayed": False, "mode_overridden": True})
        st1 = CanvasStreamer(tr_overridden)
        dummy_colors = [(0, 0, 0)] * 256
        ok1 = st1.send_binary_frame(dummy_colors, auto_mode=True, require_displayed=False)
        self.assertTrue(ok1)
        self.assertTrue(st1.is_committed)
        self.assertFalse(st1.is_displayed)
        self.assertTrue(st1.is_overridden)

        # When actively rendered to matrix
        tr_displayed = FakeTransport({"status": "ok", "committed": True, "displayed": True, "mode_overridden": False})
        st2 = CanvasStreamer(tr_displayed)
        ok2 = st2.send_binary_frame(dummy_colors, auto_mode=True, require_displayed=True)
        self.assertTrue(ok2)
        self.assertTrue(st2.is_displayed)
        self.assertFalse(st2.is_overridden)

    def test_streamer_lifecycle_start_and_stop(self):
        from canvas_stream import CanvasStreamer

        class ScriptedTransport:
            def __init__(self):
                self.lines_sent = []
                self.raw_sent = []
            def send_line(self, line, wait_reply=True, timeout=1.0):
                self.lines_sent.append(line)
                parsed = json.loads(line)
                act = parsed.get("action")
                if act == "start":
                    return {"status": "ok", "active": True, "session_id": parsed.get("session_id", "")}
                elif act == "ping":
                    return {"status": "ok", "active": True}
                elif act == "stop":
                    return {"status": "ok", "session_state": "stopped"}
                return {"status": "ok"}
            def send_raw_with_ack(self, pkt, expected_frame_seq, timeout=1.0):
                self.raw_sent.append(pkt)
                return {"status": "ok", "type": "bin_frame", "frame_id": expected_frame_seq, "committed": True, "displayed": True}

        tr = ScriptedTransport()
        st = CanvasStreamer(tr)
        # 1. Start session
        started = st.start(session_id="test_sess_01", initial_seq=10, heartbeat_interval=0.2)
        self.assertTrue(started)
        self.assertTrue(st.session_active)
        self.assertEqual(st.frame_seq, 10)

        # 2. Send full frame using 768-byte bytes object (as in handoff doc)
        raw_red = bytes([255, 0, 0] * 256)
        ok_frame = st.send_full_frame(raw_red, auto_mode=True)
        self.assertTrue(ok_frame)
        self.assertEqual(st.frame_seq, 11)
        self.assertTrue(st.is_committed)
        self.assertTrue(st.is_displayed)

        # 3. Stop session
        stopped = st.stop()
        self.assertTrue(stopped)
        self.assertFalse(st.session_active)

    def test_streamer_start_failure_rejected(self):
        from canvas_stream import CanvasStreamer

        class FailingTransport:
            def send_line(self, line, wait_reply=True, timeout=1.0):
                return {"status": "error", "error": "session_rejected", "active": False}

        st = CanvasStreamer(FailingTransport())
        started = st.start(session_id="fail_sess")
        self.assertFalse(started)
        self.assertFalse(st.session_active)

    def test_send_full_frame_accepts_bytes_and_list(self):
        from canvas_stream import CanvasStreamer

        class EchoTransport:
            def send_raw_with_ack(self, pkt, expected_frame_seq, timeout=1.0):
                return {"status": "ok", "type": "bin_frame", "frame_id": expected_frame_seq, "committed": True, "displayed": True}

        st = CanvasStreamer(EchoTransport())
        # A. bytes of length 768
        self.assertTrue(st.send_full_frame(b"\x10" * 768))

        # B. list of 256 RGB tuples
        self.assertTrue(st.send_full_frame([(10, 20, 30)] * 256))

        # C. list of 768 ints
        self.assertTrue(st.send_full_frame([42] * 768))

        # D. invalid size raises ValueError
        with self.assertRaises(ValueError):
            st.send_full_frame(b"\x00" * 100)

    def test_strict_displayed_flag_no_inference(self):
        from canvas_stream import CanvasStreamer

        class NoDisplayedReplyTransport:
            def send_raw_with_ack(self, pkt, expected_frame_seq, timeout=1.0):
                # Returns status ok and committed True, but OMITS displayed!
                return {"status": "ok", "type": "bin_frame", "frame_id": expected_frame_seq, "committed": True}

        st = CanvasStreamer(NoDisplayedReplyTransport())
        # With require_displayed=True, must return False because displayed was not explicitly confirmed
        displayed_ok = st.send_full_frame(b"\x10" * 768, require_displayed=True)
        self.assertFalse(displayed_ok)
        self.assertFalse(st.is_displayed)
        self.assertTrue(st.is_committed)

    def test_stop_auto_releases_arcade_keys(self):
        from canvas_stream import CanvasStreamer

        sent_commands = []
        class CommandCollectorTransport:
            def send_line(self, cmd, wait_reply=True, timeout=1.0):
                sent_commands.append(cmd)
                return {"status": "ok", "active": False}

        st = CanvasStreamer(CommandCollectorTransport())
        st.session_active = True
        ok = st.stop()
        self.assertTrue(ok)
        self.assertFalse(st.session_active)
        # Verify arcade input down=0 was sent prior to or along with session stop
        arcade_released = any('"cmd": "arcade"' in c and '"down": 0' in c for c in sent_commands)
        self.assertTrue(arcade_released)

    def test_write_ack_requires_applied_result(self):
        from unittest.mock import Mock
        from canvas_stream import CanvasStreamer
        link = Mock()
        stream = CanvasStreamer(link)
        for write, field in ((lambda: stream.send_pixel(0, 0, 1, 2, 3), "executed"),
                             (stream.clear, "cleared")):
            for reply, expected in (({"status": "ok", field: True}, True),
                                    ({"status": "ok", field: False, "mode_overridden": True}, False),
                                    ({"status": "ok"}, False), (None, False)):
                link.send_line.return_value = reply
                self.assertIs(write(), expected)
                self.assertIs(stream.is_committed, expected)
                self.assertIs(stream.is_overridden, bool(reply and reply.get("mode_overridden")))
                self.assertIs(stream.last_reply, reply)

    def test_lost_ownership_blocks_all_canvas_writes(self):
        from unittest.mock import Mock
        from canvas_stream import CanvasStreamer
        link = Mock()
        stream = CanvasStreamer(link)
        link.send_line.return_value = {"status": "ok", "active": True, "session_id": "A",
                                       "owned_canvas": True}
        self.assertTrue(stream.start("A", heartbeat_interval=60))
        self.addCleanup(stream.stop)
        self.assertTrue(json.loads(link.send_line.call_args.args[0])["owned_canvas"])
        link.send_raw_with_ack.return_value = {"status": "ok", "committed": True}
        self.assertTrue(stream.send_full_frame(bytes(768)))
        packet = link.send_raw_with_ack.call_args.args[0]
        self.assertEqual(packet[5], 2)
        self.assertEqual(packet[16:52], b"A".ljust(36, b"\0"))
        self.assertEqual(int.from_bytes(packet[14:16], "little"), crc16_ccitt(packet[16:]))
        link.send_line.return_value = {"status": "error", "error": "invalid_session_id"}
        self.assertFalse(stream.clear())
        self.assertEqual(json.loads(link.send_line.call_args.args[0])["session_id"], "A")
        self.assertFalse(stream.session_active)
        link.reset_mock()
        self.assertFalse(stream.send_pixel(1, 2, 3, 4, 5))
        self.assertFalse(stream.clear())
        self.assertFalse(stream.send_chunked_frame([(1, 2, 3)] * 256))
        self.assertFalse(stream.send_full_frame(bytes(768)))
        self.assertEqual(stream.frame_seq, 1)
        link.send_line.assert_not_called()
        link.send_raw_with_ack.assert_not_called()

    def test_automatic_session_ownership(self):
        from canvas_stream import CanvasStreamer

        class Link:
            active = None

            def send_line(self, line, **kwargs):
                req = json.loads(line)
                sid = req["session_id"]
                if req["action"] == "start":
                    self.active = sid
                if sid != self.active:
                    return {"status": "error"}
                if req["action"] == "stop":
                    self.active = None
                return {"status": "ok", "active": bool(self.active), "session_id": sid}

        link = Link()
        first, second = CanvasStreamer(link), CanvasStreamer(link)
        try:
            self.assertTrue(first.start() and second.start())
            self.assertNotEqual(first.session_id, second.session_id)
            self.assertFalse(first.stop())
            self.assertEqual(link.active, second.session_id)
            self.assertTrue(second.stop())
        finally:
            first.stop()
            second.stop()

    def test_heartbeat_consecutive_failures_deactivates_session(self):
        from canvas_stream import CanvasStreamer

        for error, attempts in ((None, 3), ("session_expired", 1), ("invalid_session_id", 1)):
            with self.subTest(error=error):
                calls = []

                class FailingHeartbeatTransport:
                    def send_line(self, cmd, wait_reply=True, timeout=1.0):
                        request = json.loads(cmd)
                        if request["action"] == "start":
                            return {"status": "ok", "active": True, "session_id": request["session_id"]}
                        if request["action"] == "ping":
                            calls.append(cmd)
                            if error:
                                return {"status": "error", "error": error, "active": False}
                            return None
                        return {"status": "ok", "active": False}

                st = CanvasStreamer(FailingHeartbeatTransport())
                try:
                    self.assertTrue(st.start("hb_fail_test", heartbeat_interval=0.02, timeout=0.1))
                    st._heartbeat_thread.join(2)
                    self.assertFalse(st.session_active)
                    self.assertFalse(st.heartbeat_alive)
                    self.assertEqual(len(calls), attempts)
                finally:
                    st.stop()


if __name__ == "__main__":
    unittest.main()
