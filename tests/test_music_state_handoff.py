"""Deterministic music handoffs. No audio devices, sockets or user library."""

import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))

from advanced_api import ProApi
from music_commands import MusicCommands
from music_engine import MusicPlayer
from music_library import LibraryPlayback
from voice_listener import VoiceListener


class MusicHandoff(unittest.TestCase):
    def setUp(self):
        self.ctl = SimpleNamespace(port="MOCK", _mic_enabled=True, audio_connected=True)
        self.player = MusicPlayer(self.ctl)
        self.queue = LibraryPlayback(None, self.player)
        self.api = ProApi.__new__(ProApi)
        self.api.controller, self.api.music, self.api.playback = self.ctl, self.player, self.queue
        self.api.library = SimpleNamespace(status=lambda: {})
        self.player.running = True

    def test_first_write_changes_status_without_changing_track(self):
        commands = MusicCommands(None, self.queue)
        attempt = self.player.cancel
        for sent, expected in [(None, "准备"), (0, "准备"), (1024, "发送")]:
            if sent is not None:
                attempt.record_sent(sent)
            reply = commands.handle("这是什么歌？")
            self.assertIn(expected, reply["reply"])
            self.assertIn("临时上传", reply["reply"])
            self.assertFalse(reply["speak"])
            self.assertIs(self.player.cancel, attempt)
            self.assertFalse(attempt.is_set())

    def test_poll_does_not_wait_for_queue_commit_or_mix_sources(self):
        self.queue.current = {"id": "A", "title": "Alpha"}
        self.queue.queue = ["A"]
        with ThreadPoolExecutor(1) as pool:
            with self.queue.operations:
                self.player.duration = 10
                result = pool.submit(self.api.music_status).result(timeout=2)
                self.assertIsNone(result["current"])
                self.assertIsNone(result["music_attempt"])
                self.assertEqual(result["queue_count"], 0)
                self.assertTrue(result["transitioning"])
                self.queue._clear_queue()
        result = self.api.music_status()
        self.assertFalse(result["transitioning"])
        self.assertEqual(result["duration"], 10)
        self.assertIsNone(result["current"])

    def test_command_reports_its_own_position_before_next_queue_owner(self):
        entered = threading.Event()

        def next_command():
            entered.set()
            with self.queue.operations:
                self.player._position = 0

        with ThreadPoolExecutor(1) as pool:
            def pause():
                self.player.running = False
                self.player.paused = True
                self.player.duration = 3
                self.player._position = 1.25
                pool.submit(next_command)
                self.assertTrue(entered.wait(2))

            result = self.api._music_command(pause)
        self.assertFalse(result["transitioning"])
        self.assertTrue(result["paused"])
        self.assertEqual(result["position"], 1.25)
        self.assertEqual(self.player.position, 0)

    def test_pause_retry_and_seek_at_both_endpoints(self):
        for pos in (0, 0.5, 1):
            with self.subTest(pos=pos):
                p = MusicPlayer(self.ctl)
                q = LibraryPlayback(None, p)
                p.running, p.duration, p._position = True, 1, pos
                p._full_pcm = bytes(32000)
                self.ctl.send_json = Mock(side_effect=[False, False, True])
                self.ctl.play_audio_pcm = Mock()
                self.ctl.set_mode = Mock(return_value=False)
                with self.assertRaises(ConnectionError):
                    q.pause()
                with self.assertRaises(ConnectionError):
                    q.seek(0.25)
                self.assertTrue(p.stop_pending)
                q.seek(0.25)
                self.assertTrue(p.paused)
                self.assertFalse(p.stop_pending or p.running)
                self.assertEqual(p.position, 0.25)
                self.ctl.play_audio_pcm.assert_not_called()
                self.ctl.set_mode.assert_not_called()

    def test_wake_requires_live_capture_ack(self):
        listener = VoiceListener.__new__(VoiceListener)
        self.ctl._voice_listener = listener
        listener.controller = self.ctl
        listener.is_listening = listener.music_wake_ready = True
        listener._stop_event = threading.Event()
        listener._session_generation = 1
        for case in ("refused", "timeout", "session", "replaced", "ok"):
            def mic(enable):
                if case == "timeout":
                    raise TimeoutError()
                if case == "session":
                    listener._session_generation += 1
                if case == "replaced":
                    self.player.cancel = type(self.player.cancel)()
                return case != "refused"

            self.ctl.enable_mic = mic
            listener.resume()
            self.assertEqual(listener._music_monitor, case == "ok")
            self.assertEqual(self.api.music_status()["voice_wake"], case == "ok")
        self.ctl.audio_connected = False
        self.assertFalse(self.api.music_status()["voice_wake"])
        self.assertFalse(listener._interrupt_enabled())
