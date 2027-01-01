"""Playback gesture ownership and confirmed capture, without hardware."""

import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))

from music_engine import MusicPlayer
from music_library import LibraryPlayback
from voice_listener import VoiceListener


class MusicControls(unittest.TestCase):
    def setUp(self):
        self.controller = SimpleNamespace(port="SIMULATION")
        self.player = MusicPlayer(self.controller)
        self.queue = LibraryPlayback(None, self.player)
        self.player._full_pcm = bytes(320000)
        self.player.duration = 10
        self.player.paused = True

    def test_stop_retires_gesture_even_if_attempt_does_not_change(self):
        self.player._play = Mock()
        old = self.queue.status()
        self.queue.stop()
        new = self.queue.status()
        self.assertEqual(old["music_attempt"], new["music_attempt"])
        with self.assertRaisesRegex(ValueError, "定位未执行"):
            self.queue.seek(6, old["seek_token"])
        self.player._play.assert_not_called()
        self.queue.seek(6, new["seek_token"])
        self.assertEqual(self.player._play.call_args.kwargs["start_offset"], 6)

    def test_waiting_gesture_checks_actual_owner_after_lock(self):
        self.player._play = Mock()
        queued = threading.Event()
        token = self.queue.status()["seek_token"]

        def seek():
            queued.set()
            self.queue.seek(6, token)

        with ThreadPoolExecutor(1) as pool:
            with self.queue.operations:
                result = pool.submit(seek)
                self.assertTrue(queued.wait(2))
                self.player.cancel = type(self.player.cancel)()
                self.player.duration = 4
            with self.assertRaisesRegex(ValueError, "定位未执行"):
                result.result(timeout=2)
        self.assertEqual(self.player.position, 0)
        self.player._play.assert_not_called()

    def test_pause_and_rejected_decode_preserve_gesture(self):
        token = self.queue.status()["seek_token"]
        self.queue.pause()
        with patch("music_engine.decode_audio", side_effect=ValueError("bad audio")):
            with self.assertRaisesRegex(ValueError, "bad audio"):
                self.queue.play_upload(b"invalid", True)
        self.queue.seek(6, token)
        self.assertEqual(self.player.position, 6)
        self.queue.seek(2)
        self.assertEqual(self.player.position, 2)
        self.assertTrue(self.player.paused)
        self.assertFalse(self.player.running)
        self.assertIsNone(self.player.thread)

    def test_refused_stop_invalidates_drag_but_a_new_seek_still_drains(self):
        p = self.player
        self.controller.port = "MOCK"
        self.controller.send_json = Mock(side_effect=[False, False, True])
        self.controller.set_mode = Mock(return_value=False)
        p.running, p.paused = True, False
        old = self.queue.status()["seek_token"]
        with self.assertRaises(ConnectionError):
            self.queue.stop()
        with self.assertRaisesRegex(ValueError, "定位未执行"):
            self.queue.seek(6, old)
        self.assertEqual(self.controller.send_json.call_count, 1)
        fresh = self.queue.status()["seek_token"]
        with self.assertRaises(ConnectionError):
            self.queue.seek(6, fresh)
        self.assertTrue(p.stop_pending)
        self.controller.set_mode.assert_not_called()
        with self.assertRaisesRegex(ConnectionError, "rejected music mode"):
            self.queue.seek(6, fresh)
        self.assertFalse(p.stop_pending)
        self.assertEqual(self.controller.send_json.call_count, 3)
        self.controller.set_mode.assert_called_once()

    def test_wake_guidance_requires_current_capture(self):
        listener = VoiceListener.__new__(VoiceListener)
        ctl = self.controller
        listener.controller = ctl
        ctl._voice_listener = listener
        ctl._network_audio = SimpleNamespace(closed=threading.Event())
        ctl.audio_connected = ctl._mic_enabled = True
        listener._session_generation = 1
        listener.is_listening = True
        listener.is_paused = False
        listener._stop_event = threading.Event()
        listener.wake_detector = listener.whisper_model = object()
        listener.is_healthy = lambda: True
        ctl.enable_mic = Mock(side_effect=[True, True, False])
        listener._enable_capture()
        self.assertTrue(listener.wake_available())
        ctl._network_audio.closed = threading.Event()
        self.assertFalse(listener.wake_available())
        listener._enable_capture()
        self.assertTrue(listener.wake_available())
        listener._session_generation += 1
        self.assertFalse(listener.wake_available())
        listener._enable_capture()
        self.assertFalse(listener.wake_available())
