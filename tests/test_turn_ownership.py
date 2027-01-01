"""Deterministic delayed completions using only simulated output and temporary memory."""
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))

from kurisu_agent import KurisuAgent
from light_controller import _manual_display
from memory_store import MemoryStore
from music_engine import MusicPlayer
from turn_scope import CommandCancelled, pending_command


class TurnOwnership(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "turns.sqlite3"
        self.memory = MemoryStore(self.db)
        self.addCleanup(self.memory.close)
        self.controller = SimpleNamespace(port="SIMULATION")
        self.agent = KurisuAgent(controller=self.controller, voice=Mock(), memory=self.memory,
                                 api_base="http://127.0.0.1:1/v1", api_key="unused")

    def test_display_wait_does_not_steal_manual_mode(self):
        cancel = threading.Event()
        acquired = Mock()
        acquired.__enter__ = Mock(side_effect=cancel.set)
        acquired.__exit__ = Mock(return_value=False)
        hub = self.controller._vision_hub = Mock(display_lock=acquired)
        arbiter = self.controller._arbiter = Mock()
        send = Mock(return_value=True)
        with pending_command(cancel):
            self.assertFalse(_manual_display(self.controller, 1, send))
        hub.manual_mode.assert_not_called()
        arbiter.claim_user.assert_not_called()
        send.assert_not_called()
        self.assertTrue(_manual_display(self.controller, 2, send))
        send.assert_called_once_with()

    def test_music_cancel_during_decode_leaves_previous_attempt_alone(self):
        cancel = threading.Event()
        player = MusicPlayer(self.controller)
        original = player.cancel

        def decode(_):
            cancel.set()
            return bytes(3200)

        with patch("music_engine.decode_audio", decode), pending_command(cancel):
            with self.assertRaises(CommandCancelled):
                player.play(b"silent")
        self.assertIs(player.cancel, original)
        self.assertFalse(original.is_set())
        self.assertFalse(player.running)
        self.assertIsNone(player.thread)

    def test_cancelled_song_waiting_for_display_never_starts(self):
        player = MusicPlayer(self.controller)
        self.controller.set_mode = Mock(return_value=True)
        cancel = threading.Event()
        lock = Mock()
        lock.__enter__ = Mock(side_effect=cancel.set)
        lock.__exit__ = Mock(return_value=False)
        player.display_lock = lock
        with patch("music_engine.decode_audio", return_value=bytes(3200)), \
                patch.object(player, "_run") as output, pending_command(cancel):
            with self.assertRaises(CommandCancelled):
                player.play(b"silent")
        output.assert_not_called()
        self.controller.set_mode.assert_not_called()
        self.assertIsNone(player.display_owner)

    def test_cancel_during_capture_resume_does_not_release_output(self):
        cancel = threading.Event()
        self.controller.set_mode = Mock(return_value=True)
        self.controller._voice_listener = SimpleNamespace(
            is_listening=True, is_paused=False, music_wake_ready=True,
            pause=Mock(), resume=cancel.set,
        )
        player = MusicPlayer(self.controller)
        with patch("music_engine.decode_audio", return_value=bytes(3200)), \
                patch.object(player, "_run") as output, pending_command(cancel):
            with self.assertRaises(CommandCancelled):
                player.play(b"silent")
        output.assert_not_called()
        self.assertIsNone(player.display_owner)
        self.assertFalse(player.running)
        self.assertFalse(player.thread.is_alive())

    def test_clear_rejects_old_write_and_preserves_next_turn(self):
        agent = self.agent
        agent.offline_preview = True
        agent.chat("为什么会下雨？", speak=False)
        old = agent._active_turn_id
        agent.clear_memory()
        self.assertEqual(agent._finish_reply("obsolete", old), "")
        self.assertEqual(len(agent.history), 1)
        self.assertEqual(self.memory.recent_turns(), [])
        agent.chat("为什么会下雪？", speak=False)
        reopened = MemoryStore(self.db)
        self.addCleanup(reopened.close)
        turns = reopened.recent_turns()
        self.assertEqual([x["role"] for x in turns], ["user", "assistant"])
        self.assertEqual(turns[0]["content"], "为什么会下雪？")

    def test_old_timeout_and_timings_do_not_replace_success(self):
        agent = self.agent
        blocked, release = threading.Event(), threading.Event()
        opener = Mock()

        def fail(*args, **kwargs):
            blocked.set()
            release.wait(10)
            raise TimeoutError("old timeout")

        opener.open.side_effect = fail
        with patch("urllib.request.build_opener", return_value=opener), \
                ThreadPoolExecutor(max_workers=1) as pool:
            old = pool.submit(agent.chat, "为什么秋天会落叶？", False)
            try:
                self.assertTrue(blocked.wait(8))
                agent.chat("记住测试代号", speak=False)
                snapshot = agent.turn_snapshot()
            finally:
                release.set()
            self.assertEqual(old.result(timeout=5), "")
            self.assertEqual(agent.turn_snapshot(), snapshot)
            self.assertIsNone(snapshot["model_error"])
            opener.open.side_effect = TimeoutError("current timeout")
            agent.chat("为什么湖水是蓝色的？", speak=False)
            self.assertEqual(agent.turn_snapshot()["model_error"], "current timeout")
