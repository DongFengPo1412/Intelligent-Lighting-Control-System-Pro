"""Catalog, queue and spoken requests with generated files and fake devices."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))
from music_library import MusicLibrary, LibraryPlayback
from music_commands import MusicCommands, parse_music_request
from music_engine import MusicPlayer, decode_audio, decode_av


class Device:
    port = "TEST"

    def __init__(self):
        self.mode = 17
        self.playback_started_at = None
        self.playback_cancel = threading.Event()
        self.played = []
        self.started = threading.Event()
        self.peaks, self.energies = [], []

    def set_mode(self, mode):
        self.mode = mode
        return True

    def frame(self):
        return {"mode": self.mode}

    def send_json(self, command):
        return True

    def play_audio_pcm(self, pcm, cancelled=None):
        self.playback_cancel.clear()
        self.playback_started_at = time.monotonic()
        self.played.append(len(pcm))
        self.started.set()
        self.peaks.append(
            float(np.max(np.abs(np.frombuffer(pcm, dtype="<i2").astype(float)))) / 32768
        )
        return not self.playback_cancel.wait(len(pcm) / 32000)

    def music_features(self, *args, **kwargs):
        self.energies.append(args[0])
        return True

    def send_raw(self, line):
        return True


class LibraryContracts(unittest.TestCase):
    def setUp(self):
        tmp_base = os.environ.get("KURISU_TEST_TMP") or tempfile.gettempdir()
        self.root = Path(tempfile.mkdtemp(dir=tmp_base))
        self.music = self.root / "songs"
        self.music.mkdir()
        for name in (
            "周杰伦 - 晴天.wav",
            "周杰伦 - 稻香.wav",
            "甲 - 同名.wav",
            "乙 - 同名.wav",
        ):
            sf.write(self.music / name, np.sin(np.arange(2400) * 0.2) * 0.1, 16000)
        self.settings = self.root / "settings" / "music-library.json"
        with patch.dict(os.environ, {"KURISU_MUSIC_DIR": ""}):
            self.library = MusicLibrary(self.settings)
        self.library.configure(str(self.music))
        self.device = Device()
        self.player = MusicPlayer(self.device)
        self.queue = LibraryPlayback(self.library, self.player)
        self.commands = MusicCommands(self.library, self.queue)

    def tearDown(self):
        self.queue.stop()

    def wait_idle(self, timeout=3):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if not self.player.running and self.device.mode == 17:
                return
            time.sleep(0.01)
        self.fail("queue did not finish")

    def test_scan_search_config_persistence_and_read_only_sources(self):
        before = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in self.music.iterdir()
        }
        self.assertEqual(self.library.status()["count"], 4)
        result = self.library.search("周杰伦 的 晴天")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["title"], "晴天")
        self.assertNotIn("path", result["items"][0])
        self.assertEqual(
            self.library.search("周杰伦", offset=1, limit=1)["items"][0]["title"],
            "稻香",
        )
        with patch.dict(os.environ, {"KURISU_MUSIC_DIR": ""}):
            restored = MusicLibrary(self.settings)
        self.assertEqual(restored.root, str(self.music))
        restored.scan()
        self.assertEqual(
            restored.search("晴天")["items"][0]["id"], result["items"][0]["id"]
        )
        self.assertEqual(
            before,
            {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.music.iterdir()
            },
        )

    def test_invalid_paths_and_ids_cannot_read_other_files(self):
        with self.assertRaises(ValueError):
            self.library.configure("relative")
        with self.assertRaises(ValueError):
            self.library.configure(str(self.root / "absent"))
        with self.assertRaises(ValueError):
            self.library.path("../../outside.wav")
        self.assertEqual(self.library.status()["count"], 4)

    def test_unique_voice_request_plays_without_speaking_over_song(self):
        result = self.commands.handle("请帮我播放一首周杰伦唱的《晴天》")
        self.assertFalse(result["speak"])
        self.assertIn("晴天", result["reply"])
        self.assertTrue(self.player.running)
        self.assertEqual(self.device.mode, 30)
        self.assertEqual(self.queue.current["title"], "晴天")

    def test_play_and_resume_rejected_before_first_packet(self):
        with patch.object(self.device, "play_audio_pcm", return_value=False):
            for command in ("播放周杰伦的晴天", "继续播放"):
                result = self.commands.handle(command)
                self.player.thread.join(3)
                self.assertTrue(result["error"], result)
                self.assertFalse(result["speak"])
                self.assertIn("未确认", result["reply"])
                self.assertTrue(self.player.paused)
                self.assertEqual(self.player.position, 0)

    def test_delayed_failure_has_the_same_request_id_and_no_success_claim(self):
        release = threading.Event()
        def delay(*args, **kwargs):
            release.wait(3)
            return False
        with patch.object(self.device, "play_audio_pcm", side_effect=delay):
            try:
                result = self.commands.handle("播放周杰伦的晴天")
                self.assertIn("已提交", result["reply"])
                self.assertFalse(result["speak"])
                self.assertNotIn("已启用", result["reply"])
            finally:
                release.set()
            self.player.thread.join(3)
            state = self.queue.status()
            self.assertEqual(result["music_attempt"], state["music_attempt"])
            self.assertIn("not confirmed", state["error"])
            other = self.commands.handle("继续播放")
            self.assertNotEqual(other["music_attempt"], result["music_attempt"])

    def test_abort_rejection_blocks_replacement_and_retries_before_new_pcm(self):
        first, other = self.library.tracks[:2]
        for action in ("pause", "stop", "switch", "seek"):
            with self.subTest(action=action), patch("music_engine.decode_audio", return_value=bytes(8 * 32000)):
                self.device.started.clear()
                self.queue.play(first["id"])
                self.assertTrue(self.device.started.wait(3))
                previous = self.player.thread
                with patch.object(self.device, "send_json", return_value=False) as abort:
                    if action in ("pause", "stop"):
                        result = self.commands.handle("暂停音乐" if action == "pause" else "停止音乐")
                        self.assertTrue(result["error"])
                        self.assertFalse(result["speak"])
                        self.assertIn("未确认", result["reply"])
                    else:
                        with self.assertRaises(ConnectionError):
                            self.queue.play(other["id"]) if action == "switch" else self.queue.seek(2)
                    self.assertTrue(self.queue.status()["stop_pending"])
                    for text in ("这是什么歌？", "顺序播放", "播放不存在的歌"):
                        self.assertFalse(self.commands.handle(text)["speak"], text)
                    self.assertFalse(previous.is_alive())
                    for retry in (self.queue.pause, self.queue.resume, lambda: self.queue.seek(1),
                                  lambda: self.queue.play(other["id"])):
                        with self.assertRaises(ConnectionError):
                            retry()
                    self.assertIs(previous, self.player.thread)
                    self.assertEqual(self.queue.current["id"], first["id"])
                    abort.assert_called_with({"cmd": "audio_abort"})
                self.queue.play(other["id"])
                self.assertFalse(self.queue.status()["stop_pending"])
                self.assertIsNone(self.player.error)
                self.queue.stop()

    def test_detach_after_abort_timeout_drops_pcm_but_retains_stop_barrier(self):
        first = self.library.tracks[0]["id"]
        self.queue.play(first, single=True)
        self.assertTrue(self.device.started.wait(3))
        with patch.object(self.device, "send_json", side_effect=TimeoutError("no ACK")):
            with self.assertRaises(ConnectionError):
                self.queue.detach()
            self.assertFalse(self.queue.current or self.player._full_pcm or self.player.paused)
            self.assertTrue(self.player.stop_pending)
            with self.assertRaises(ConnectionError):
                self.queue.play(first)
        self.queue.stop()
        self.assertFalse(self.player.stop_pending)

    def test_delayed_speech_cannot_outlive_a_music_stop_or_retry(self):
        for retry_first in (False, True):
            with self.subTest(retry_first=retry_first):
                ctrl, client, player, queue = self._wifi_playback()
                sent = []
                started = threading.Event()

                def music(pcm, *args, cancelled):
                    started.set()
                    return not cancelled.wait(3)

                def speech():
                    # First synthesis is outside the transport lock. Interleave
                    # a web song request and a failed stop before it returns.
                    queue.play(self.library.tracks[0]["id"], single=True)
                    self.assertTrue(started.wait(3))
                    with self.assertRaises(ConnectionError):
                        queue.stop()
                    self.assertTrue(player.stop_pending)
                    if retry_first:
                        queue.stop()
                        self.assertFalse(player.stop_pending)
                    yield bytes(32)

                def status(_):
                    count = sum(map(len, sent)) // 2
                    return dict(status="ok", audio_rx=count, audio_played=count,
                                audio_dropped=0, audio_errors=0)

                ctrl.command_result = status
                client._send = lambda kind, chunk: sent.append(chunk)
                turn = threading.Event()
                with patch.object(client, "play", side_effect=music), \
                        patch.object(client, "abort", side_effect=[False, True]):
                    try:
                        self.assertFalse(ctrl.play_audio_stream(speech(), cancelled=turn))
                        self.assertTrue(client.cancelled.is_set())
                        self.assertEqual(sent, [])
                        self.assertFalse(turn.is_set())
                    finally:
                        if player.stop_pending:
                            queue.stop()
                self.assertTrue(ctrl.play_audio_stream(iter([bytes(64)])))
                self.assertEqual(sent, [bytes(64)])

    def test_stop_during_stream_connect_keeps_the_transport_cancelled(self):
        ctrl, client, player, _ = self._wifi_playback()
        calls = []

        def connect():
            calls.append("connect")
            if len(calls) == 2:  # After acquiring the PCM lock
                player.stop_pending = True
                client.cancelled.set()
            return True

        client.connect = connect
        client._send = lambda *_: self.fail("stale speech was sent")
        try:
            self.assertFalse(ctrl.play_audio_stream(iter([bytes(32)])))
            self.assertTrue(client.cancelled.is_set())
            self.assertFalse(client.play_lock.locked())
        finally:
            player.stop_pending = False

    def test_usb_join_retains_the_speech_attempt_until_first_write(self):
        ctrl, _, player, queue = self._wifi_playback()
        ctrl.audio_transport = "usb"
        ctrl._network_audio = None
        ctrl.is_connected = True
        sent = []
        ctrl.ser = types.SimpleNamespace(write=sent.append, is_open=True, close=lambda: None)

        def speech():
            yield bytes(32)
            queue.play(self.library.tracks[0]["id"], single=True)
            queue.stop()
            yield bytes(32)

        # Use a silent worker. The new song has already stopped by the time
        # the buffered USB utterance is ready, but its identity has changed.
        with patch.object(player, "_run"):
            self.assertFalse(ctrl.play_audio_stream(speech()))
        self.assertEqual(sent, [])
        self.assertFalse(player.stop_pending)

    def test_music_wake_retries_failed_stop_before_next_play(self):
        from voice_listener import VoiceListener

        ctrl, client, player, queue = self._wifi_playback()
        listener = VoiceListener.__new__(VoiceListener)
        listener.controller = ctrl
        listener._stop_event = threading.Event()
        listener._work_lock = threading.Lock()
        listener.is_listening = listener.is_paused = True
        listener._music_monitor = listener._music_suspended = True
        listener.is_awake = listener.duplex = listener._barge_woke = False
        listener._barge_pending = None
        listener._barge_audio = bytearray()
        listener._active_turn_id = 0
        listener.resume = lambda: None
        listener._update_board_led = lambda *_: None
        listener.wake_detector = object()
        listener._probe_wake = lambda *a, **k: "助手"
        listener.whisper_model = types.SimpleNamespace(
            transcribe=lambda *a, **k: ([types.SimpleNamespace(text="助手")], None)
        )
        started = threading.Event()
        calls = []
        def play(pcm, *args, cancelled):
            calls.append("audio")
            started.set()
            return not cancelled.wait(3)
        def abort():
            calls.append("abort")
            return calls.count("abort") >= 3

        first, second = self.library.tracks[:2]
        with patch.object(client, "play", side_effect=play), patch.object(client, "abort", side_effect=abort):
            queue.play(first["id"])
            self.assertTrue(started.wait(3))
            ctrl._voice_listener = listener
            listener._check_barge(bytes(3200))
            player.thread.join(2)
            self.assertFalse(player.thread.is_alive())
            self.assertTrue(queue.status()["stop_pending"])
            self.assertFalse(listener.is_awake or listener._barge_pending)
            self.assertFalse(ctrl.play_audio_stream(iter([bytes(32)])))
            self.assertFalse(ctrl.play_audio_pcm(bytes(32)))
            self.assertFalse(ctrl.play_beep())
            with self.assertRaises(ConnectionError):
                queue.play(second["id"])
            self.assertEqual(calls, ["audio", "abort", "abort"])
            self.assertEqual(queue.current["id"], first["id"])
            ctrl._voice_listener = None
            started.clear()
            queue.play(second["id"])
            self.assertTrue(started.wait(3))
            self.assertEqual(calls, ["audio", "abort", "abort", "abort", "audio"])
            self.assertFalse(player.stop_pending)
            queue.stop()

    def test_wake_ignores_superseded_attempt_and_never_blocks_a_manual_stop(self):
        first, second = self.library.tracks[:2]
        with patch("music_engine.decode_audio", return_value=bytes(8 * 32000)):
            self.queue.play(first["id"])
            previous = self.player.cancel
            self.queue.play(second["id"])
            self.assertFalse(self.player.interrupt_for_wake(previous))
            with self.player.operations:
                result = []
                worker = threading.Thread(target=lambda: result.append(
                    self.player.interrupt_for_wake(self.player.cancel)))
                worker.start()
                worker.join(1)
                self.assertEqual(result, [False])
            self.assertFalse(self.player.cancel.is_set())
            self.assertTrue(self.player.interrupt_for_wake(self.player.cancel))
            self.assertFalse(self.player.stop_pending)
            self.assertTrue(self.player.cancel.is_set())

    def test_wifi_stop_requires_fence_ack_and_drain(self):
        ctrl, client, player, queue = self._wifi_playback()
        started = threading.Event()
        commands = []
        def hold(pcm, *args, cancelled):
            started.set()
            return not cancelled.wait(3)
        def barrier(kind, marker):
            self.assertEqual(kind, 5)
            self.assertFalse(player.thread.is_alive())
            commands.append("echo")
            client._barriers[marker].set()
        def command(payload):
            commands.append(payload["cmd"])
            return dict(status="ok", audio_rx=4, audio_played=4, audio_dropped=0, audio_errors=0)
        client._send = barrier
        with patch.object(client, "play", side_effect=hold), patch.object(ctrl, "send_json") as raw:
            queue.play(self.library.tracks[0]["id"], single=True)
            self.assertTrue(started.wait(3))
            with patch.object(ctrl, "command_result", return_value={"status": "error"}):
                with self.assertRaises(ConnectionError):
                    queue.pause()
            self.assertTrue(player.stop_pending)
            self.assertEqual(client.last_error, "audio_abort_not_acknowledged")
            ctrl.command_result = command
            queue.pause()
            self.assertEqual(commands[:4], ["echo", "echo", "audio_abort", "status"])
            self.assertFalse(player.stop_pending)
            self.assertTrue(player.paused)
            self.assertFalse(client._barriers or client.play_lock.locked())
            raw.assert_not_called()

    def test_usb_rejects_missing_audio_counters_before_and_after_write(self):
        ctrl, _, _, _ = self._wifi_playback()
        ctrl.audio_transport, ctrl._network_audio, ctrl.is_connected = "usb", None, True
        sent = []
        ctrl.ser = types.SimpleNamespace(write=lambda packet: sent.append(packet) or len(packet),
                                         is_open=True, close=lambda: None, flush=lambda: None)
        partial = dict(status="ok", audio_rx=0, audio_played=0)
        full = dict(partial, audio_dropped=0, audio_errors=0)
        ctrl.command_result = lambda _: partial
        self.assertFalse(ctrl.play_audio_pcm(bytes(128)))
        self.assertEqual(sent, [])
        ctrl.command_result = lambda _: dict(partial, audio_rx=64, audio_played=64) if sent else full
        self.assertFalse(ctrl.play_audio_pcm(bytes(128)))
        self.assertEqual(len(sent), 1)
        self.assertEqual(ctrl.last_audio_error, "audio_counters_invalid")

    def test_usb_final_read_retries_only_busy_without_replaying(self):
        ctrl, _, _, _ = self._wifi_playback()
        ctrl.audio_transport, ctrl._network_audio, ctrl.is_connected = "usb", None, True
        before = dict(status="ok", audio_rx=0, audio_played=0, audio_dropped=0, audio_errors=0)
        after = dict(before, audio_rx=64, audio_played=64)
        busy = dict(status="error", error="telemetry_busy")
        for final, expected in ((after, True), (dict(after, audio_played=63), False),
                                (dict(status="error", error="disconnected"), False)):
            sent = []
            ctrl.ser = types.SimpleNamespace(write=lambda packet: sent.append(packet) or len(packet),
                                             is_open=True, close=lambda: None, flush=lambda: None)
            replies = iter((before, busy, busy, final))
            ctrl.command_result = lambda _: next(replies)
            self.assertEqual(ctrl.play_audio_pcm(bytes(128)), expected)
            self.assertEqual(len(sent), 1)
        def cancel(_):
            if len(sent) > 1:
                ctrl.playback_cancel.set()
                return busy
            return before
        ctrl.command_result = cancel
        self.assertFalse(ctrl.play_audio_pcm(bytes(128)))
        self.assertEqual(ctrl.last_audio_error, "playback_cancelled")
        self.assertEqual(len(sent), 2)

    def test_gain_change_applies_on_resume_and_playing_seek(self):
        self.player.gain = .20
        with patch("music_engine.decode_audio", return_value=bytes(64000)), \
                patch("music_engine.process_speaker_audio", side_effect=lambda pcm, **kw: pcm) as process:
            self.queue.play(self.library.tracks[0]["id"], single=True)
            self.assertTrue(self.device.started.wait(3))
            self.player.gain = .62
            self.assertEqual([c.kwargs["gain"] for c in process.call_args_list], [.20])
            self.queue.pause()
            self.device.started.clear()
            self.queue.resume()
            self.assertTrue(self.device.started.wait(3))
            self.player.gain = .333
            self.device.started.clear()
            self.queue.seek(.5)
            self.assertTrue(self.device.started.wait(3))
            self.assertEqual([c.kwargs["gain"] for c in process.call_args_list], [.20, .62, .333])

    def test_music_headroom_does_not_attenuate_the_analysis_source(self):
        self.player.gain = 0.25
        track = self.library.tracks[0]
        self.queue.play(track["id"], single=True)
        self.wait_idle()
        self.assertLess(self.device.peaks[0], 0.026)
        self.assertGreater(max(self.device.energies), 0.25)

    def test_delayed_lookup_cannot_undo_manual_playback_changes(self):
        from concurrent.futures import ThreadPoolExecutor

        for action in ("stop", "pause", "seek", "resume", "upload", "options", "invalid"):
            with self.subTest(action=action), ThreadPoolExecutor(1) as pool:
                self.queue.stop()
                self.player._full_pcm = bytes(64000)
                self.player.duration = 2
                self.player.paused = True
                entered, release = threading.Event(), threading.Event()
                original = self.library.all_matches

                def delayed(query, **kwargs):
                    result = original(query, **kwargs)
                    if query == "晴天":
                        entered.set()
                        if not release.wait(5):
                            raise TimeoutError("pending title")
                    return result

                with patch.object(self.library, "all_matches", delayed), \
                        patch.object(self.player, "play_file") as play:
                    task = pool.submit(self.commands.handle, "播放晴天")
                    try:
                        self.assertTrue(entered.wait(3))
                        if action == "options":
                            self.queue.set_options(repeat="all")
                        elif action == "invalid":
                            with self.assertRaises(ValueError):
                                self.queue.seek(-1)
                        elif action == "seek":
                            self.queue.seek(1)
                        elif action == "upload":
                            with patch.object(self.player, "play"):
                                self.queue.play_upload(b"audio", True)
                        elif action == "resume":
                            with patch.object(self.player, "resume"):
                                self.queue.resume()
                        else:
                            getattr(self.queue, action)()
                    finally:
                        release.set()
                    reply = task.result(3)
                    expired = action not in ("options", "invalid")
                    self.assertEqual(reply["error"], expired)
                    self.assertEqual(play.call_count, 0 if expired else 1)

    def test_stale_suggestion_cannot_overwrite_another_selection(self):
        old = self.library.all_matches("周杰伦")

        def suggest(query):
            self.commands.handle("播放同名")
            return [dict(song, strong_match=False, match_score=0.8) for song in old]

        with patch.object(self.library, "suggest", suggest):
            reply = self.commands.select("unknown")
        self.assertTrue(reply["error"])
        self.assertEqual([t["title"] for t in self.queue.candidates], ["同名", "同名"])
        self.assertFalse(self.device.played)

    def test_duplicate_title_clarifies_and_spoken_choice_selects_exact_id(self):
        result = self.commands.handle("播放同名")
        self.assertIn("2 首", result["reply"])
        self.assertFalse(self.player.running)
        selected = self.queue.candidates[1]["id"]
        result = self.commands.handle("播放第2首")
        self.assertFalse(result["speak"])
        self.assertEqual(self.queue.current["id"], selected)

    def test_choice_accepts_spacing_but_not_quotes_questions_or_cancellations(self):
        for text in ("播放第 2 首", "播放 第 二 首 吧", "选第　２　首", "第2首"):
            self.assertEqual(parse_music_request(text), {"action": "choose", "number": 2}, text)
        for text in ("不要播放第 2 首", "播放第 2 首？", "“播放第 2 首”", "播放第 2 首，取消"):
            self.assertIsNone(parse_music_request(text), text)
        self.assertEqual(parse_music_request("播放《第 2 首》")["action"], "play")

    def test_pending_choice_survives_automatic_advance_and_repeat(self):
        songs = self.library.all_matches("周杰伦")
        finished = types.SimpleNamespace(join=lambda: None)
        with patch.object(self.player, "play_file"):
            for repeat, start, end in (("off", 0, 1), ("one", 1, 1), ("all", 1, 0)):
                with self.subTest(repeat=repeat):
                    self.queue.set_options(repeat=repeat)
                    self.queue.play(songs[start]["id"], scope="周杰伦")
                    self.commands.handle("播放同名")
                    choices = list(self.queue.candidates)
                    self.assertEqual(len(choices), 2)
                    self.queue._after_song(finished, self.queue.generation)
                    self.assertEqual(self.queue.current["id"], songs[end]["id"])
                    self.assertEqual(self.queue.candidates, choices)
                    self.commands.handle("播放第 2 首")
                    self.assertEqual(self.queue.current["id"], choices[1]["id"])
                    self.assertFalse(self.queue.candidates)
            self.commands.handle("播放同名")
            self.queue.step(1)
            self.assertFalse(self.queue.candidates)

    def test_negations_questions_and_light_modes_do_not_play(self):
        for text in (
            "不要播放晴天",
            "你听过晴天吗",
            "播放晴天会怎么样",
            "我很喜欢周杰伦",
            "播放音乐光环",
        ):
            self.assertIsNone(self.commands.handle(text), text)
        self.assertFalse(self.player.running)
        self.assertEqual(parse_music_request("现在放的什么歌？")["action"], "status")

    def test_question_and_quote_punctuation_precedes_music_controls(self):
        for text in ("下一首？", "暂停?", "“停止音乐”", '"播放停止"', "「继续」", "播放下一首，算了"):
            self.assertIsNone(parse_music_request(text), text)
            self.assertIsNone(self.commands.handle(text), text)
        for text, action in (("下一首！", "next"), ("暂停。", "pause"), ("停止音乐", "stop"),
                             ("取消循环", "repeat_off"), ("这是什么歌？", "status")):
            self.assertEqual(parse_music_request(text)["action"], action, text)
        self.assertEqual(parse_music_request("播放《晴天》")["query"], "晴天")

    def test_music_mentions_are_silent_without_intercepting_other_controls(self):
        for text in ("暂时不要停止音乐", "不要暂停播放音乐", "暂停一下？", "能不能继续播放音乐？",
                     "把音乐先暂停一下", "继续播放音乐，取消", "“暂停播放音乐”",
                     "能不能先暂停一下音乐？", "别唱了？", "把音乐关了？",
                     "不要暂停这首歌", "停止播放当前曲目？", "别把音乐关了",
                     "不要把音乐停了", "暂时不要音乐停一下"):
            with self.subTest(text=text):
                self.assertIsNone(parse_music_request(text))
                self.assertEqual(parse_music_request(text, include_mentions=True), {"action": "mention"})
        for text in ("暂停游戏", "继续游戏", "播放音乐光环", "你今天怎么样？", "请继续讲故事"):
            self.assertIsNone(parse_music_request(text, include_mentions=True), text)

    def test_real_asr_homophones_resolve_against_the_catalog(self):
        sf.write(self.music / "周杰伦 - 七里香.wav", np.zeros(2400), 16000)
        self.library.scan()
        result = self.commands.handle("播放周介伦，其理乡。")
        self.assertIn("七里香", result["reply"])
        self.assertFalse(result["speak"])
        self.assertEqual(self.queue.current["title"], "七里香")

    def test_homophone_collisions_still_require_clarification(self):
        sf.write(self.music / "甲 - 心雨.wav", np.zeros(2400), 16000)
        sf.write(self.music / "乙 - 新语.wav", np.zeros(2400), 16000)
        self.library.scan()
        result = self.commands.handle("播放欣雨")
        self.assertIn("2 首", result["reply"])
        self.assertFalse(self.player.running)

    def test_second_real_asr_error_has_one_strong_catalog_candidate(self):
        sf.write(self.music / "周杰伦 - 七里香.wav", np.zeros(2400), 16000)
        self.library.scan()
        result = self.commands.handle("播放逐渐人的七笔箱。")
        self.assertIn("七里香", result["reply"])
        self.assertFalse(result["speak"])

    def test_auto_advance_rejection_is_not_a_failure_of_the_previous_request(self):
        first = self.library.tracks[0]
        completed = threading.Event()
        finish = self.queue._after_song
        def observe(*args):
            finish(*args)
            completed.set()

        paths = [self.library.path(first["id"]), FileNotFoundError("next")]
        with patch.object(self.library, "path", side_effect=paths), \
                patch.object(self.queue, "_after_song", side_effect=observe):
            result = self.queue.play(first["id"])
            self.assertTrue(result["music_attempt"])
            self.assertTrue(completed.wait(3))
            state = self.queue.status()
            self.assertIsNone(self.player.error)
            self.assertEqual(self.queue.current["id"], first["id"])
            self.assertIn("自动切歌失败", state["error"])
            self.assertIsNone(state["music_attempt"])
        next_request = self.queue.play(first["id"], single=True)
        self.assertIsNone(next_request["error"])
        self.assertTrue(next_request["music_attempt"])
        self.assertNotEqual(next_request["music_attempt"], result["music_attempt"])

    def test_natural_end_advances_once_and_restores_pet(self):
        songs = self.library.all_matches("周杰伦")
        self.queue.play(songs[0]["id"], scope="周杰伦")
        self.wait_idle()
        self.assertEqual(len(self.device.played), 2)
        self.assertEqual(self.queue.cursor, 1)
        self.assertIsNone(self.queue.error)

    def test_auto_advance_keeps_a_countdown_unknown_to_the_player(self):
        from light_controller import _display_command

        first, second = self.library.all_matches("周杰伦")
        restore = self.queue._restore_display
        finished = threading.Event()

        def on_end(*args):
            restore(*args)
            finished.set()

        for source, visual, mode in (("direct", "fluid", 30), ("lost_ack", "spectrum", 15)):
            with self.subTest(source=source), patch.object(
                self.device, "set_mode", wraps=self.device.set_mode
            ) as select, patch.object(self.queue, "_restore_display", side_effect=on_end):
                finished.clear()
                with self.queue.operations:
                    self.queue.play(first["id"], scope="周杰伦", visual=visual)
                    # The board accepted a direct client command or the PC lost its ACK.
                    self.device.mode = 25
                    if source == "lost_ack":
                        _display_command(self.device, {"cmd": "countdown"}, lambda: False)
                    self.assertIs(self.player.display_owner, self.player.cancel)
                self.assertTrue(finished.wait(3))
                self.assertEqual(self.queue.current["id"], second["id"])
                self.assertIsNone(self.queue.error)
                select.assert_called_once_with(mode)
                self.assertEqual(self.device.mode, 25)
                self.assertIsNone(self.player.display_owner)

    def test_upload_ends_outside_library_repeat_after_resume_or_seek(self):
        path = self.root / "upload.wav"
        sf.write(path, np.zeros(16000), 16000)
        self.queue.set_options(repeat="one")
        for control in ("direct", "resume", "seek", "paused_seek"):
            with self.subTest(control=control):
                self.queue.play_upload(path.read_bytes(), fluid=control != "seek")
                if control in ("resume", "paused_seek"):
                    self.queue.pause()
                if control in ("seek", "paused_seek"):
                    self.queue.seek(0.8)
                if control in ("resume", "paused_seek"):
                    self.queue.resume()
                self.wait_idle()
                self.assertEqual((self.queue.queue, self.queue.cursor), ([], -1))
                self.assertEqual(self.queue.repeat, "one")
                self.assertIsNone(self.queue.error)

    def test_upload_end_keeps_later_manual_display(self):
        # Join the end callback deterministically, including its display check.
        finished = threading.Event()
        original = self.queue._after_song

        def finish(*args):
            original(*args)
            finished.set()

        with patch.object(self.queue, "_after_song", side_effect=finish):
            with self.queue.operations:
                self.queue.play_upload(next(self.music.glob("*.wav")).read_bytes(), fluid=True)
                self.device.set_mode(1)
            self.assertTrue(finished.wait(3))
        self.assertEqual(self.device.mode, 1)

    def test_busy_frame_retry_restores_only_after_a_confirmed_music_frame(self):
        busy = dict(status="error", error="telemetry_busy")
        for stop in (True, False):
            with self.subTest(stop=stop), patch.object(
                self.device, "frame", side_effect=[busy, busy, dict(status="ok", mode=30)]
            ) as frame:
                self.queue.play(self.library.tracks[0]["id"], single=True)
                if stop:
                    self.queue.stop()
                self.wait_idle()
                self.assertEqual(frame.call_count, 3)

    def test_restore_never_guesses_after_an_error_or_busy_deadline(self):
        for reply in (dict(status="error", mode=30), dict(status="error", error="telemetry_busy")):
            with self.subTest(reply=reply), patch.object(self.device, "frame", return_value=reply) as frame:
                self.queue.play(self.library.tracks[0]["id"], single=True)
                self.queue.stop()
                self.assertEqual(self.device.mode, 30)
                self.assertLessEqual(frame.call_count, 22)

    def test_delayed_frame_cannot_overwrite_manual_display(self):
        from simulator import SimulatedController

        for mode in (1, 15, 30):
            device = SimulatedController()
            player = MusicPlayer(device)
            queue = LibraryPlayback(self.library, player)
            captured, release = threading.Event(), threading.Event()
            def delayed():
                previous = device.mode
                captured.set()
                release.wait(3)
                return dict(status="ok", mode=previous)
            with self.subTest(mode=mode), patch.object(device, "frame", side_effect=delayed):
                queue.play(self.library.tracks[0]["id"], single=True)
                self.assertTrue(captured.wait(3))
                try:
                    self.assertTrue(device.set_mode(mode))
                finally:
                    release.set()
                with queue.operations:  # End callback must have returned.
                    self.assertEqual(device.mode, mode)
                device.close()

    def test_live_music_visual_switch_and_non_music_takeover_during_auto_advance(self):
        from simulator import SimulatedController

        device = SimulatedController()
        self.addCleanup(device.close)
        player = MusicPlayer(device)
        queue = LibraryPlayback(self.library, player)
        self.addCleanup(queue.stop)
        with queue.operations:
            queue.play(self.library.tracks[0]["id"])
            self.assertTrue(device.set_mode(15))
            self.assertFalse(player.visual_fluid)
            self.assertIs(player.display_owner, player.cancel)
            self.assertTrue(device.set_mode(1))
            self.assertIsNone(player.display_owner)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with queue.operations:
                if queue.cursor == 3 and not player.running:
                    break
            time.sleep(0.02)
        self.assertEqual(queue.cursor, 3)
        queue.stop()
        self.assertEqual(device.mode, 1)

    def test_late_visual_failure_does_not_reach_next_track(self):
        blocked, release = threading.Event(), threading.Event()
        workers = []

        def delayed(energy, *args, **kwargs):
            if energy and not workers:
                workers.append(threading.current_thread())
                blocked.set()
                release.wait(8)
                return False
            return True

        with patch.object(self.device, "music_features", delayed):
            try:
                self.queue.play(self.library.tracks[0]["id"], single=True)
                self.assertTrue(blocked.wait(2))
                self.wait_idle(timeout=5)
                self.queue.play(self.library.tracks[1]["id"], single=True)
            finally:
                release.set()
            workers[0].join(2)
            self.assertFalse(workers[0].is_alive())
            self.wait_idle()
            self.assertIsNone(self.player.error)
            self.assertIsNone(self.queue.status()["error"])

    def test_stop_invalidates_pending_auto_next(self):
        self.queue.play(self.library.tracks[0]["id"])
        self.assertTrue(self.device.started.wait(2))
        self.queue.stop()
        time.sleep(0.25)
        self.assertEqual(len(self.device.played), 1)
        self.assertFalse(self.player.running)
        self.assertEqual(self.device.mode, 17)

    def test_switching_does_not_let_old_song_start_an_extra_song(self):
        songs = self.library.all_matches("周杰伦")
        self.queue.play(songs[0]["id"], scope="周杰伦")
        self.assertTrue(self.device.started.wait(2))
        self.queue.step(1)
        self.wait_idle()
        self.assertEqual(len(self.device.played), 2)
        self.assertEqual(self.queue.current["id"], songs[1]["id"])

    def test_worker_start_failure_leaves_display_unchanged(self):
        for original in (17, 1):
            self.device.mode = original
            with self.subTest(original=original), patch.object(
                threading.Thread, "start", side_effect=RuntimeError("no worker")
            ), self.assertRaisesRegex(RuntimeError, "no worker"):
                self.queue.play(self.library.tracks[0]["id"])
            self.assertEqual(self.device.mode, original)
            self.assertIsNone(self.queue.current)
            self.assertFalse(self.player.running or self.device.played)

    def test_switch_start_failure_preserves_paused_pcm_and_queue(self):
        first, other = self.library.tracks[:2]
        with patch("music_engine.decode_audio", side_effect=[bytes(8 * 32000), bytes(12 * 32000)]):
            self.queue.play(first["id"], single=True)
            self.assertTrue(self.device.started.wait(3))
            self.queue.pause()
            self.queue.seek(2)
            old = self.player._full_pcm
            self.device.started.clear()
            with patch.object(threading.Thread, "start", side_effect=RuntimeError("no worker")):
                with self.assertRaisesRegex(RuntimeError, "no worker"):
                    self.queue.play(other["id"], visual="spectrum")
        self.assertFalse(self.player.running)
        self.assertTrue(self.player.paused and self.player.visual_fluid)
        self.assertEqual(self.device.mode, 30)
        self.assertIs(self.player._full_pcm, old)
        self.assertEqual((self.player.duration, self.player.position), (8, 2))
        self.assertEqual(self.queue.current["id"], first["id"])
        self.assertEqual(self.queue.queue, [first["id"]])
        self.queue.resume()
        self.assertTrue(self.device.started.wait(3))
        self.assertEqual(self.device.played, [8 * 32000, 6 * 32000])

    def test_voice_resume_failure_does_not_roll_back_started_song(self):
        listener = types.SimpleNamespace(is_listening=True, is_paused=False, music_wake_ready=True)
        listener.pause = lambda: setattr(listener, "is_paused", True)
        def resume():
            if self.player.running:
                raise RuntimeError("mic unavailable")
            listener.is_paused = False
        listener.resume = resume
        self.device._voice_listener = listener
        first = self.library.tracks[0]["id"]
        with patch("music_engine.decode_audio", return_value=bytes(8 * 32000)):
            self.queue.play(first, single=True)
        self.assertTrue(self.device.started.wait(3))
        self.assertEqual(self.queue.current["id"], first)
        self.assertTrue(self.player.running)
        self.assertEqual(self.player.error, "mic unavailable")
        self.queue.stop()
        self.assertFalse(listener.is_paused)

    def test_analysis_or_monitor_start_failure_keeps_active_track_consistent(self):
        original = threading.Thread.start
        first = self.library.tracks[0]["id"]
        for target in ("analyze", "_after_song"):
            def start(thread):
                if thread._target.__name__ == target:
                    raise RuntimeError("no auxiliary worker")
                return original(thread)
            with self.subTest(target=target), patch.object(threading.Thread, "start", start), \
                    patch("music_engine.decode_audio", return_value=bytes(8 * 32000)):
                self.device.started.clear()
                self.queue.play(first, single=True)
                self.assertEqual(self.queue.current["id"], first)
                if target == "analyze":
                    self.player.thread.join(3)
                    self.assertFalse(self.player.running or self.device.started.is_set())
                    self.assertTrue(self.player.paused)
                    self.assertEqual(self.player.position, 0)
                    self.assertEqual(self.player.error, "no auxiliary worker")
                else:
                    self.assertTrue(self.device.started.wait(3))
                    self.assertTrue(self.player.running)
                    self.assertIn("no auxiliary worker", self.queue.status()["error"])
                    self.queue.stop()

    def test_auto_failure_restores_only_owned_visual(self):
        from simulator import SimulatedController
        first, second = self.library.all_matches("周杰伦")
        for manual in (False, True):
            device = SimulatedController()
            self.addCleanup(device.close)
            player = MusicPlayer(device)
            playback = LibraryPlayback(self.library, player)
            self.addCleanup(playback.stop)
            with patch("music_engine.decode_audio", side_effect=[bytes(6400), ValueError("bad next")]):
                with playback.operations:
                    playback.play(first["id"], scope="周杰伦")
                    self.assertEqual(playback.queue[1], second["id"])
                    if manual:
                        self.assertTrue(device.set_mode(1))
                player.thread.join(3)
                until = time.monotonic() + 3
                while not playback.error and time.monotonic() < until:
                    time.sleep(.01)
                with playback.operations:
                    self.assertIn("bad next", playback.error)
                    self.assertFalse(player.running or player.paused)
                    self.assertEqual(device.mode, 1 if manual else 17)

    def test_monitor_failure_restores_display_only_at_natural_end(self):
        original = threading.Thread.start
        def start(thread):
            if thread._target.__name__ == "_after_song":
                raise RuntimeError("monitor unavailable")
            return original(thread)
        with patch.object(threading.Thread, "start", start), patch("music_engine.decode_audio", return_value=bytes(9600)):
            self.queue.play(self.library.tracks[0]["id"])
            self.assertTrue(self.device.started.wait(2))
            self.assertEqual(self.device.mode, 30)
            self.assertIn("monitor unavailable", self.queue.error)
            self.player.thread.join(3)
            self.assertFalse(self.player.running or self.player.paused)
            self.assertEqual(self.device.mode, 17)

    def test_failed_seek_keeps_auto_advance_and_current_visual(self):
        self.queue.play(self.library.tracks[0]["id"])
        self.player.visual_fluid = False
        generation = self.queue.generation
        for invalid in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.queue.seek(invalid)
            self.assertEqual(self.queue.generation, generation)
        self.wait_idle()
        self.assertEqual(len(self.device.played), 4)
        self.assertFalse(self.player.visual_fluid)

    def test_paused_seek_to_end_resumes_at_clamped_position(self):
        self.queue.play(self.library.tracks[0]["id"], single=True)
        self.queue.pause()
        self.queue.seek(self.player.duration)
        offset = self.player.position
        self.assertGreater(offset, 0)
        self.queue.resume()
        self.assertAlmostEqual(self.player._start_offset, offset)

    def test_detach_during_audio_preparation_never_dispatches_the_old_song(self):
        preparing = threading.Event()

        def preprocessing(pcm, **kwargs):
            preparing.set()
            self.player.cancel.wait(2)
            return pcm

        with patch("music_engine.process_speaker_audio", side_effect=preprocessing):
            self.queue.play(self.library.tracks[0]["id"])
            self.assertTrue(preparing.wait(2))
            self.queue.detach()
        self.assertEqual(self.device.played, [])
        self.assertFalse(self.player._full_pcm)

    def _wifi_playback(self):
        from light_controller import LightController
        from network_audio import WiFiPcmClient

        with patch.dict(os.environ, {"KURISU_AUDIO_TRANSPORT": "wifi"}):
            ctrl = LightController(port="TEST")
        ctrl.send_json = ctrl.enable_mic = ctrl.set_mode = lambda *_: True
        ctrl.frame = lambda: {"mode": 30}
        ctrl.music_features = lambda *a, **k: True
        ctrl.command_result = lambda _: dict(status="ok", audio_rx=0, audio_played=0,
                                             audio_dropped=0, audio_errors=0)
        client = ctrl._network_audio = WiFiPcmClient(ctrl)
        player = MusicPlayer(ctrl)
        queue = LibraryPlayback(self.library, player)
        self.addCleanup(ctrl.close)
        self.addCleanup(queue.stop)
        client.connect = lambda: True
        return ctrl, client, player, queue

    def test_wifi_resume_preserves_seek_point_and_bounds_interrupted_progress(self):
        ctrl, client, player, queue = self._wifi_playback()
        first = self.library.tracks[0]["id"]
        started = threading.Event()

        def hold(pcm, *args, cancelled):
            started.set()
            return not cancelled.wait(3)

        with patch("music_engine.decode_audio", return_value=bytes(8 * 32000)), \
                patch.object(client, "abort", return_value=True), \
                patch.object(client, "play", side_effect=hold):
            queue.play(first, single=True)
            self.assertTrue(started.wait(3))
            queue.pause()
            queue.seek(2)

        def retry():
            queue.resume()
            player.thread.join(3)
            self.assertFalse(player.thread.is_alive())
            self.assertFalse(player.running)
            self.assertEqual(queue.current["id"], first)

        # Neither the outer connection nor a failed first packet has sent audio.
        for stage in ("connect", "first packet"):
            with self.subTest(stage=stage), patch.object(client, "_send", side_effect=OSError("drop")) as send:
                client.connect = lambda: stage != "connect"
                retry()
                self.assertEqual(send.call_count, 0 if stage == "connect" else 2)
                self.assertIsNotNone(player.error)
                self.assertTrue(player.paused)
                self.assertEqual(player.position, 2)

        sent = []

        def interrupt(kind, chunk):
            if sent:
                raise OSError("drop")
            sent.append(len(chunk))
            # A slow reconnect must not advance beyond the first written packet.
            ctrl.playback_started_at = time.monotonic() - 10

        client.connect = lambda: True
        client._send = interrupt
        retry()
        self.assertEqual(sent, [1024])
        self.assertTrue(player.paused)
        self.assertIsNotNone(player.error)
        self.assertAlmostEqual(player.position, 2 + 1024 / 32000)
        self.assertTrue(player.stop_pending)
        with patch.object(client, "abort", return_value=True) as abort:
            queue.seek(2)
            abort.assert_called_once()
        with patch.object(client, "play", return_value=True) as recovered:
            retry()
            self.assertEqual(len(recovered.call_args.args[0]), 6 * 32000)
        self.assertIsNone(player.error)
        self.assertFalse(player.paused)
        self.assertEqual(player.position, 8)

    def test_wifi_interrupted_stream_settles_before_resume(self):
        ctrl, client, player, queue = self._wifi_playback()
        counters = dict(audio_rx=0, audio_played=0, audio_dropped=0, audio_errors=0)
        events = []
        snapshots = []
        resumed = []

        def reply(cmd):
            events.append(cmd["cmd"])
            if "audio_abort" in events and cmd["cmd"] == "status":
                # One old block finishes after the acknowledgement.
                if snapshots:
                    counters["audio_played"] = counters["audio_rx"]
                snapshots.append(counters["audio_played"])
            return dict(status="ok", **counters)

        def drop(kind, chunk):
            if counters["audio_rx"]:
                raise OSError("connection lost")
            counters["audio_rx"] += len(chunk) // 2

        def resume(kind, chunk):
            if kind == 5:
                events.append("barrier")
                client._barriers[chunk].set()
                return
            resumed.append((counters["audio_rx"], counters["audio_played"]))
            counters["audio_rx"] += len(chunk) // 2
            counters["audio_played"] += len(chunk) // 2

        ctrl.command_result = reply
        client._send = drop
        queue.play(self.library.tracks[0]["id"], single=True)
        player.thread.join(3)
        client._send = resume
        self.assertTrue(player.paused and player.stop_pending)
        self.assertEqual(counters["audio_rx"], 512)
        queue.resume()
        player.thread.join(3)
        self.assertFalse(player.thread.is_alive())
        self.assertLess(events.index("barrier"), events.index("audio_abort"))
        self.assertEqual(snapshots[:2], [0, 512])
        self.assertEqual(resumed[0], (512, 512))
        self.assertFalse(player.stop_pending or player.paused or player.error)

    def test_sent_but_unconfirmed_track_does_not_auto_advance(self):
        ctrl, client, player, queue = self._wifi_playback()
        sent = []
        client._send = lambda kind, chunk: sent.append(len(chunk))
        ctrl.command_result = lambda _: dict(status="ok", audio_rx=sum(sent) // 2, audio_played=sum(sent) // 2,
                                             audio_dropped=0, audio_errors=int(bool(sent)))
        first = self.library.tracks[0]["id"]
        queue.play(first)
        player.thread.join(3)
        self.assertFalse(player.thread.is_alive())
        self.assertEqual(sum(sent), 2400 * 2)
        self.assertFalse(player.running or player.paused)
        self.assertEqual(player.position, player.duration)
        self.assertIn("not confirmed", player.error)
        deadline = time.monotonic() + 2
        while not queue.error and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(queue.error, player.error)
        self.assertEqual(queue.current["id"], first)

    def test_wifi_cancel_during_connect_pause_switch_and_reconnect(self):
        from light_controller import LightController
        from network_audio import WiFiPcmClient

        for stage, action in (("connect", "stop"), ("connect", "pause"),
                              ("connect", "switch"), ("inner_connect", "stop"),
                              ("reconnect", "stop"), ("first_packet", "stop")):
            with self.subTest(stage=stage, action=action), patch.dict(
                os.environ, {"KURISU_AUDIO_TRANSPORT": "wifi"}
            ):
                ctrl = LightController(port="TEST")
                ctrl.send_json = ctrl.enable_mic = lambda *_: True
                ctrl.frame = lambda: {"mode": 30}
                ctrl.set_mode = lambda _: True
                ctrl.music_features = lambda *a, **k: True
                client = ctrl._network_audio = WiFiPcmClient(ctrl)
                player = MusicPlayer(ctrl)
                queue = LibraryPlayback(self.library, player)
                entered = threading.Event()
                sent = []
                attempts = 0

                def hold_until_cancelled():
                    entered.set()
                    if not player.cancel.wait(3) or not client.cancelled.wait(3):
                        raise RuntimeError("playback did not receive cancellation")

                def connect():
                    nonlocal attempts
                    attempts += 1
                    if attempts == {"connect": 1, "inner_connect": 2,
                                    "reconnect": 3}.get(stage):
                        hold_until_cancelled()
                    return True

                def send(kind, data):
                    if kind == 5:
                        client._barriers[data].set()
                        return
                    if stage == "reconnect" and not entered.is_set():
                        raise OSError("connection dropped")
                    sent.append(len(data))
                    if stage == "first_packet" and not entered.is_set():
                        hold_until_cancelled()

                client.connect, client._send = connect, send
                cancelled = threading.Event()
                cancelled.set()
                self.assertFalse(ctrl.play_audio_pcm(bytes(512), cancelled=cancelled))
                self.assertEqual(attempts, 0)
                ctrl.command_result = lambda _: dict(status="ok", audio_rx=sum(sent) // 2,
                                                     audio_played=sum(sent) // 2,
                                                     audio_dropped=0, audio_errors=0)
                try:
                    queue.play(self.library.tracks[0]["id"], single=True)
                    self.assertTrue(entered.wait(3))
                    if action == "switch":
                        queue.play(self.library.tracks[1]["id"], single=True)
                    else:
                        getattr(queue, action)()
                        self.assertFalse(player.thread.is_alive())
                        self.assertIsNone(player.error)
                        self.assertEqual(sent, [1024] if stage == "first_packet" else [])
                        if action == "pause":
                            self.assertTrue(player.paused)
                            queue.resume()
                        else:
                            continue
                    player.thread.join(3)
                    self.assertFalse(player.thread.is_alive())
                    self.assertIsNone(player.error)
                    # Only the resumed or replacement song reached the transport.
                    self.assertEqual(sum(sent), 2400 * 2)
                finally:
                    queue.stop()
                    ctrl.close()

    def test_unknown_song_gives_text_feedback_without_interrupting_music(self):
        first = self.library.tracks[0]["id"]
        sf.write(self.library.path(first), np.zeros(16000 * 12), 16000)
        self.queue.play(first)
        self.assertTrue(self.device.started.wait(2))
        worker = self.player.thread
        with patch("music_engine.decode_audio", side_effect=ValueError("bad file")):
            with self.assertRaises(ValueError):
                self.queue.step(1)
        self.assertIs(self.player.thread, worker)
        result = self.commands.handle("播放不存在的歌曲abcdef")
        self.assertFalse(result["speak"])
        self.assertTrue(self.player.running)

    def test_repeat_one_and_shuffle_keep_current_and_have_no_duplicate_ids(self):
        self.queue.set_options(repeat="one")
        self.queue.play(self.library.tracks[0]["id"])
        until = time.monotonic() + 2
        while len(self.device.played) < 2 and time.monotonic() < until:
            time.sleep(0.01)
        self.assertGreaterEqual(len(self.device.played), 2)
        self.queue.set_options(order="shuffle")
        self.assertEqual(len(set(self.queue.queue)), 4)
        self.assertEqual(self.queue.queue[self.queue.cursor], self.queue.current["id"])
        with self.assertRaises(ValueError):
            self.queue.set_options(repeat="invalid")

    def test_spoken_collection_starts_at_first_ranked_song(self):
        for title in ("aaaaaa", "bb", "c"):
            sf.write(self.music / ("ZZZ - " + title + ".wav"), np.zeros(2400), 16000)
        self.library.scan()
        rows = self.library.search("ZZZ")["items"]
        self.assertEqual([r["title"] for r in rows], ["c", "bb", "aaaaaa"])
        with self.queue.operations:
            result = self.commands.handle("播放ZZZ的歌")
            self.assertFalse(result["error"])
            self.assertEqual(self.queue.queue, [r["id"] for r in rows])
            self.assertEqual(self.queue.cursor, 0)
        self.wait_idle()
        self.assertEqual(len(self.device.played), 3)
        self.assertEqual(self.queue.cursor, 2)

    def test_search_rank_is_queue_order_across_pages_and_shuffle(self):
        for name in ("AAA - blue sky", "BBB - blue river", "CCC - blue"):
            sf.write(self.music / (name + ".wav"), np.zeros(2400), 16000)
        self.library.scan()
        rows = [self.library.search("blue", i, 1)["items"][0] for i in range(3)]
        self.assertEqual([r["title"] for r in rows], ["blue", "blue sky", "blue river"])
        expected = [r["id"] for r in rows]
        with patch("music_engine.decode_audio", return_value=bytes(32000)):
            for order in ("sequential", "shuffle"):
                self.queue.set_options(order=order)
                self.queue.play(expected[0], scope="blue")
                self.queue.set_options(order="sequential")
                self.assertEqual((self.queue.queue, self.queue.cursor), (expected, 0))
                self.queue.step(1)
                self.assertEqual(self.queue.current["id"], expected[1])
                self.queue.set_options(order="shuffle")
                self.queue.set_options(order="sequential")
                self.assertEqual((self.queue.queue, self.queue.cursor), (expected, 1))

    def test_sequential_order_restores_playlist_position_after_shuffle(self):
        # Keep playback from advancing on a slow test host.
        for song in self.music.glob("*.wav"):
            sf.write(song, np.zeros(16000 * 4), 16000)
        for scope in ("", "周杰伦"):
            with self.subTest(scope=scope):
                ids = [track["id"] for track in self.library.all_matches(scope)]
                self.queue.play(ids[1], scope=scope)
                self.queue.set_options(order="shuffle")
                self.assertEqual(self.queue.queue[self.queue.cursor], ids[1])
                self.queue.set_options(order="sequential")
                self.assertEqual(self.queue.queue, ids)
                self.assertEqual(self.queue.cursor, 1)
                self.queue.step(1)
                self.assertEqual(self.queue.current["id"], ids[2 % len(ids)])
                self.queue.step(-1)
                self.assertEqual(self.queue.current["id"], ids[1])
                self.queue.stop()

    def test_missing_or_removed_track_never_reports_playing(self):
        self.assertIn("没有找到", self.commands.handle("播放不存在的歌")["reply"])
        track = self.library.tracks[0]
        # Move our generated fixture inside its own task cache; retain it.
        self.library.path(track["id"]).rename(self.root / "retained-moved-fixture.wav")
        with self.assertRaises(OSError):
            self.queue.play(track["id"])
        self.assertFalse(self.player.running)

    def test_scan_io_errors_keep_the_catalog_and_omit_system_paths(self):
        before = self.library.status()
        failure = PermissionError(13, "denied", str(self.settings))
        with patch.dict(os.environ, {"KURISU_MUSIC_DIR": ""}), \
                patch.object(Path, "read_text", side_effect=failure):
            restored = MusicLibrary(self.settings)
        self.assertIn("曲库设置", restored.error)
        self.assertNotIn(self.root.name, restored.error)
        with patch.object(self.library, "_save_root", side_effect=failure):
            with self.assertRaises(ValueError) as refused:
                self.library.configure(str(self.root))
        self.assertNotIn(self.root.name, str(refused.exception))
        self.assertEqual(self.library.status(), before)

        offline = self.root / "offline"
        self.music.rename(offline)
        try:
            state = self.library.scan()
            self.assertIn("重新扫描", state["error"])
            self.assertNotIn(self.root.name, state["error"])
            self.assertFalse(state["scanning"])
            self.assertEqual(state["catalog_revision"], before["catalog_revision"])
            self.assertEqual(state["count"], before["count"])
        finally:
            offline.rename(self.music)
        self.assertIsNone(self.library.scan()["error"])

    def test_automatic_advance_reports_a_missing_file_without_its_path(self):
        first, second = self.library.tracks[:2]
        path = self.library.path(second["id"])
        path.rename(self.root / "retained-next.wav")
        self.queue.play(first["id"])
        self.wait_idle()
        self.assertIn("自动切歌失败", self.queue.error)
        self.assertIn("重新扫描", self.queue.error)
        self.assertNotIn(self.root.name, self.queue.error)
        self.assertEqual(self.queue.current["id"], first["id"])
        self.assertEqual(len(self.device.played), 1)
        self.assertIsNone(self.queue.status()["music_attempt"])

    def test_incomplete_metadata_falls_back_to_filename_for_this_track(self):
        import av

        path = self.music / "A - Partial.flac"
        path.write_bytes(b"fLaC")
        open_media = av.open

        def read_media(name, *args, **kwargs):
            if Path(name) == path:
                raise av.error.EOFError(1, "Incomplete metadata", name)
            return open_media(name, *args, **kwargs)

        with patch.object(av, "open", side_effect=read_media):
            result = self.library.scan()
        self.assertIsNone(result["error"])
        self.assertEqual(result["count"], 5)
        self.assertEqual(self.library.search("Partial")["items"][0]["artist"], "A")
        self.assertEqual(self.library.search("晴天")["total"], 1)

    def test_missing_decoder_is_rejected_before_resampling(self):
        import av

        stream = types.SimpleNamespace(codec_context=None)
        with patch.object(av, "open") as open_media:
            container = open_media.return_value.__enter__.return_value
            container.streams.audio = [stream]
            with self.assertRaisesRegex(ValueError, "无法解码"):
                decode_av(b"partial recording")
            container.decode.assert_not_called()

    def test_undecodable_track_does_not_expose_path_on_auto_advance(self):
        first, second = self.library.tracks[:2]
        self.library.path(second["id"]).write_bytes(b"RIFF")
        self.queue.play(first["id"])
        self.wait_idle()
        self.assertIn("自动切歌失败", self.queue.error)
        self.assertNotIn(self.root.name, self.queue.error)
        self.assertIn("无法解码", self.queue.error)
        self.assertEqual(self.queue.current["id"], first["id"])
        self.assertEqual(len(self.device.played), 1)
        self.assertIsNone(self.queue.status()["music_attempt"])

    def test_local_files_do_not_have_the_upload_byte_limit(self):
        track = self.library.tracks[0]
        path = self.library.path(track["id"])
        with path.open("ab") as out:
            out.truncate(21 * 1024 * 1024)
        self.assertEqual(len(decode_audio(path)), 4800)

    def test_voice_pause_resume_seek_and_quality_tag_exact_match(self):
        sf.write(self.music / "周杰伦 - 夜曲(标清).wav", np.sin(np.arange(16000) * 0.2) * 0.1, 16000)
        sf.write(self.music / "米津玄師 - 夜曲大迷惑.wav", np.sin(np.arange(16000) * 0.2) * 0.1, 16000)
        self.library.scan()
        result = self.commands.handle("播放夜曲")
        self.assertFalse(result["speak"])
        self.assertIn("夜曲(标清)", result["reply"])
        self.assertTrue(self.player.running)
        time.sleep(0.15)
        pause_res = self.commands.handle("暂停音乐")
        self.assertTrue(pause_res["speak"])
        self.assertIn("已暂停", pause_res["reply"])
        self.assertFalse(self.player.running)
        self.assertTrue(self.player.paused)
        paused_pos = self.player.position
        self.assertGreater(paused_pos, 0.05)
        resume_res = self.commands.handle("继续播放")
        self.assertFalse(resume_res["speak"])
        self.assertTrue(self.player.running)
        self.assertFalse(self.player.paused)
        self.assertGreaterEqual(self.player.position, paused_pos)
        self.queue.seek(0.5)
        self.assertGreaterEqual(self.player.position, 0.45)
        stop_res = self.commands.handle("音乐停止。")
        self.assertTrue(stop_res["speak"])
        self.assertIn("音乐已停止", stop_res["reply"])
        self.assertFalse(self.player.running)
        self.assertFalse(self.player.paused)


class MusicLibraryApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp.test_utils import TestClient, TestServer

        tmp_base = os.environ.get("KURISU_TEST_TMP") or tempfile.gettempdir()
        self.root = Path(tempfile.mkdtemp(dir=tmp_base))
        self.songs = self.root / "songs"
        self.songs.mkdir()
        sf.write(self.songs / "演唱者 - 测试.wav", np.zeros(3200), 16000)
        self.env = patch.dict(
            os.environ,
            {
                "KURISU_DATA_DIR": str(self.root / "data"),
                "KURISU_MUSIC_DIR": "",
                "KURISU_RENDERER_WASM": "",
            },
        )
        self.env.start()
        import web_server

        self.web_server = web_server
        self.client = TestClient(TestServer(web_server.create_app(simulate=True)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()

    async def test_web_catalog_play_status_and_text_voice_route_share_the_queue(self):
        r = await self.client.post(
            "/api/pro/library", json={"action": "configure", "root": str(self.songs)}
        )
        self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["count"], 1)
        catalog = await (await self.client.get("/api/pro/library?q=测试")).json()
        r = await self.client.post(
            "/api/pro/music", json={"track_id": catalog["items"][0]["id"]}
        )
        self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["current"]["title"], "测试")
        await self.client.post("/api/pro/music", json={"stop": True})
        # Same callback path as recognized speech, with silent fake TTS/devices.
        r = await self.client.post("/api/chat", json={"message": "播放测试"})
        reply = await r.json()
        self.assertIn("已提交播放请求", reply["reply"])
        state = await (await self.client.get("/api/pro/status")).json()
        self.assertEqual(state["music"]["current"]["title"], "测试")
        self.assertEqual(state["music"]["music_attempt"], reply["music_attempt"])
        self.assertTrue(state["simulated"])

    async def test_music_status_reports_the_selected_visual_across_pause_and_resume(self):
        api = self.web_server.pro_api
        api.library.configure(str(self.songs))
        with patch("music_engine.decode_audio", return_value=bytes(32000 * 8)):
            await asyncio.to_thread(api.playback.play, api.library.tracks[0]["id"], "spectrum")
            try:
                for action in (None, "pause", "resume"):
                    if action:
                        response = await self.client.post("/api/pro/music", json={"action": action})
                        self.assertEqual(response.status, 200)
                    result = await (await self.client.get("/api/pro/status")).json()
                    self.assertIs(result["music"]["visual_fluid"], False)
                    self.assertEqual(result["music"]["paused"], action == "pause")
                changed = await self.client.post("/api/mode", json={"mode": 30})
                self.assertEqual(changed.status, 200)
                self.assertIs(api.music_status()["visual_fluid"], True)
            finally:
                await asyncio.to_thread(api.playback.stop)

    async def test_failed_board_stop_blocks_web_seek_and_ordinary_chat(self):
        api = self.web_server.pro_api
        api.library.configure(str(self.songs))
        device = Device()
        api.music.controller = device
        with patch("music_engine.decode_audio", return_value=bytes(8 * 32000)):
            await asyncio.to_thread(api.playback.play, api.library.tracks[0]["id"])
            self.assertTrue(await asyncio.to_thread(device.started.wait, 3))
            with patch.object(device, "send_json", return_value=False):
                for body in ({"action": "pause"}, {"seek": 2}, {"action": "stop"}):
                    response = await self.client.post("/api/pro/music", json=body)
                    self.assertEqual(response.status, 503)
                    self.assertIn("未确认", (await response.json())["error"])
                with patch.object(self.web_server.agent, "chat") as chat:
                    response = await self.client.post("/api/chat", json={"message": "你好"})
                    self.assertIn("未确认", (await response.json())["error"])
                    chat.assert_not_called()
            await asyncio.to_thread(api.playback.stop)
            self.assertFalse(api.music.stop_pending)

    async def test_chat_checks_intent_before_interrupting_music(self):
        api = self.web_server.pro_api
        with patch.object(api.music, "running", True), patch.object(api.playback, "stop") as stop, \
                patch.object(api.playback, "pause") as pause, patch.object(api.playback, "step") as step:
            for message in ("下一首？", "暂停？", "“停止音乐”", "现在放的什么歌？", "下一首，取消一下吧"):
                result = await self.client.post("/api/chat", json={"message": message})
                self.assertEqual(result.status, 200)
                self.assertTrue((await result.json())["reply"])
                stop.assert_not_called()
                pause.assert_not_called()
                step.assert_not_called()
            result = await self.client.post("/api/chat", json={"message": "暂停音乐"})
            self.assertIn("已暂停", (await result.json())["reply"])
            pause.assert_called_once_with()
            stop.assert_not_called()

    async def test_rejected_mode_never_publishes_the_requested_track(self):
        api = self.web_server.pro_api
        sf.write(self.songs / "A.wav", np.zeros(16000 * 8), 16000)
        sf.write(self.songs / "B.wav", np.zeros(16000 * 12), 16000)
        await self.client.post("/api/pro/library", json={"action": "configure", "root": str(self.songs)})
        ids = {t["title"]: t["id"] for t in api.library.tracks}
        started = threading.Event()
        sent = []

        def play_silently(pcm, cancelled=None):
            api.controller.playback_cancel.clear()
            api.controller.playback_started_at = time.monotonic()
            sent.append(len(pcm))
            started.set()
            return not api.controller.playback_cancel.wait(len(pcm) / 32000)

        async def music(status=200, **body):
            response = await self.client.post("/api/pro/music", json=body)
            self.assertEqual(response.status, status)

        with patch.object(api.controller, "play_audio_pcm", side_effect=play_silently):
            try:
                with patch.object(api.controller, "set_mode", return_value=False):
                    await music(503, track_id=ids["B"])
                self.assertEqual(len(api.music._full_pcm), 0)
                self.assertFalse(api.playback.current or api.playback.queue)
                await music(400, action="resume")
                self.assertFalse(sent)
                await music(track_id=ids["A"], single=True)
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                await music(action="pause")
                await music(action="seek", position=2)
                started.clear()
                with patch.object(api.controller, "set_mode", return_value=False):
                    await music(503, track_id=ids["B"], visual="spectrum")
                self.assertEqual(api.playback.current["id"], ids["A"])
                self.assertEqual(api.playback.queue, [ids["A"]])
                self.assertTrue(api.music.paused and api.music.visual_fluid)
                self.assertEqual((api.music.duration, api.music.position), (8, 2))
                await music(action="resume")
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                started.clear()
                await music(track_id=ids["B"], single=True)
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                self.assertEqual(api.playback.current["id"], ids["B"])
                self.assertEqual(api.playback.queue, [ids["B"]])
                self.assertEqual(sent, [32000 * seconds for seconds in (8, 6, 12)])
            finally:
                await music(action="stop")

    async def test_upload_failure_keeps_queue_and_paused_audio(self):
        api = self.web_server.pro_api
        sf.write(self.songs / "A.wav", np.zeros(16000 * 8), 16000)
        upload = self.songs / "B.wav"
        sf.write(upload, np.zeros(16000 * 12), 16000)
        api.library.configure(str(self.songs))
        track_id = next(t["id"] for t in api.library.tracks if t["title"] == "A")
        device = Device()
        api.music.controller = device
        try:
            await asyncio.to_thread(api.playback.play, track_id)
            self.assertTrue(await asyncio.to_thread(device.started.wait, 3))
            await asyncio.to_thread(api.playback.pause)
            api.playback.seek(2)
            before = api.playback.status()
            queue = list(api.playback.queue)
            cached = api.music._full_pcm
            for data, status in [(b"not audio", 400), (upload.read_bytes(), 503)]:
                with self.subTest(status=status), patch.object(device, "set_mode", return_value=False):
                    response = await self.client.post("/api/pro/music-upload?visual=spectrum", data=data)
                    self.assertEqual(response.status, status)
                    self.assertTrue((await response.json())["error"])
                    self.assertEqual(api.playback.status(), before)
                    self.assertEqual(api.playback.queue, queue)
                    self.assertIs(api.music._full_pcm, cached)
                    self.assertTrue(api.music.visual_fluid)
            device.started.clear()
            await asyncio.to_thread(api.playback.resume)
            self.assertTrue(await asyncio.to_thread(device.started.wait, 3))
            self.assertEqual(device.played, [8 * 32000, 6 * 32000])
            device.started.clear()
            response = await self.client.post("/api/pro/music-upload", data=upload.read_bytes())
            self.assertEqual(response.status, 200)
            self.assertTrue(await asyncio.to_thread(device.started.wait, 3))
            self.assertEqual(device.played[-1], 12 * 32000)
            self.assertIsNone(api.playback.current)
            self.assertEqual((api.playback.queue, api.playback.cursor), ([], -1))
        finally:
            await asyncio.to_thread(api.playback.stop)
            api.music.controller = api.controller

    async def test_upload_and_catalog_selection_share_the_operation_lock(self):
        api = self.web_server.pro_api
        api.library.configure(str(self.songs))
        track_id = api.library.tracks[0]["id"]
        upload = self.root / "upload.wav"
        sf.write(upload, np.zeros(16000 * 2), 16000)
        entered, release = threading.Event(), threading.Event()
        original_play = api.music.play

        def hold_upload(source, fluid):
            if isinstance(source, bytes):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Timed out waiting for upload")
            return original_play(source, fluid)

        selecting = threading.Event()

        def select_track():
            selecting.set()
            return api.playback.play(track_id)

        with patch.object(api.music, "play", side_effect=hold_upload):
            request = asyncio.create_task(
                self.client.post("/api/pro/music-upload", data=upload.read_bytes())
            )
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                if api.playback.operations.acquire(blocking=False):
                    api.playback.operations.release()
                    self.fail("Upload did not hold the library playback lock")
                selection = asyncio.create_task(asyncio.to_thread(select_track))
                self.assertTrue(await asyncio.to_thread(selecting.wait, 3))
                self.assertFalse(selection.done())
            finally:
                release.set()
                response = await request
            self.assertEqual(response.status, 200)
            await selection
            self.assertEqual(api.music.duration, 0.2)
            self.assertEqual(api.playback.current["id"], track_id)
            self.assertEqual(api.playback.queue, [track_id])

    async def test_chat_options_keep_the_current_track_running(self):
        api = self.web_server.pro_api
        sf.write(self.songs / "演唱者 - 测试.wav", np.zeros(16000 * 12), 16000)
        await self.client.post("/api/pro/library", json={"action": "configure", "root": str(self.songs)})
        catalog = await (await self.client.get("/api/pro/library?q=测试")).json()
        track_id = catalog["items"][0]["id"]
        started = threading.Event()

        def play_silently(pcm, cancelled=None):
            api.controller.playback_cancel.clear()
            api.controller.playback_started_at = time.monotonic()
            started.set()
            return not api.controller.playback_cancel.wait(len(pcm) / 32000)

        with patch.object(api.controller, "play_audio_pcm", side_effect=play_silently) as output:
            try:
                result = await self.client.post("/api/pro/music", json={"track_id": track_id})
                self.assertEqual(result.status, 200)
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                for message, option, expected in (
                    ("单曲循环", "repeat", "one"), ("列表循环", "repeat", "all"),
                    ("取消循环", "repeat", "off"), ("随机播放", "order", "shuffle"),
                    ("顺序播放", "order", "sequential"),
                ):
                    result = await self.client.post("/api/chat", json={"message": message})
                    self.assertEqual(result.status, 200)
                    self.assertEqual(getattr(api.playback, option), expected)
                    self.assertTrue(api.music.running, message)
                    self.assertFalse(api.music.paused)
                    self.assertEqual(api.playback.current["id"], track_id)
                    self.assertEqual(output.call_count, 1, message)
                for message in ("继续播放", "继续", "恢复播放", "别暂停音乐", "不要停止音乐",
                                "不要停止音乐了", "别暂停音乐吧", "“下一首”是什么意思？",
                                "继续播放音乐", "恢复播放音乐", "暂时不要停止音乐",
                                "不要暂停播放音乐", "暂停一下？", "把音乐先暂停一下",
                                "《测试》", "播放不存在的歌", "播放第9首"):
                    result = await self.client.post("/api/chat", json={"message": message})
                    self.assertEqual(result.status, 200)
                    self.assertTrue((await result.json())["reply"])
                    self.assertTrue(api.music.running, message)
                    self.assertFalse(api.music.paused)
                    self.assertEqual(output.call_count, 1, message)
                for message in ("继续播放音乐", "恢复播放音乐"):
                    result = await self.client.post("/api/chat", json={"message": "暂停播放音乐"})
                    self.assertIn("已暂停", (await result.json())["reply"])
                    self.assertTrue(api.music.paused)
                    self.assertFalse(api.music.running)
                    result = await self.client.post("/api/chat", json={"message": message})
                    self.assertEqual(result.status, 200)
                    self.assertTrue(api.music.running)
                    self.assertFalse(api.music.paused)
                    self.assertEqual(api.playback.current["id"], track_id)
            finally:
                await self.client.post("/api/pro/music", json={"stop": True})

    async def test_catalog_handoff_retires_late_matches_and_preserves_new_choice(self):
        api = self.web_server.pro_api
        other = self.root / "other"
        other.mkdir()
        for singer in ("A", "B"):
            sf.write(self.songs / f"{singer} - Old.wav", np.zeros(3200), 16000)
            sf.write(other / f"{singer} - New.wav", np.zeros(32000), 16000)

        async def configure(folder):
            return await self.client.post(
                "/api/pro/library", json={"action": "configure", "root": str(folder)}
            )

        for switch in (True, False):
            with self.subTest(switch=switch):
                self.assertEqual((await configure(self.songs)).status, 200)
                entered, release = threading.Event(), threading.Event()
                original = api.library.all_matches

                def delayed(query):
                    result = original(query)
                    if query == "Old":
                        entered.set()
                        if not release.wait(5):
                            raise TimeoutError("selection held")
                    return result

                with patch.object(api.library, "all_matches", delayed):
                    pending = asyncio.create_task(asyncio.to_thread(api.music_commands.select, "Old"))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        folder = other if switch else self.root / "missing"
                        self.assertEqual((await configure(folder)).status, 200 if switch else 400)
                        if switch:
                            response = await self.client.post("/api/pro/music", json={"query": "New"})
                            self.assertIn("B - New", (await response.json())["reply"])
                    finally:
                        release.set()
                    reply = await pending
                self.assertEqual(reply["error"], switch)
                choices = api.playback.status()["candidates"]
                title = "New" if switch else "Old"
                self.assertEqual([t["title"] for t in choices], [title, title])
                self.assertFalse(api.music.running)
                selected = api.music_commands.handle("播放第2首")
                self.assertFalse(selected["error"])
                self.assertEqual(api.playback.current["id"], choices[1]["id"])
                self.assertFalse(api.playback.candidates)

    async def test_listing_revision_only_changes_on_publication(self):
        async def listing():
            return await (await self.client.get("/api/pro/library")).json()

        await self.client.post("/api/pro/library", json={"action": "configure", "root": str(self.songs)})
        old = await listing()
        status = await (await self.client.get("/api/pro/status")).json()
        self.assertEqual(old["catalog_revision"], status["music"]["library"]["catalog_revision"])
        self.assertEqual(old["total"], 1)
        failed = await self.client.post(
            "/api/pro/library", json={"action": "configure", "root": str(self.root / "missing")}
        )
        self.assertEqual(failed.status, 400)
        self.assertEqual((await listing())["catalog_revision"], old["catalog_revision"])
        next(self.songs.glob("*.wav")).rename(self.songs / "New.wav")
        await self.client.post("/api/pro/library", json={"action": "scan"})
        fresh = await listing()
        self.assertNotEqual(old["catalog_revision"], fresh["catalog_revision"])
        self.assertEqual((fresh["count"], fresh["items"][0]["title"]), (1, "New"))

    async def test_rescan_without_root_keeps_temporary_audio(self):
        api = self.web_server.pro_api
        self.assertFalse(api.library.root)
        sf.write(self.songs / "upload.wav", np.zeros(64000), 16000)
        response = await self.client.post(
            "/api/pro/music-upload", data=(self.songs / "upload.wav").read_bytes()
        )
        self.assertEqual(response.status, 200)
        await asyncio.to_thread(api.playback.pause)
        api.playback.seek(1.25)
        before = api.music._full_pcm
        result = await self.client.post("/api/pro/library", json={"action": "scan"})
        self.assertEqual(result.status, 400)
        self.assertIn("曲库", (await result.json())["error"])
        self.assertFalse(api.library.scanning)
        self.assertIs(api.music._full_pcm, before)
        self.assertTrue(api.music.paused)
        self.assertEqual(api.music.position, 1.25)

    async def test_catalog_snapshot_during_refresh(self):
        api = self.web_server.pro_api
        api.library.configure(str(self.songs))
        old = api.library.status()
        other = self.root / "empty"
        other.mkdir()
        ranked = api.library.ranked_matches

        def refresh(*args, **kwargs):
            matches = ranked(*args, **kwargs)
            api.library.configure(str(other))
            return matches

        with patch.object(api.library, "ranked_matches", refresh):
            page = await (await self.client.get("/api/pro/library")).json()
        self.assertEqual(page["catalog_revision"], old["catalog_revision"])
        self.assertEqual(page["root"], old["root"])
        self.assertEqual((page["total"], page["count"], len(page["items"])), (1, 1, 1))
        fresh = await (await self.client.get("/api/pro/library")).json()
        self.assertEqual((fresh["count"], fresh["items"]), (0, []))

    async def test_removed_song_rejects_selection_and_keeps_the_paused_source(self):
        api = self.web_server.pro_api
        original = self.songs / "A - Original.wav"
        moved = self.songs / "B - Missing.wav"
        sf.write(original, np.zeros(160000), 16000)
        sf.write(moved, np.zeros(32000), 16000)
        api.library.configure(str(self.songs))
        first, missing = api.library.tracks[:2]
        self.assertEqual((first["title"], missing["title"]), ("Original", "Missing"))
        await asyncio.to_thread(api.playback.play, first["id"])
        await asyncio.to_thread(api.playback.pause)
        await asyncio.to_thread(api.playback.seek, 2.5)
        pcm = api.music._full_pcm
        token = api.music.cancel
        samples = api.controller.stats["audio_rx"]
        moved.rename(self.root / "retained.wav")

        for body in ({"track_id": missing["id"]}, {"action": "next"}, {"query": "Missing"}):
            with self.subTest(body=body):
                response = await self.client.post("/api/pro/music", json=body)
                self.assertEqual(response.status, 400)
                message = (await response.json())["error"]
                self.assertIn("重新扫描", message)
                self.assertNotIn(self.root.name, message)
        chat = await self.client.post("/api/chat", json={"message": "播放Missing"})
        self.assertEqual(chat.status, 200)
        reply = (await chat.json())["reply"]
        self.assertIn("重新扫描", reply)
        self.assertNotIn(self.root.name, reply)
        self.assertIs(api.music._full_pcm, pcm)
        self.assertIs(api.music.cancel, token)
        self.assertEqual(api.controller.stats["audio_rx"], samples)
        self.assertEqual(api.playback.current["id"], first["id"])
        self.assertTrue(api.music.paused)
        self.assertEqual(api.music.position, 2.5)

    async def test_broken_audio_reports_decode_error_without_changing_paused_track(self):
        api = self.web_server.pro_api
        good = self.songs / "A - Original.wav"
        broken = self.songs / "B - Broken.wav"
        sf.write(good, np.zeros(160000), 16000)
        broken.write_bytes(b"")
        api.library.configure(str(self.songs))
        first, second = api.library.tracks[:2]
        self.assertEqual((first["title"], second["title"]), ("Original", "Broken"))
        await asyncio.to_thread(api.playback.play, first["id"])
        await asyncio.to_thread(api.playback.pause)
        await asyncio.to_thread(api.playback.seek, 3.125)
        pcm, attempt = api.music._full_pcm, api.music.cancel
        received = api.controller.stats["audio_rx"]

        for endpoint, body, status, field in (
            ("pro/music", {"track_id": second["id"]}, 400, "error"),
            ("pro/music", {"action": "next"}, 400, "error"),
            ("chat", {"message": "播放Broken"}, 200, "reply"),
        ):
            with self.subTest(body=body):
                response = await self.client.post("/api/" + endpoint, json=body)
                self.assertEqual(response.status, status)
                message = (await response.json())[field]
                self.assertNotIn(self.root.name, message)
                self.assertIn("无法解码", message)
                self.assertIs(api.music._full_pcm, pcm)
                self.assertIs(api.music.cancel, attempt)
                self.assertTrue(api.music.paused)
                self.assertEqual(api.music.position, 3.125)
                self.assertEqual(api.playback.current["id"], first["id"])
                self.assertEqual(api.controller.stats["audio_rx"], received)

    async def test_upload_requested_during_rescan_survives_catalog_replacement(self):
        api = self.web_server.pro_api
        api.library.configure(str(self.songs))
        (self.songs / "added.wav").touch()
        upload = self.root / "new.wav"
        sf.write(upload, np.zeros(160000), 16000)
        entered, release = threading.Event(), threading.Event()
        waiting = asyncio.Event()
        wait = api._wait_for_library

        def read_tags(_):
            entered.set()
            if not release.wait(8):
                raise TimeoutError("metadata reader not released")
            return {}

        async def observe_upload():
            waiting.set()
            await wait()

        with patch("music_library.read_tags", read_tags), \
                patch.object(api, "_wait_for_library", observe_upload):
            scan = asyncio.create_task(self.client.post("/api/pro/library", json={"action": "scan"}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                job = asyncio.create_task(self.client.post("/api/pro/music-upload", data=upload.read_bytes()))
                await asyncio.wait_for(waiting.wait(), 3)
                self.assertFalse(api.music.running)
            finally:
                release.set()
            self.assertEqual((await scan).status, 200)
            self.assertEqual((await job).status, 200)
        self.assertEqual(len(api.library.tracks), 2)
        self.assertTrue(api.music.running)
        self.assertEqual(len(api.music._full_pcm), 320000)
        self.assertFalse(api.playback.queue)
        self.assertIsNone(api.playback.current)

    async def test_shutdown_cancels_manual_scan_before_publish(self):
        api = self.web_server.pro_api
        api.library.configure(str(self.songs))
        initial = api.library.status()
        settings = api.library.settings.read_bytes()
        other = self.root / "other"
        other.mkdir()
        (other / "replacement.wav").touch()
        entered, release = threading.Event(), threading.Event()

        def delayed_tags(_):
            entered.set()
            if not release.wait(8):
                raise TimeoutError("metadata reader not released")
            return {}

        with patch("music_library.read_tags", delayed_tags):
            job = asyncio.create_task(self.client.post(
                "/api/pro/library", json={"action": "configure", "root": str(other)}
            ))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                api.cancel_scans()
                self.assertEqual((await asyncio.wait_for(job, 2)).status, 503)
                self.assertTrue(api._scan_worker.is_alive())
                # Stopping playback must not wait for a slow media file.
                await asyncio.wait_for(asyncio.to_thread(api.playback.stop, False), 2)
                with self.assertRaises(RuntimeError):
                    self.web_server.check_reinit_allowed()
            finally:
                release.set()
                await asyncio.gather(job, return_exceptions=True)
                await asyncio.to_thread(api._scan_worker.join, 3)
        self.assertFalse(api._scan_worker.is_alive())
        self.assertEqual(initial, api.library.status())
        self.assertEqual(settings, api.library.settings.read_bytes())

    async def test_folder_switch_keeps_old_state_only_on_failure(self):
        api = self.web_server.pro_api
        async def configure(folder):
            return await self.client.post(
                "/api/pro/library", json={"action": "configure", "root": str(folder)}
            )

        self.assertEqual((await configure(self.songs)).status, 200)
        track = api.library.tracks[0]
        api.playback.play(track["id"])
        api.playback.pause()
        api.playback.candidates = [track]
        settings = api.library.settings.read_bytes()
        other = self.root / "other"
        other.mkdir()
        sf.write(other / "另一个歌手 - 新歌.wav", np.zeros(3200), 16000)
        self.assertEqual((await configure(self.root / "missing")).status, 400)
        with patch("music_library.os.walk", side_effect=OSError("scan failed")):
            self.assertGreaterEqual((await configure(other)).status, 400)
        with patch.object(Path, "replace", side_effect=OSError("settings unavailable")):
            self.assertEqual((await configure(other)).status, 400)
        self.assertEqual(api.library.settings.read_bytes(), settings)
        self.assertEqual(api.library.tracks, [track])
        self.assertEqual(api.playback.current, track)
        self.assertTrue(api.music.paused)
        self.assertTrue(api.music._full_pcm)
        self.assertEqual((await configure(other)).status, 200)
        self.assertEqual(api.library.tracks[0]["title"], "新歌")
        self.assertIsNone(api.playback.current)
        self.assertFalse(api.playback.queue or api.playback.candidates)
        self.assertFalse(api.music._full_pcm or api.music.paused)
        self.assertEqual((api.music.duration, api.music.position), (0., 0.))
        for action in ("resume", "next", "previous"):
            response = await self.client.post("/api/pro/music", json={"action": action})
            self.assertEqual(response.status, 400)
            self.assertFalse(api.music.running)

        api.playback.play(api.library.tracks[0]["id"])
        api.playback.pause()
        with patch.object(api.music, "_stop", side_effect=RuntimeError("timeout")):
            response = await configure(self.songs)
        self.assertEqual(response.status, 400)
        self.assertIn("曲库已更新", (await response.json())["error"])
        self.assertEqual(api.library.tracks, [track])
        self.assertIsNone(api.playback.current)
        self.assertFalse(api.playback.queue or api.music._full_pcm or api.music.paused)
        with self.assertRaises(ValueError):
            api.playback.resume()

    async def test_malformed_commands_and_root_are_rejected(self):
        for url, payload in (
            ("/api/pro/library", {"action": "configure", "root": "relative"}),
            ("/api/pro/music", {"track_id": "../../file"}),
            ("/api/pro/music", {"url": "https://example.invalid/file.wav", "visual": "fluid"}),
            ("/api/pro/music", {"action": "options", "repeat": "bad"}),
        ):
            r = await self.client.post(url, json=payload)
            self.assertEqual(r.status, 400, await r.text())


if __name__ == "__main__":
    unittest.main()
