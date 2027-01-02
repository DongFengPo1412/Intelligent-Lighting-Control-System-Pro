"""Read-only local music catalog and a serialized playback queue.

Only the configured folder is scanned. Runtime configuration belongs to the
application data directory; audio files are never copied, renamed or modified.
"""

import hashlib
from collections import Counter
from contextlib import contextmanager, nullcontext
from difflib import SequenceMatcher
from functools import lru_cache
import json
import os
from pathlib import Path
import random
import re
import tempfile
import threading
import time
import unicodedata
import uuid

from turn_scope import check_command, pending_command


EXTENSIONS = {".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a", ".aac"}


class TrackUnavailable(OSError):
    """A catalog entry can disappear between scanning and playback."""


def normalized(text):
    return "".join(
        c for c in unicodedata.normalize("NFKC", str(text)).casefold() if c.isalnum()
    )


@lru_cache(maxsize=100000)
def pronunciation(text):
    from pypinyin import lazy_pinyin

    return normalized("".join(lazy_pinyin(text)))


def search_words(query):
    query = str(query).strip()
    for alias, name in (
        ("艾伦沃克", "Alan Walker"),
        ("艾兰沃克", "Alan Walker"),
        ("周董", "周杰伦"),
        ("周杰人", "周杰伦"),
        ("周杰仁", "周杰伦"),
        ("周杰轮", "周杰伦"),
        ("米津玄师", "米津玄師"),
        ("米金玄师", "米津玄師"),
        ("米津弦师", "米津玄師"),
        ("米津悬师", "米津玄師"),
        ("米津老师", "米津玄師"),
        ("莱蒙", "Lemon"),
        ("雷蒙", "Lemon"),
        ("来梦", "Lemon"),
        ("乐门", "Lemon"),
    ):
        query = query.replace(alias, name)
    return [
        normalized(word)
        for word in re.split(r"\s+|的|[《》\"“”，,。]", query)
        if normalized(word)
    ]


def safe_directory(path, root):
    try:
        return (
            not (getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
            and not path.is_symlink()
            and path.resolve().is_relative_to(root)
        )
    except OSError:
        return False


def read_tags(path):
    try:
        import av
    except (ImportError, OSError):
        return {}

    try:
        with av.open(str(path)) as container:
            return {
                key: str(container.metadata.get(key, "")).strip()[:500]
                for key in ("title", "artist")
            }
    except (av.error.FFmpegError, OSError, EOFError, ValueError):
        # Incomplete metadata must not prevent indexing the rest of the folder.
        return {}


class MusicLibrary:
    def __init__(self, settings, tag_cache=None):
        self.settings = Path(settings)
        self.root = os.environ.get("KURISU_MUSIC_DIR", "")
        self.tracks = []
        self.catalog_revision = uuid.uuid4().hex
        self._paths = {}
        self.lock = threading.RLock()
        self.error = None
        self.scanning = False
        self.tag_cache = Path(tag_cache) if tag_cache else None
        self._tags = {}
        if self.tag_cache and self.tag_cache.exists():
            try:
                self._tags = json.loads(self.tag_cache.read_text(encoding="utf-8"))
                if not isinstance(self._tags, dict):
                    self._tags = {}
            except (OSError, ValueError):
                self._tags = {}
        if not self.root and self.settings.exists():
            try:
                self.root = json.loads(self.settings.read_text(encoding="utf-8")).get(
                    "root", ""
                )
            except (OSError, ValueError, AttributeError):
                self.error = "无法读取曲库设置，请重新选择音乐文件夹。"

    def configure(self, root, *, cancelled=None, playback=None):
        if (
            not isinstance(root, str)
            or not root.strip()
            or not Path(root).is_absolute()
        ):
            raise ValueError("请选择电脑上存在的绝对路径文件夹。")
        try:
            folder = Path(root).resolve(strict=True)
        except OSError as exc:
            raise ValueError("音乐文件夹不存在或无法访问，请检查磁盘连接。") from exc
        if not folder.is_dir():
            raise ValueError("曲库路径必须是文件夹。")
        return self.scan(new_root=str(folder), cancelled=cancelled, playback=playback)

    @contextmanager
    def _save_root(self, root):
        """Prepare the file outside the queue lock; replace it only at commit."""
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.settings.parent, delete=False) as output:
            pending = Path(output.name)
        try:
            pending.write_text(json.dumps({"root": root}, ensure_ascii=False), encoding="utf-8")
            yield pending
        finally:
            pending.unlink(missing_ok=True)

    def scan(self, *, new_root=None, cancelled=None, playback=None):
        with self.lock:
            if self.scanning:
                raise ValueError("曲库正在扫描，请稍后再试。")
            root = self.root if new_root is None else new_root
            if not root:
                raise ValueError("请先设置曲库文件夹。")
            self.scanning = True
        try:
            folder = Path(root).resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("曲库目录不可用，请检查磁盘连接。")
            tracks, paths, tags_cache = [], {}, {}
            def check_root(error):
                if not error.filename or Path(error.filename) == folder:
                    raise error

            # Do not follow directory links or junctions into another library.
            for directory, dirs, names in os.walk(folder, followlinks=False, onerror=check_root):
                if cancelled is not None and cancelled.is_set():
                    return
                dirs[:] = [
                    d for d in dirs if safe_directory(Path(directory) / d, folder)
                ]
                for name in names:
                    if cancelled is not None and cancelled.is_set():
                        return
                    path = Path(directory) / name
                    if path.suffix.lower() not in EXTENSIONS:
                        continue
                    try:
                        resolved = path.resolve(strict=True)
                        if (
                            not resolved.is_relative_to(folder)
                            or not resolved.is_file()
                        ):
                            continue
                        relative = str(resolved.relative_to(folder))
                        key = hashlib.sha256(
                            (str(folder) + "\0" + relative).encode("utf-8")
                        ).hexdigest()[:24]
                        artist, sep, title = path.stem.partition(" - ")
                        if not sep:
                            artist, sep, title = path.stem.partition("-")
                            if not sep:
                                artist, title = "", path.stem
                        stat = resolved.stat()
                        signature = [stat.st_size, stat.st_mtime_ns]
                        tags = self._tags.get(key, {})
                        if (
                            not isinstance(tags, dict)
                            or tags.get("signature") != signature
                        ):
                            tags = dict(signature=signature, **read_tags(resolved))
                        tags_cache[key] = tags
                        title = tags.get("title") or title
                        artist = tags.get("artist") or artist
                        tracks.append(
                            dict(
                                id=key,
                                title=title,
                                artist=artist.replace(" _ ", " / "),
                                filename=name,
                                format=path.suffix[1:].upper(),
                            )
                        )
                        paths[key] = resolved
                    except OSError:
                        continue
                    if len(tracks) >= 100000:
                        raise ValueError("曲库超过 100000 首，请选择更小的目录。")
            if cancelled is not None and cancelled.is_set():
                return
            tracks.sort(
                key=lambda t: (normalized(t["artist"]), normalized(t["title"]), t["id"])
            )
            # Keep disk traversal outside the queue lock. Publish and detach
            # as one queue operation, in the same lock order as play/seek.
            settings = self._save_root(root) if new_root is not None else nullcontext()
            queue = playback.operations if playback is not None else nullcontext()
            with settings as pending, queue:
                with self.lock:
                    if cancelled is not None and cancelled.is_set():
                        return
                    if pending is not None:
                        pending.replace(self.settings)
                        self.root = root
                    self.tracks, self._paths, self.error = tracks, paths, None
                    self._tags = tags_cache
                    # The same path and count can still mean different files.
                    self.catalog_revision = uuid.uuid4().hex
                if playback is not None:
                    try:
                        playback.detach(restore=True)
                    except (OSError, RuntimeError) as exc:
                        raise RuntimeError(f"曲库已更新，但原播放未正常结束：{exc}") from exc
            if self.tag_cache:
                try:
                    self.tag_cache.parent.mkdir(parents=True, exist_ok=True)
                    self.tag_cache.write_text(
                        json.dumps(tags_cache, ensure_ascii=False), encoding="utf-8"
                    )
                except OSError:
                    pass  # The in-memory catalog remains usable without caching.
        except (OSError, ValueError) as exc:
            if cancelled is not None and cancelled.is_set():
                return
            # The scan status also reaches the web UI. Keep OS paths out of errors.
            message = (
                "请检查曲库目录和读写权限后重新扫描。"
                if isinstance(exc, OSError) else str(exc)
            )
            if new_root is not None:
                raise ValueError(f"无法切换曲库：{message}") from exc
            with self.lock:
                self.error = message
        finally:
            with self.lock:
                self.scanning = False
        return self.status()

    def status(self):
        with self.lock:
            return dict(
                root=self.root,
                count=len(self.tracks),
                catalog_revision=self.catalog_revision,
                scanning=self.scanning,
                error=self.error,
            )

    def search(self, query="", offset=0, limit=30):
        if not isinstance(query, str) or len(query) > 300:
            raise ValueError("搜索词过长。")
        if (
            type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= 100
        ):
            raise ValueError("分页参数无效。")
        # A scan replaces the list, never mutates it. Rank this snapshot
        # outside the lock and return its own metadata, even during a rescan.
        with self.lock:
            tracks, catalog = self.tracks, self.status()
        matches = self.ranked_matches(query, tracks=tracks)
        return dict(
            **catalog,
            total=len(matches),
            items=matches[offset : offset + limit],
            offset=offset,
            limit=limit,
        )

    def ranked_matches(self, query="", *, tracks=None):
        """The web results and sequential queue use one order before pagination."""
        words = search_words(query)
        matches = self.all_matches(query, tracks=tracks)
        whole = "".join(words)
        if whole:
            matches.sort(
                key=lambda t: (
                    normalized(t["title"]) != whole,
                    normalized(t["artist"] + t["title"]) != whole,
                    len(normalized(t["title"])),
                )
            )
        return matches

    def all_matches(self, query="", *, tracks=None):
        words = search_words(query)
        if tracks is None:
            with self.lock:
                tracks = self.tracks
        matches = [
            dict(t)
            for t in tracks
            if all(w in normalized(t["artist"] + t["title"]) for w in words)
        ]
        if (
            matches
            or not re.search(r"[\u4e00-\u9fff]", query)
            or sum(map(len, words)) < 2
        ):
            return matches
        sounds = [pronunciation(w) for w in words]
        return [
            dict(t)
            for t in tracks
            if all(w in pronunciation(t["artist"] + t["title"]) for w in sounds)
        ]

    def speech_hints(self):
        with self.lock:
            names = Counter(
                t["artist"].split("/")[0] for t in self.tracks if t["artist"]
            )
        return "，".join(name[:40] for name, _ in names.most_common(15))

    def suggest(self, query):
        words = search_words(query)
        if not words or len(re.findall(r"[\u4e00-\u9fff]", query)) < 3:
            return []
        result = []
        with self.lock:
            tracks = list(self.tracks)
        for track in tracks:
            title = re.sub(r"[（(].*?[）)]", "", track["title"])
            if len(words) > 1:
                artist_score = SequenceMatcher(
                    None,
                    pronunciation("".join(words[:-1])),
                    pronunciation(track["artist"]),
                ).ratio()
                title_score = SequenceMatcher(
                    None, pronunciation(words[-1]), pronunciation(title)
                ).ratio()
                if artist_score < 0.55 or title_score < 0.8:
                    continue
                score = 0.8 * title_score + 0.2 * artist_score
                strong = artist_score >= 0.58 and title_score >= 0.86 and score >= 0.82
            else:
                score = max(
                    SequenceMatcher(
                        None, pronunciation(words[0]), pronunciation(title)
                    ).ratio(),
                    SequenceMatcher(
                        None,
                        pronunciation(words[0]),
                        pronunciation(track["artist"] + title),
                    ).ratio(),
                )
                if score < 0.75:
                    continue
                strong = score >= 0.9
            result.append(dict(track, match_score=round(score, 4), strong_match=strong))
        return sorted(result, key=lambda item: -item["match_score"])[:10]

    def get(self, track_id):
        with self.lock:
            return next((dict(t) for t in self.tracks if t["id"] == track_id), None)

    def path(self, track_id):
        with self.lock:
            path = self._paths.get(track_id)
            root = self.root
        if path is None:
            raise ValueError("曲目不存在，请刷新曲库后重新选择。")
        try:
            resolved = path.resolve(strict=True)
            folder = Path(root).resolve(strict=True)
            available = resolved.is_relative_to(folder) and resolved.is_file()
        except OSError as exc:
            raise TrackUnavailable("无法读取曲目文件，请检查文件后重新扫描曲库。") from exc
        if not available:
            raise ValueError("歌曲已移出曲库，请重新扫描。")
        return resolved


class LibraryPlayback:
    def __init__(self, library, player):
        self.library, self.player = library, player
        self.controller = player.controller
        self.operations = threading.RLock()
        self.state = threading.RLock()
        self.queue = []
        self.sequential = []
        self.cursor = -1
        self.current = None
        self.repeat = "off"
        self.order = "sequential"
        self.generation = 0
        # A stop retires a drag even though it keeps the decoded PCM and attempt.
        self._stop_epoch = 0
        self.error = None
        self.candidates = []
        # Unlike the end watcher, pending lookups survive automatic advance.
        self.selection_epoch = 0

    def _seek_token(self):
        player = self.player
        attempt = getattr(getattr(player, "cancel", None), "request_id", None)
        if not attempt:
            return None
        active = (getattr(player, "running", False) or getattr(player, "paused", False)
                  or getattr(player, "stop_pending", False))
        return f"{attempt}.{self._stop_epoch}.{int(active)}"

    def status(self):
        with self.state:
            player_error = getattr(self.player, "error", None)
            attempt = getattr(getattr(self.player, "cancel", None), "request_id", None)
            # A rejected transition has no new player attempt. Do not tag the
            # queue notice with the ID of the preceding, successful track.
            if self.error and not player_error:
                attempt = None
            return dict(
                current=self.current,
                queue_count=len(self.queue),
                queue_index=self.cursor,
                repeat=self.repeat,
                order=self.order,
                error=player_error or self.error,
                music_attempt=attempt,
                seek_token=self._seek_token(),
                stop_pending=getattr(self.player, "stop_pending", False),
                position=round(self.player.position, 2),
                duration=round(self.player.duration, 2),
                paused=bool(getattr(self.player, "paused", False)),
                candidates=self.candidates,
            )

    def playback_phase(self):
        """Read while holding queue and player operations, in that order."""
        player = self.player
        if getattr(player, "stop_pending", False):
            return "stop_pending"
        if player.running:
            if getattr(self.controller, "port", None) == "SIMULATION":
                return "simulated"
            return "sending" if getattr(player.cancel, "sent_bytes", 0) else "preparing"
        return "paused" if player.paused else "idle"

    def set_options(self, repeat=None, order=None):
        if repeat is not None and repeat not in ("off", "all", "one"):
            raise ValueError("循环方式无效。")
        if order is not None and order not in ("sequential", "shuffle"):
            raise ValueError("播放顺序无效。")
        with self.operations, self.state:
            check_command()
            if repeat is not None:
                self.repeat = repeat
            if order is not None and order != self.order:
                self.order = order
                current = self.current["id"] if self.current else None
                if order == "shuffle":
                    ids = [key for key in self.queue if key != current]
                    random.shuffle(ids)
                    if current:
                        ids.insert(0, current)
                else:
                    ids = list(self.sequential)
                self.queue = ids
                self.cursor = ids.index(current) if current in ids else -1
        return self.status()

    def play(self, track_id, visual="fluid", scope="", single=False):
        if type(single) is not bool:
            raise ValueError("单曲播放参数无效。")
        if not isinstance(scope, str) or len(scope) > 300:
            raise ValueError("播放范围无效。")
        if visual not in ("fluid", "spectrum"):
            raise ValueError("请选择音乐光环或频谱。")
        if not self.library.get(track_id):
            raise ValueError("曲目不存在。")
        with self.operations:
            check_command()
            ids = (
                [track_id]
                if single
                else [t["id"] for t in self.library.ranked_matches(scope)]
            )
            if track_id not in ids:
                ids = [track_id]
            sequential = list(ids)
            if self.order == "shuffle":
                ids.remove(track_id)
                random.shuffle(ids)
                ids.insert(0, track_id)
            self._start(track_id, ids, ids.index(track_id), visual)
            self.sequential = sequential
            return self.status()

    def _start(self, track_id, ids, cursor, visual, *, automatic=False):
        path = self.library.path(track_id)
        # Decode errors do not announce success or replace the current song.
        self.player.play_file(path, fluid=visual == "fluid", automatic=automatic)
        with self.state:
            self.generation += 1
            self.queue, self.cursor = list(ids), cursor
            self.current = self.library.get(track_id)
            self.error = None
            # A song can end while the listener is choosing among matches.
            if not automatic:
                self.selection_epoch += 1
                self.candidates = []
        self._watch_end()

    def _watch_end(self):
        worker = self.player.thread
        if worker:
            try:
                threading.Thread(
                    target=self._after_song, args=(worker, self.generation), daemon=True
                ).start()
            except RuntimeError as exc:
                # Playback is already committed. Do not report a failed switch
                # or let a stale watcher advance this generation.
                with self.state:
                    self.error = f"Playback monitor unavailable: {exc}"
                # Do not join or wait on the queue lock from the playback thread.
                # Pair this registration with its final display-lock check.
                with self.player.display_lock:
                    attempt = self.player.cancel
                    if self.player.running:
                        attempt.end_fallback = self._restore_display
                        return
                if not attempt.is_set() and not self.player.paused:
                    self._restore_display(attempt)

    def _after_song(self, worker, generation):
        worker.join()
        with self.operations:
            if generation != self.generation or self.player.cancel.is_set():
                return
            if self.player.error:
                self.error = self.player.error
                if not self.player.paused and not self.player.stop_pending:
                    self._restore_display()
                return
            try:
                # Temporary uploads have no catalog position, even after resume/seek.
                if not 0 <= self.cursor < len(self.queue):
                    self._restore_display()
                    return
                if self.repeat == "one":
                    index = self.cursor
                elif self.cursor + 1 < len(self.queue):
                    index = self.cursor + 1
                elif self.repeat == "all" and self.queue:
                    index = 0
                else:
                    self._restore_display()
                    return
                visual = "fluid" if self.player.visual_fluid else "spectrum"
                self._start(self.queue[index], self.queue, index, visual, automatic=True)
            except (OSError, ValueError, RuntimeError, ConnectionError) as exc:
                with self.state:
                    self.error = f"自动切歌失败：{exc}"
                if not self.player.paused and not self.player.stop_pending:
                    self._restore_display()

    def step(self, direction):
        with self.operations:
            check_command()
            if not self.queue:
                raise ValueError("还没有播放列表，请先点一首歌。")
            index = (self.cursor + direction) % len(self.queue)
            self._start(
                self.queue[index],
                self.queue,
                index,
                "fluid" if self.player.visual_fluid else "spectrum",
            )
            return self.status()

    def pause(self):
        with self.operations:
            check_command()
            try:
                paused = self.player.pause()
            except ConnectionError:
                # A local pause already took effect even if the ACK is pending.
                if self.player.stop_pending:
                    self.selection_epoch += 1
                raise
            self.selection_epoch += 1
            if paused is None:
                self._restore_display()
                raise ValueError("音乐已停止，无法暂停。")
            self.generation += 1
        return self.status()

    def resume(self):
        with self.operations:
            check_command()
            if self.player.running and not getattr(self.player, "stop_pending", False):
                return self.status()
            if not getattr(self.player, "_full_pcm", b"") and self.current:
                return self.play(
                    self.current["id"],
                    visual="fluid" if self.player.visual_fluid else "spectrum",
                )
            self.player.resume()
            with self.state:
                self.generation += 1
                self.selection_epoch += 1
                self.error = None
            self._watch_end()
            return self.status()

    def seek(self, position_seconds, seek_token=None):
        with self.operations:
            if seek_token is not None and seek_token != self._seek_token():
                raise ValueError("播放状态已改变，本次定位未执行。")
            if not self.current and not getattr(self.player, "_full_pcm", b""):
                raise ValueError("当前没有正在播放的歌曲。")
            was_running = self.player.running or not getattr(self.player, "paused", False)
            self.player.seek(position_seconds)
            with self.state:
                self.generation += 1
                self.selection_epoch += 1
                self.error = None
            if was_running:
                self._watch_end()
        return self.status()

    def stop(self, restore=True, *, expected_attempt=None):
        with self.operations:
            # Match the queue -> player lock order used by play/seek. Only an
            # implicit chat interruption is tied to an observed playback attempt.
            with getattr(self.player, "operations", nullcontext()):
                check_command()
                if expected_attempt is not None:
                    if self.player.cancel is not expected_attempt:
                        return self.status()
                    # Pause keeps the same attempt. A queued chat must leave its
                    # resume point intact, but still drain an unconfirmed stop.
                    if self.player.paused and not self.player.running:
                        if self.player.stop_pending:
                            # Drain the interrupted stream without retiring its resume point.
                            with pending_command(None):
                                self.player.stop(keep_paused=True)
                        return self.status()
                self.generation += 1
                self._stop_epoch += 1
                self.selection_epoch += 1
                # Once committed, finish draining and checking the device ACK
                # even if the requesting turn is replaced during the join.
                with pending_command(None):
                    self.player.stop()
            if restore:
                self._restore_display()
        return self.status()

    def _clear_queue(self):
        with self.state:
            self.generation += 1
            self.selection_epoch += 1
            self.current, self.queue, self.cursor = None, [], -1
            self.sequential = []
            self.error, self.candidates = None, []

    def play_upload(self, raw, fluid):
        with self.operations:
            # Drop the library queue only after decoding and board acceptance.
            self.player.play(raw, fluid)
            self._clear_queue()
            self._watch_end()

    def detach(self, *, restore=False):
        with self.operations:
            self._clear_queue()
            self.player.stop(forget=True)
            if restore:
                self._restore_display()

    def _restore_display(self, attempt=None):
        owner = getattr(self.player, "display_owner", None)
        if owner is None or (attempt is not None and owner is not attempt):
            return
        # Never block a manual mode command behind a frame read or a retry.
        # Recheck ownership under the write lock before committing the change.
        try:
            deadline = time.monotonic() + 1.0
            while self.player.display_owner is owner:
                frame = self.controller.frame()
                if frame.get("error") != "telemetry_busy":
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                time.sleep(min(0.05, remaining))
            else:
                return
            if frame.get("status", "ok") != "ok":
                return
            with self.player.display_lock:
                if self.player.display_owner is not owner or self.player.running:
                    return
                if frame.get("mode") not in (15, 30) or self.controller.set_mode(17):
                    self.player.display_owner = None
        except (AttributeError, OSError, ConnectionError):
            pass
