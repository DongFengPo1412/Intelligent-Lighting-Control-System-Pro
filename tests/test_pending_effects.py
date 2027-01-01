"""Regression tests for effects that must not outlive their request."""

import asyncio
import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))

from arcade_runner import ArcadeSession, STATE_PLAYING, STATE_TITLE
from kurisu_agent import KurisuAgent
from memory_store import MemoryCleared, MemoryStore, memory_job
from music_engine import MusicPlayer
from music_library import LibraryPlayback
from turn_scope import CommandCancelled, command_cancelled, pending_command


class MemoryWrites(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite3"
        self.store = MemoryStore(self.path)
        self.addCleanup(self.store.close)

    def test_queued_write_and_reused_executor(self):
        old = memory_job(self.store, self.store.remember)
        self.store.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.assertRaises(MemoryCleared):
                pool.submit(old, "old").result(3)
            pool.submit(self.store.remember, "new").result(3)
        self.assertEqual([item["text"] for item in self.store.list()], ["new"])

    def test_document_preparation_crosses_clear(self):
        entered, release = threading.Event(), threading.Event()
        original = self.store.embed

        def delay(text):
            if "END" in text:
                entered.set()
                self.assertTrue(release.wait(5))
            return original(text)

        with patch.object(self.store, "embed", delay), ThreadPoolExecutor(2) as pool:
            pending = pool.submit(self.store.remember_document, "a" * 1100 + "END")
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.store.list(), [])
                pool.submit(self.store.clear).result(3)
                self.store.remember("new")
            finally:
                release.set()
            with self.assertRaises(MemoryCleared):
                pending.result(3)
        reopened = MemoryStore(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual([row["text"] for row in reopened.list()], ["new"])
        self.assertEqual(reopened.search("new")[0]["text"], "new")

    def test_sql_failure_rolls_back_entire_document_and_preserves_previous_value(self):
        self.store.remember("previous")
        self.store.db.execute(
            "CREATE TRIGGER reject_tail BEFORE INSERT ON memories WHEN NEW.text LIKE '%END' "
            "BEGIN SELECT RAISE(ABORT, 'test'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.remember_document("a" * 1100 + "END")
        self.assertEqual([row["text"] for row in self.store.list()], ["previous"])

    def test_failed_clear_does_not_retire_pending_writes(self):
        self.store.remember("before")
        self.store.append_turn("user", "message")
        queued = memory_job(self.store, self.store.remember)
        self.store.db.execute(
            "CREATE TRIGGER reject_clear BEFORE DELETE ON turns "
            "BEGIN SELECT RAISE(ABORT, 'test'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.clear()
        queued("after")
        self.assertEqual({row["text"] for row in self.store.list()}, {"before", "after"})

    def test_preference_embedding_does_not_hold_chat_or_database_lock(self):
        agent = KurisuAgent(controller=SimpleNamespace(port="SIMULATION"), voice=Mock(),
                            api_base="http://127.0.0.1:1/v1", api_key="unused", memory=self.store)
        entered, release = threading.Event(), threading.Event()

        def delay(text):
            entered.set()
            self.assertTrue(release.wait(5))
            return [1.0]

        with patch.object(self.store, "embed", delay), ThreadPoolExecutor(2) as pool:
            pending = pool.submit(agent.chat, "记住以后请叫我测试员", False)
            try:
                self.assertTrue(entered.wait(3))
                pool.submit(agent.clear_memory).result(3)
            finally:
                release.set()
            self.assertEqual(pending.result(3), "")
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.recent_turns(), [])


class DelayedActions(unittest.TestCase):
    def setUp(self):
        self.controller = SimpleNamespace(port="SIMULATION")

    def test_chat_pre_stop_preserves_completed_pause_and_resume_offset(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        player.running = True
        player._full_pcm = bytes(64000)
        player.duration = 2.0
        player._position = 0.75
        attempt = player.cancel

        queue.pause()
        generation = queue.generation
        queue.stop(False, expected_attempt=attempt)
        self.assertTrue(player.paused)
        self.assertEqual(queue.generation, generation)
        with patch.object(player, "_play") as play:
            player.resume()
        self.assertEqual(play.call_args.kwargs["start_offset"], 0.75)

        queue.stop()
        self.assertFalse(player.paused)
        self.assertEqual(queue.generation, generation + 1)

    def test_chat_pre_stop_retries_outstanding_ack_even_if_paused(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        player.paused = player.stop_pending = True
        self.controller.send_json = Mock(side_effect=[False, True])
        with self.assertRaises(ConnectionError):
            queue.stop(False, expected_attempt=player.cancel)
        self.assertTrue(player.stop_pending)
        queue.stop(False, expected_attempt=player.cancel)
        self.assertFalse(player.stop_pending)
        self.assertEqual(self.controller.send_json.call_count, 2)

    def test_chat_drains_interrupted_audio_without_losing_the_pause(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        player.paused = player.stop_pending = True
        player._full_pcm = bytes(320000)
        player.duration, player._position = 10, 1.25
        attempt = player.cancel
        self.controller.send_json = Mock(side_effect=[False, False, True])
        self.controller.play_audio_pcm = Mock()
        for operation in (lambda: queue.stop(False, expected_attempt=attempt), queue.resume):
            with self.assertRaises(ConnectionError):
                operation()
            self.assertTrue(player.stop_pending and player.paused)
            self.assertEqual(player.position, 1.25)
            self.controller.play_audio_pcm.assert_not_called()
        queue.stop(False, expected_attempt=attempt)
        self.assertEqual(self.controller.send_json.call_count, 3)
        self.assertFalse(player.stop_pending)
        self.assertTrue(player.paused)
        self.assertEqual(player.position, 1.25)
        queue.stop(False)
        self.assertFalse(player.paused)

    def test_cancel_before_pcm_release_preserves_only_the_paused_source(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                player = MusicPlayer(self.controller)
                queue = LibraryPlayback(None, player)
                original = bytes(320000)
                player._full_pcm = original
                player.paused = True
                player.duration, player._position = 10, 1.25
                queue.current, queue.queue, queue.cursor = {"id": "a"}, ["a", "b"], 0
                cancel = threading.Event()
                self.controller.set_mode = Mock(return_value=True)
                self.controller._voice_listener = SimpleNamespace(
                    is_listening=True, is_paused=False, music_wake_ready=True,
                    pause=Mock(), resume=cancel.set,
                )
                self.controller.play_audio_pcm = Mock()
                with pending_command(cancel), self.assertRaises(CommandCancelled):
                    if replace:
                        with patch("music_engine.decode_audio", return_value=bytes(64000)):
                            queue.play_upload(b"replacement", fluid=False)
                    else:
                        queue.resume()
                self.controller.play_audio_pcm.assert_not_called()
                self.assertFalse(player.running)
                self.assertTrue(player.paused and player.visual_fluid)
                self.assertIsNone(player.display_owner)
                self.assertIs(player._full_pcm, original)
                self.assertEqual((player.position, player.duration), (1.25, 10))
                self.assertEqual((queue.current["id"], queue.queue, queue.cursor, queue.generation),
                                 ("a", ["a", "b"], 0, 0))
                self.controller._voice_listener = None
                sent = threading.Event()
                self.controller.play_audio_pcm.side_effect = lambda *a, **kw: sent.set() or True
                try:
                    queue.resume()
                    self.assertTrue(sent.wait(4))
                    self.assertEqual(len(self.controller.play_audio_pcm.call_args.args[0]), 280000)
                finally:
                    queue.stop(False)
                self.assertFalse(player.paused)
                queue.detach()
                self.assertFalse(player._full_pcm)

    def test_rejected_stop_cannot_be_converted_back_to_pause(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        self.controller.port = "MOCK"
        self.controller.send_json = Mock(side_effect=[False, False, False, True])
        self.controller.play_audio_pcm = Mock()
        player.running = True
        player._full_pcm = bytes(320000)
        player.duration, player._position = 10, 1.25
        for operation in (queue.stop, queue.resume, queue.pause):
            with self.assertRaises(ConnectionError):
                operation()
            self.assertTrue(player.stop_pending and player._explicit_stop)
            self.assertFalse(player.running or player.paused)
            self.controller.play_audio_pcm.assert_not_called()
        with self.assertRaises(ValueError):
            queue.pause()
        self.assertFalse(player.stop_pending or player.paused)
        self.assertEqual(self.controller.send_json.call_count, 4)
        with patch.object(player, "_play") as play:
            player.resume()
        self.assertEqual(play.call_args.kwargs["start_offset"], 0.0)

    def test_query_distinguishes_upload_catalog_pending_and_inactive(self):
        from music_commands import MusicCommands

        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        commands = MusicCommands(None, queue)
        player._full_pcm = bytes(320000)
        player.duration = 10
        for track in (None, {"title": "Alpha", "artist": "Beta"}):
            queue.current = track
            label = "Beta - Alpha" if track else "临时上传"
            for running, paused, pending, expected in (
                (True, False, False, "正在播放"),
                (False, True, False, "已暂停"),
                (False, True, True, "未确认"),
                (False, False, True, "未确认"),
                (False, False, False, "没有正在播放"),
            ):
                player.running, player.paused, player.stop_pending = running, paused, pending
                before = queue.status()
                reply = commands.handle("这是什么歌？")
                self.assertIn(expected, reply["reply"])
                if not pending and (running or paused):
                    self.assertIn(label, reply["reply"])
                else:
                    self.assertNotIn(label, reply["reply"])
                self.assertFalse(reply["speak"])
                self.assertEqual(queue.status(), before)

    def test_pre_stop_cannot_retire_a_replacement(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        old = player.cancel
        player.cancel = threading.Event()
        queue.current = {"id": "new"}
        queue.queue = ["new"]
        with patch.object(player, "stop") as stop:
            queue.stop(False, expected_attempt=old)
            stop.assert_not_called()
            self.assertEqual(queue.generation, 0)
            self.assertEqual(queue.queue, ["new"])
            self.assertEqual(queue.current["id"], "new")
            queue.stop(False)
            stop.assert_called_once()
            self.assertEqual(queue.generation, 1)

    def test_cancellation_at_inner_playback_lock(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        cancel = threading.Event()
        lock = Mock()
        lock.__enter__ = Mock(side_effect=cancel.set)
        lock.__exit__ = Mock(return_value=False)
        with patch.object(player, "operations", lock), pending_command(cancel):
            with self.assertRaises(CommandCancelled):
                queue.stop(False, expected_attempt=player.cancel)
        self.assertFalse(player.cancel.is_set())
        self.assertEqual(queue.generation, 0)

    def test_confirm_committed_stop_even_after_chat_cancellation(self):
        player = MusicPlayer(self.controller)
        queue = LibraryPlayback(None, player)
        cancel = threading.Event()
        player.stop_pending = True

        def confirm(payload):
            cancel.set()
            self.assertEqual(payload, {"cmd": "audio_abort"})
            self.assertFalse(command_cancelled())
            return True

        self.controller.send_json = confirm
        with pending_command(cancel):
            queue.stop(False, expected_attempt=player.cancel)
            self.assertTrue(command_cancelled())
        self.assertFalse(player.stop_pending)
        self.assertTrue(player.cancel.is_set())

    def test_selection_and_start_have_separate_commit_points(self):
        session = ArcadeSession(self.controller)
        session.select_game(41)
        session.start()
        session.keys_down, session.keys_pressed = 1, 2
        original = session.current_cartridge
        selection = session.selection
        cancel = threading.Event()
        cancel.set()
        with pending_command(cancel):
            self.assertEqual(session.select_game(33)["error"], "turn_cancelled")
        self.assertIs(session.current_cartridge, original)
        self.assertEqual((session.keys_down, session.keys_pressed), (1, 2))
        self.assertEqual(session.selection, selection)
        receipt = session.select_game(33)["game_status"]
        with pending_command(cancel):
            self.assertEqual(session.start(expected_game=receipt)["error"], "turn_cancelled")
        self.assertEqual(session.status["state"], STATE_TITLE)
        self.assertEqual(session.selection, selection + 1)
        self.assertEqual(session.start(expected_game=receipt)["game_status"]["state"], STATE_PLAYING)


class PreStopWorker(unittest.IsolatedAsyncioTestCase):
    async def test_replacement_cancels_pre_stop_before_queue_lock_returns(self):
        import web_server as web

        player = MusicPlayer(SimpleNamespace(port="SIMULATION"))
        player.running = True
        queue = LibraryPlayback(None, player)
        entered, release = threading.Event(), threading.Event()
        original = queue.stop

        def waiting(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test gate")
            return original(*args, **kwargs)

        api = SimpleNamespace(music=player, playback=queue)
        agent = SimpleNamespace(chat=lambda *a, **kw: "ok")
        with patch.multiple(web, agent=agent, listener=None, pro_api=api,
                            chat_lock=asyncio.Lock(), shutting_down=False,
                            active_chat_turn_task=None, active_chat_turn_cancel=None), \
                patch.object(queue, "stop", waiting):
            old = asyncio.create_task(web.run_chat("打开蓝灯"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                new = asyncio.create_task(web.run_chat("不要暂停播放音乐"))
                await asyncio.sleep(0)
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await old
            self.assertEqual((await new)["reply"], "ok")
            self.assertTrue(player.running)
            self.assertFalse(player.cancel.is_set())
            self.assertEqual(queue.generation, 0)
