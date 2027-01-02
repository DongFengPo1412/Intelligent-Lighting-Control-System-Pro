"""
未来道具研究所 · 牧濑红莉栖具身交互 Web Server
基于 aiohttp 异步全双工架构，提供局域网 WiFi HTTP / WebSocket 双通道控制
支持手机浏览器即开即用、实体板载 MAX98357A 语音播报、16x16 矩阵光影控制与街机手柄搓招
"""

import sys
import os
import json
import asyncio
import socket
import time
import threading
from collections import deque
from typing import Set, Optional, Dict, List
from aiohttp import web

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

from kurisu_agent import KurisuAgent
from memory_store import MemoryCleared, memory_job
from turn_scope import CommandCancelled, pending_command
from light_controller import (
    ArcadeSelectionChanged, get_light_controller, is_active_controller, release_light_controller,
)

# ==========================================
# 全局状态与实例初始化
# ==========================================
print("[WebServer] 正在载入牧濑红莉栖具身多模态大脑与硬件驱动...")
agent = None
controller = None
voice = None
pro_api = None

server_loop: Optional[asyncio.AbstractEventLoop] = None
listener = None

active_websockets: Set[web.WebSocketResponse] = set()

def get_local_ip(board_ip: Optional[str] = None) -> str:
    """自动获取本机局域网 IPv4 地址"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Route toward the board instead of a VPN's default Internet interface.
        s.connect((board_ip or "8.8.8.8", 8888))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

HOST_IP = '127.0.0.1'
WEB_PORT = 8080
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_app")

# ==========================================
# 异步事件广播
# ==========================================
async def broadcast_ws(payload: dict):
    """向所有在线手机 Web 客户端广播实时事件"""
    if not active_websockets:
        return
    msg = json.dumps(payload, ensure_ascii=False)
    dead_sockets = set()
    for ws in list(active_websockets):
        try:
            await ws.send_str(msg)
        except Exception:
            dead_sockets.add(ws)
    for dead in dead_sockets:
        active_websockets.discard(dead)

# ==========================================
# REST API 路由处理与交互生命周期管理
# ==========================================
class ChatJob:
    """每次聊天交互的工作记录（覆盖准备、排队、执行与收尾全生命周期）"""
    def __init__(self, job_id: int, message: str, state: str = "preparing"):
        self.job_id = job_id
        self.message = message
        self.state = state  # "preparing", "queued", "running", "completed", "failed", "queued_cancelled", "running_cancelled"
        self.done_event = threading.Event()
        self.start_time = time.monotonic()
        self.cancel_requested = False
        self.started = False
        self.finished = False
        self.error: Optional[str] = None
        self.owns_pause: bool = False

    def is_done(self) -> bool:
        return self.done_event.is_set()

    def is_active(self) -> bool:
        return not self.done_event.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self.done_event.wait(timeout=timeout)

    def mark_done(self, state: str, error: Optional[str] = None):
        self.state = state
        self.finished = True
        if error:
            self.error = error
        self.done_event.set()

    def __repr__(self) -> str:
        return f"<ChatJob id={self.job_id} state={self.state} done={self.is_done()}>"


import weakref

class _LoopBoundAsyncLock:
    """Per-event-loop asyncio.Lock wrapper so multiple asyncio.run() lifecycles never collide."""

    def __init__(self):
        self._locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

    def _current(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    async def __aenter__(self):
        return await self._current().acquire()

    async def __aexit__(self, exc_type, exc, tb):
        self._current().release()

    def locked(self) -> bool:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        lock = self._locks.get(loop)
        return bool(lock and lock.locked())

shutting_down = False
chat_job_lock = threading.Lock()
active_chat_jobs: Dict[int, ChatJob] = {}
_chat_job_counter = 0
active_chat_threads: Set[threading.Thread] = set()
active_chat_tasks: Set[asyncio.Task] = set()
chat_lock = _LoopBoundAsyncLock()
active_chat_turn_task: Optional[asyncio.Task] = None
active_chat_turn_cancel: Optional[threading.Event] = None
active_chat_turn_id: int = 0


class ChatPauseCoordinator:
    """Thread-safe, deadlock-free ownership tracker for listener pause/resume across preempting chat turns."""

    MAX_RETIRED_TURNS = 256

    def __init__(self):
        self._lock = threading.RLock()
        # Dedicated serializer for slow hardware listener.pause()/resume() transitions.
        # Lock order invariant: ALWAYS acquire _hw_lock before _lock (never _lock before _hw_lock).
        self._hw_lock = threading.Lock()
        self._listener_id: Optional[int] = None
        self._active_owners: Set[int] = set()
        self._released_turns: Set[int] = set()
        self._released_order: deque = deque()
        self._resume_pending: bool = False
        self._resume_in_progress: bool = False
        self._voice_turn = None
        self._transition_seq: int = 0

    def _mark_retired_locked(self, turn_id: int):
        if turn_id in self._released_turns:
            return
        self._released_turns.add(turn_id)
        self._released_order.append(turn_id)
        while len(self._released_order) > self.MAX_RETIRED_TURNS:
            old = self._released_order.popleft()
            self._released_turns.discard(old)

    def _sync_listener_locked(self, target_listener) -> Optional[int]:
        lid = id(target_listener) if target_listener is not None else None
        if lid != self._listener_id:
            self._listener_id = lid
            self._voice_turn = None
            self._active_owners.clear()
            self._released_turns.clear()
            self._released_order.clear()
            self._resume_pending = False
            self._resume_in_progress = False
            self._transition_seq += 1
        return lid

    def _on_before_resume_handoff(self):
        """Hook invoked after releasing _lock and before acquiring _hw_lock (no-op in production)."""
        pass

    def adopt_voice_pause(self, target_listener, voice_turn: int, owner: int) -> bool:
        # Only a live async command can transfer a pause. Never take ownership
        # of a manual stop, a music pause or a wake interrupt.
        with self._lock:
            if (voice_turn is None or not getattr(target_listener, '_turn_in_flight', False)
                    or voice_turn != target_listener._active_turn_id
                    or not target_listener.is_listening or not target_listener.is_paused
                    or getattr(target_listener, '_music_suspended', False)):
                return False
            self._sync_listener_locked(target_listener)
            self._active_owners.add(owner)
            self._voice_turn = voice_turn
            self._transition_seq += 1
            self._resume_pending = False
            return True

    def prepare_pause(self, target_listener, turn_id: int) -> tuple:
        """Register turn_id as a pause owner if pause is free or already owned/handing-off by chat.

        Returns (owns_pause, need_hardware_pause_call).
        Never waits on _hw_lock, so slow listener hardware calls cannot block or deadlock turn intake.
        """
        with self._lock:
            self._sync_listener_locked(target_listener)
            if target_listener is None:
                return False, False
            if self._active_owners:
                # Preempting an in-flight chat turn: inherit pause responsibility without double-pausing.
                self._active_owners.add(turn_id)
                self._released_turns.discard(turn_id)
                self._transition_seq += 1
                self._resume_pending = False
                return True, False
            if self._resume_pending:
                # Previous turn already left _active_owners and intends to resume,
                # but has NOT executed listener.resume() yet: cancel pending resume and keep paused.
                self._active_owners.add(turn_id)
                self._released_turns.discard(turn_id)
                self._transition_seq += 1
                self._resume_pending = False
                return True, False
            if self._resume_in_progress:
                # Previous turn is currently inside listener.resume() outside _lock:
                # Wait in execute_pause() behind _hw_lock after releasing _lock, then re-pause cleanly.
                self._active_owners.add(turn_id)
                self._released_turns.discard(turn_id)
                self._transition_seq += 1
                return True, True
            if getattr(target_listener, 'is_paused', False):
                # The ASR thread has already paused but its coroutine may still
                # be queued. Share this pause only with the matching live turn.
                voice_turn = getattr(target_listener, '_active_turn_id', None)
                return self.adopt_voice_pause(target_listener, voice_turn, turn_id), False
            self._active_owners.add(turn_id)
            self._released_turns.discard(turn_id)
            self._transition_seq += 1
            return True, True

    def execute_pause(self, target_listener):
        """Serialize hardware pause behind any in-flight resume transition without holding _lock."""
        if target_listener is None:
            return
        with self._hw_lock:
            with self._lock:
                if id(target_listener) != self._listener_id or not self._active_owners:
                    return
                if getattr(target_listener, 'is_paused', False):
                    return
            target_listener.pause()

    def interrupt_web(self, target_listener, owner):
        # Wake acknowledgement now owns capture. Older workers can finish
        # later, but must not resume the mic or flush newly queued audio.
        with self._lock:
            if id(target_listener) != self._listener_id:
                return
            self._active_owners = {t for t in self._active_owners if t > owner}
            if not self._active_owners:
                self._voice_turn = None
                self._resume_pending = False
                self._transition_seq += 1

    def rollback_failed_pause(self, target_listener, turn_id: int):
        with self._lock:
            lid = id(target_listener) if target_listener is not None else None
            if lid != self._listener_id:
                return
            self._active_owners.discard(turn_id)
            self._mark_retired_locked(turn_id)
            self._transition_seq += 1
            if not self._active_owners:
                self._resume_pending = False

    def release(self, target_listener, turn_id: int, is_shutting_down: bool = False) -> bool:
        """Release turn_id's pause claim; calls listener.resume() once when last owner exits."""
        my_seq = None
        with self._lock:
            if target_listener is None or id(target_listener) != self._listener_id:
                return False
            if turn_id in self._released_turns:
                return False
            self._mark_retired_locked(turn_id)
            if turn_id not in self._active_owners:
                return False
            self._active_owners.discard(turn_id)
            if self._active_owners:
                # Newer/concurrent chat turn still owns pause; wait until the final owner finishes.
                return False
            if (is_shutting_down or getattr(target_listener, '_music_suspended', False)
                    or not getattr(target_listener, 'is_listening', True)
                    or (self._voice_turn is not None and
                        (not target_listener.is_paused or target_listener._turn_in_flight))):
                self._voice_turn = None
                self._resume_pending = False
                return False
            self._transition_seq += 1
            my_seq = self._transition_seq
            self._resume_pending = True

        self._on_before_resume_handoff()

        with self._hw_lock:
            with self._lock:
                if (
                    id(target_listener) != self._listener_id
                    or self._active_owners
                    or not self._resume_pending
                    or self._transition_seq != my_seq
                    or getattr(target_listener, '_music_suspended', False)
                    or not getattr(target_listener, 'is_listening', True)
                    or (self._voice_turn is not None and target_listener._turn_in_flight)
                ):
                    if (not self._active_owners and id(target_listener) == self._listener_id
                            and self._transition_seq == my_seq):
                        self._resume_pending = False
                    return False
                self._resume_pending = False
                voice_turn, self._voice_turn = self._voice_turn, None
                if voice_turn is not None and not target_listener.is_paused:
                    return False
                self._resume_in_progress = True
            try:
                target_listener.resume()
                if (voice_turn is not None and voice_turn == target_listener._active_turn_id
                        and target_listener.is_listening and not target_listener.is_paused):
                    target_listener._update_board_led('active' if target_listener.is_awake else 'listening')
                return True
            finally:
                with self._lock:
                    if id(target_listener) == self._listener_id:
                        self._resume_in_progress = False


chat_pause_coordinator = ChatPauseCoordinator()


def get_active_chat_jobs() -> List[ChatJob]:
    """线程安全地获取当前在途聊天工作记录快照"""
    lock = globals().get('chat_job_lock')
    jobs = globals().get('active_chat_jobs')
    if lock is None or jobs is None:
        return []
    with lock:
        return list(jobs.values())


def _live_service_threads(api, voice_listener):
    """Use the same worker set for shutdown and restart eligibility."""
    candidates = [getattr(voice_listener, name, None) for name in (
        '_process_thread', '_worker_thread', '_watchdog_thread',
        '_teardown_thread', '_barge_thread', '_startup_thread',
    )]
    for name in ('vision', 'music'):
        worker = getattr(getattr(api, name, None), 'thread', None)
        if isinstance(worker, threading.Thread):
            candidates.append(worker)
    # A candidate may still be opening its first frame after a handoff timeout.
    pending = getattr(getattr(api, "vision", None), "_pending_capture", None)
    if isinstance(pending, threading.Thread) and pending not in candidates:
        candidates.append(pending)
    scan = getattr(api, "_scan_worker", None)
    if isinstance(scan, threading.Thread):
        candidates.append(scan)
    return [t for t in candidates if t is not None and t.is_alive()]


def check_reinit_allowed():
    """检查是否允许重新初始化服务（存在旧任务或旧线程时严禁盲目清空覆盖）"""
    lock = globals().get('chat_job_lock')
    jobs = globals().get('active_chat_jobs')
    if lock and jobs:
        with lock:
            active = [j for j in jobs.values() if not j.is_done()]
            if active:
                raise RuntimeError(f"Cannot re-initialize application: previous chat jobs are still active ({active})")
    active_chat_threads = globals().get('active_chat_threads')
    if active_chat_threads:
        live_chat_threads = [th for th in active_chat_threads if th.is_alive()]
        if live_chat_threads:
            raise RuntimeError(f"Cannot re-initialize application: previous chat worker threads are still alive ({live_chat_threads})")
    active_chat_tasks = globals().get('active_chat_tasks')
    if active_chat_tasks:
        live_tasks = [t for t in active_chat_tasks if not t.done()]
        if live_tasks:
            raise RuntimeError(f"Cannot re-initialize application: previous chat tasks are still running ({live_tasks})")
    live = _live_service_threads(globals().get('pro_api'), globals().get('listener'))
    if live:
        raise RuntimeError(f"Cannot re-initialize application: active workers {[t.name for t in live]}")

    # 检查存活的预热工作线程与延后清理线程
    for th in threading.enumerate():
        if th.is_alive():
            if "kurisu_warmup" in th.name:
                raise RuntimeError(f"Cannot re-initialize application: previous warmup thread is still running ({th.name})")
            if "webserver_deferred_cleanup" in th.name:
                raise RuntimeError(f"Cannot re-initialize application: previous deferred cleanup thread is still running ({th.name})")

    if shutting_down:
        # A failed close can leave resources live even after every worker exited.
        if is_active_controller(controller):
            raise RuntimeError("Close the active controller before starting another service")
        if getattr(getattr(agent, "memory", None), "closed", True) is False:
            raise RuntimeError("Close the previous memory store before starting another service")

    # 全部检查通过后，才安全清理容器状态
    if lock and jobs:
        with lock:
            jobs.clear()
    if active_chat_threads:
        active_chat_threads.clear()
    if active_chat_tasks:
        active_chat_tasks.clear()
    global active_chat_turn_task, active_chat_turn_cancel, active_chat_turn_id
    active_chat_turn_task = None
    active_chat_turn_cancel = None


async def run_chat(message: str, cancelled=None):
    if globals().get('shutting_down', False):
        raise RuntimeError("Server is shutting down: rejecting new chat requests")

    global _chat_job_counter
    lock = globals().get('chat_job_lock')
    jobs_dict = globals().get('active_chat_jobs')
    job = None

    # 1. 完整交互登记 (Item 1: 准备、排队、执行全覆盖；关停后拒绝登记)
    if lock and jobs_dict is not None:
        with lock:
            if globals().get('shutting_down', False):
                raise RuntimeError("Server is shutting down: rejecting new chat requests")
            _chat_job_counter += 1
            job = ChatJob(_chat_job_counter, message, state="preparing")
            jobs_dict[job.job_id] = job

    def _finish_job(final_state: str, error_msg: Optional[str] = None):
        if job and not job.is_done():
            job.mark_done(final_state, error_msg)
            if lock and jobs_dict is not None:
                with lock:
                    jobs_dict.pop(job.job_id, None)

    owns_pause = False
    pause_target = listener
    coordinator = chat_pause_coordinator
    worker_started = False
    loop = asyncio.get_running_loop()

    current_task = None
    try:
        current_task = asyncio.current_task(loop)
    except Exception:
        pass
    if current_task and 'active_chat_tasks' in globals():
        active_chat_tasks.add(current_task)

    global active_chat_turn_task, active_chat_turn_cancel, active_chat_turn_id
    if active_chat_turn_cancel is not None:
        active_chat_turn_cancel.set()
    if active_chat_turn_task is not None and not active_chat_turn_task.done() and active_chat_turn_task is not current_task:
        active_chat_turn_task.cancel()

    # Allocate before any await so a wake during handoff has a real owner ID.
    active_chat_turn_id += 1
    this_turn_id = active_chat_turn_id
    turn_cancel = threading.Event()
    class ChainedCancel:
        def __init__(self, *evs):
            self._evs = [e for e in evs if e is not None]
        def is_set(self):
            return any(e.is_set() for e in self._evs)
        def set(self):
            for e in self._evs:
                e.set()
    active_chat_turn_task = current_task
    active_chat_turn_cancel = turn_cancel
    effective_cancel = ChainedCancel(cancelled, turn_cancel)

    def interrupt_web():
        if pause_target._web_interrupt is not interrupt_web or turn_cancel.is_set():
            return False
        turn_cancel.set()
        coordinator.interrupt_web(pause_target, this_turn_id)
        if not loop.is_closed():
            loop.call_soon_threadsafe(current_task.cancel)
        return True

    web_input = cancelled is None and hasattr(type(pause_target), 'finish_web_farewell')
    if web_input:
        pause_target._web_interrupt = interrupt_web
        web_generation = pause_target._session_generation
        web_voice_turn = pause_target._active_turn_id

    try:
        chat = memory_job(getattr(agent, "memory", None), agent.chat)
        music = getattr(pro_api, 'music', None)
        attempt = getattr(music, 'cancel', None)
        interrupt_music = getattr(music, 'running', False) or getattr(music, 'stop_pending', False)
        async with chat_lock:
            if globals().get('shutting_down', False):
                _finish_job("unsubmitted_cancelled", "Server is shutting down during lock wait")
                raise RuntimeError("Server is shutting down: rejecting new chat requests")

            if interrupt_music:
                # Let music commands validate the request before replacing audio.
                # Only ordinary chat needs to free the channel for speech here.
                from music_commands import parse_music_request
                interrupt_music = parse_music_request(message, include_mentions=True) is None
            if interrupt_music:
                playback = pro_api.playback

                def stop_for_chat():
                    with pending_command(effective_cancel):
                        playback.stop(False, expected_attempt=attempt)

                stop_fut = loop.run_in_executor(None, stop_for_chat)
                try:
                    await asyncio.shield(stop_fut)
                except CommandCancelled:
                    raise asyncio.CancelledError() from None
                except asyncio.CancelledError:
                    turn_cancel.set()
                    try:
                        await stop_fut
                    except Exception:
                        pass
                    raise

            if effective_cancel.is_set():
                raise asyncio.CancelledError()
            owns_pause, need_pause_call = coordinator.prepare_pause(pause_target, this_turn_id)
            if job:
                job.owns_pause = owns_pause
            if need_pause_call:
                pause_fut = loop.run_in_executor(None, coordinator.execute_pause, pause_target)
                try:
                    await asyncio.shield(pause_fut)
                except asyncio.CancelledError:
                    try:
                        await pause_fut
                    except Exception:
                        coordinator.rollback_failed_pause(pause_target, this_turn_id)
                        owns_pause = False
                        if job:
                            job.owns_pause = False
                    raise
                except Exception:
                    coordinator.rollback_failed_pause(pause_target, this_turn_id)
                    owns_pause = False
                    if job:
                        job.owns_pause = False
                    raise

            if globals().get('shutting_down', False):
                if owns_pause:
                    try:
                        coordinator.release(pause_target, this_turn_id, is_shutting_down=True)
                    except Exception:
                        pass
                    owns_pause = False
                _finish_job("unsubmitted_cancelled", "Server is shutting down during preparation")
                raise RuntimeError("Server is shutting down: rejecting new chat requests")

            # 2. 进入排队阶段 (Item 1 & Item 2)
            if job:
                job.state = "queued"

            def _release_pause_safely():
                if owns_pause and pause_target:
                    try:
                        coordinator.release(
                            pause_target,
                            this_turn_id,
                            is_shutting_down=shutting_down or listener is not pause_target,
                        )
                    except Exception as resume_ex:
                        print(f"[WebServer] 恢复收音异常: {resume_ex}")

            music_attempt = None
            turn_status = None

            def _sync_chat_worker():
                nonlocal worker_started, music_attempt, turn_status
                th = threading.current_thread()
                if 'active_chat_threads' in globals():
                    active_chat_threads.add(th)

                # 排队取消检查 (Item 2)
                if (job and job.cancel_requested) or effective_cancel.is_set():
                    if 'active_chat_threads' in globals():
                        active_chat_threads.discard(th)
                    _release_pause_safely()
                    _finish_job("queued_cancelled", "Cancelled while queued in thread pool")
                    return None

                worker_started = True
                if job:
                    job.started = True
                    job.state = "running"

                try:
                    try:
                        reply = chat(message, cancelled=effective_cancel)
                    except TypeError as exc:
                        if "unexpected keyword argument 'cancelled'" not in str(exc):
                            raise
                        reply = chat(message)
                    context = getattr(agent, "_chat_context", None)
                    if getattr(context, "turn_id", None) is not None and hasattr(type(agent), "turn_snapshot"):
                        turn_status = agent.turn_snapshot()
                        if turn_status is None:
                            turn_cancel.set()
                            return None
                    if (web_input and getattr(context, "should_end", False) is True
                            and listener is pause_target and not shutting_down):
                        pause_target.finish_web_farewell(
                            interrupt_web, web_generation, web_voice_turn, effective_cancel)
                    attempt = getattr(context, "music_attempt", None)
                    if reply and isinstance(attempt, str):
                        music_attempt = attempt
                    return reply
                except MemoryCleared:
                    turn_cancel.set()
                    return None
                except Exception as ex:
                    if job:
                        job.error = str(ex)
                    raise
                finally:
                    _release_pause_safely()

                    if 'active_chat_threads' in globals():
                        active_chat_threads.discard(th)

                    final_st = "running_cancelled" if (job and job.cancel_requested) else ("failed" if (job and job.error) else "completed")
                    _finish_job(final_st, getattr(job, 'error', None))

            # 提交到线程池 (Item 2: 提交失败分支)
            try:
                executor_fut = loop.run_in_executor(None, _sync_chat_worker)
            except Exception as submit_ex:
                _release_pause_safely()
                _finish_job("unsubmitted_failed", f"Failed to submit to executor: {submit_ex}")
                raise

        try:
            response_text = await executor_fut
            if effective_cancel.is_set():
                raise asyncio.CancelledError()
            if turn_status is not None:
                return dict(reply=response_text, music_attempt=music_attempt, **turn_status)
            return {
                "reply": response_text,
                "music_attempt": music_attempt,
                "model_error": getattr(agent, 'last_model_error', None),
                "translation_error": getattr(agent, 'last_translation_error', None),
                "tts_error": getattr(agent, 'last_tts_error', None),
                # Music commands need no TTS. Never attach the preceding
                # conversation's synthesis/translation timings to this turn.
                "timings": dict(getattr(agent, 'last_turn_timings', {})),
            }
        except asyncio.CancelledError:
            turn_cancel.set()
            if job:
                job.cancel_requested = True
                if not worker_started:
                    job.state = "queued_cancelled"
                else:
                    job.state = "running_cancelled"
            raise

    except (asyncio.CancelledError, Exception) as outer_ex:
        # 如果在 worker 启动前发生取消或异常，清理未执行的 job 与收音状态
        # 因为准备工作已被 shield 并等待完成，进入此处时底层 pause/playback 确已真正结束
        if job and not worker_started and not job.is_done():
            cancel_st = "queued_cancelled" if job.state == "queued_cancelled" else "unsubmitted_cancelled"
            _finish_job(cancel_st if isinstance(outer_ex, asyncio.CancelledError) else "failed", str(outer_ex))
            if owns_pause and pause_target:
                try:
                    coordinator.release(
                        pause_target,
                        this_turn_id,
                        is_shutting_down=shutting_down or listener is not pause_target,
                    )
                except Exception:
                    pass
        raise
    finally:
        if active_chat_turn_task is current_task:
            active_chat_turn_task = active_chat_turn_cancel = None
        if web_input and pause_target._web_interrupt is interrupt_web:
            pause_target._web_interrupt = None
        if current_task and 'active_chat_tasks' in globals():
            active_chat_tasks.discard(current_task)


async def device_call(function, *args):
    ok = await asyncio.get_running_loop().run_in_executor(None, function, *args)
    if not ok:
        raise ConnectionError("板端未确认操作，请检查 Wi-Fi 连接后重试")
    return ok


async def handle_chat(request: web.Request):
    """处理用户文字/语音对话输入"""
    if globals().get('shutting_down', False):
        return web.json_response({"error": "Server is shutting down"}, status=503)
    try:
        data = await request.json()
        message = data.get("message", "").strip()
        if not message:
            return web.json_response({"error": "Empty message"}, status=400)

        print(f"[Web 手机端输入]: {message}")

        # 异步线程池调用红莉栖思考与硬件执行，避免阻塞网络轮询
        # A replaced turn must finish its HTTP exchange. Closing a pooled
        # connection without a response can replay the POST on a new socket.
        turn = asyncio.create_task(run_chat(message))
        try:
            result = await asyncio.shield(turn)
        except asyncio.CancelledError:
            if not turn.cancelled() or shutting_down:
                turn.cancel()
                raise
            return web.json_response(
                {"error": "本轮对话已被新输入打断", "cancelled": True}, status=409)
        reply = result["reply"]

        print(f"[红莉栖回复]: {reply}")

        # 广播给其他协同客户端
        await broadcast_ws({
            "type": "chat_reply",
            "user": message,
            "text": reply,
            "music_attempt": result.get("music_attempt"),
        })

        return web.json_response(result)

    except Exception as e:
        print(f"[Chat 异常]: {e}")
        return web.json_response({"error": str(e)}, status=500)

async def handle_mode(request: web.Request):
    """设置光场 25 种原生模式编号"""
    try:
        data = await request.json()
        if not isinstance(data, dict) or "mode" not in data:
            raise ValueError("Mode is required")
        mode_num = data["mode"]
        loop = asyncio.get_running_loop()
        await device_call(controller.set_mode, mode_num)
        await broadcast_ws({"type": "mode_changed", "mode": mode_num})
        return web.json_response({"status": "ok", "mode": mode_num})
    except ArcadeSelectionChanged:
        return web.json_response({"error": "stale_arcade", "message": "对局已切换，本次启动已取消。"}, status=409)
    except (ValueError, TypeError) as e:
        return web.json_response({"error": str(e)}, status=400)
    except ConnectionError as e:
        return web.json_response({"error": str(e)}, status=503)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_volume(request: web.Request):
    """调节音量 (0~100)"""
    try:
        data = await request.json()
        vol = data.get("volume", 70)
        loop = asyncio.get_running_loop()
        if not 0 <= vol <= 100:
            raise ValueError('Volume must be between 0 and 100')
        if voice:
            voice.set_volume(vol)
        await device_call(controller.set_volume, vol)
        await broadcast_ws({"type": "status", "volume": vol})
        return web.json_response({"status": "ok", "volume": vol})
    except (ValueError, TypeError) as e:
        return web.json_response({"error": str(e)}, status=400)
    except ConnectionError as e:
        return web.json_response({"error": str(e)}, status=503)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_cmd(request: web.Request):
    """通用指令控制 (沙漏倒计时、亮度等)"""
    try:
        data = await request.json()
        cmd = data.get("cmd")
        loop = asyncio.get_running_loop()

        if cmd == "countdown":
            sec = data.get("seconds", 10)
            await device_call(controller.countdown, sec)
            await broadcast_ws({"type": "countdown_started", "seconds": sec})
        elif cmd == "stop_countdown":
            await device_call(controller.stop_countdown)
            await broadcast_ws({"type": "countdown_stopped"})
        elif cmd in ("bright","brightness"):
            val = data.get("val", 20)
            await device_call(controller.set_brightness, val)
        else:
            await device_call(controller.send_json, data)

        return web.json_response({"status": "ok"})
    except (ValueError, TypeError) as e:
        return web.json_response({"error": str(e)}, status=400)
    except ConnectionError as e:
        return web.json_response({"error": str(e)}, status=503)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_game(request: web.Request):
    """Deprecated endpoint: compatibility only, formal ArcadeManager authority."""
    try:
        data=await request.json()
        if not isinstance(data,dict):raise ValueError('Expected JSON object')
        gid={'mario':1,'snake':33,'tetris':41}.get(data.get('game'))
        if gid is None:raise ValueError('Unknown game')
        action=data.get('action','rot' if gid==41 else 'pulse');key=data.get('key');down=data.get('down',True)
        if type(down) is not bool:raise ValueError('Invalid key state')
        if gid==33 and action=='pulse':
            dx,dy=data.get('dx',0),data.get('dy',0)
            if type(dx) is not int or type(dy) is not int:raise ValueError('Invalid direction')
            key={(-1,0):'left',(1,0):'right',(0,-1):'up',(0,1):'down'}.get((dx,dy))
            if not key:raise ValueError('Invalid direction')
        elif gid==41 and action in ('left','right','rot','drop'):
            key={'left':'left','right':'right','rot':'up','drop':'b'}[action];action='pulse'
        from arcade_runner import get_arcade_session
        arcade=get_arcade_session(controller,broadcast_ws)
        if hasattr(controller,'_arbiter'):controller._arbiter.claim_user()
        result=await asyncio.to_thread(arcade.legacy_control,gid,action,key,down)
        return web.json_response(result,status=200 if result.get('status')=='ok' else 409)
    except (ValueError,TypeError) as e:
        return web.json_response({'status':'error','error':str(e)},status=400)

async def handle_mario_frame(request: web.Request):
    """Old URL reads the same formal card; cannot start a second renderer."""
    return await handle_arcade_frame(request)

async def handle_arcade(request: web.Request):
    """统一街机卡带系统 API 接口 (硬件优先，ESP32 唯一权威来源)"""
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return web.json_response({"status":"error","error":"invalid_json_object"}, status=400)
        action = data.get("action", "")
        force_sim = data.get("simulated", False)
        if type(force_sim) is not bool:
            return web.json_response({"status":"error","error":"invalid_simulation_flag"}, status=400)
        from arcade_runner import get_arcade_session
        arcade = get_arcade_session(controller, broadcast_ws)
        # Old clients omit the binding. The web UI supplies it for every
        # control on a selected game, including releases and heartbeats.
        if (data.get("service_id", arcade.service_id) != arcade.service_id
                or ("expected_game" in data and not isinstance(data["expected_game"], dict))):
            return web.json_response({"status": "error", "error": "stale_arcade"}, status=409)

        async def dispatch(operation, *args, **kwargs):
            result = await asyncio.to_thread(
                arcade.web_control, data.get("expected_game"), operation, *args, **kwargs
            )
            if result.get("error") in ("stale_arcade", "simulation_not_selected"):
                raise web.HTTPConflict(text=json.dumps(result), content_type="application/json")
            return result

        if action == "select":
            raw_gid = data.get("game_id", 1)
            try:
                if type(raw_gid) is not int:
                    raise ValueError("game_id must be an integer")
                gid = raw_gid
            except (ValueError, TypeError):
                return web.json_response({"status": "error", "error": "invalid_game_id", "message": "游戏ID格式错误"}, status=400)
            res = await dispatch(arcade.select_game, gid, force_simulation=force_sim)
            if res.get("status") != "ok":
                status_code = 400 if res.get("error") == "invalid_game_id" else 503
                return web.json_response(res, status=status_code)
            return web.json_response(res)

        elif action == "start":
            res = await dispatch(arcade.start, force_simulation=force_sim)
            return web.json_response(res)
        elif action == "pause":
            return web.json_response(await dispatch(arcade.pause))
        elif action == "resume":
            return web.json_response(await dispatch(arcade.resume))
        elif action == "reset":
            return web.json_response(await dispatch(arcade.reset))
        elif action == "stop" or action == "exit":
            return web.json_response(await dispatch(arcade.stop))
        elif action == "key":
            k = data.get("key", "")
            down = data.get("down", True)
            if not isinstance(k,str) or type(down) is not bool:
                return web.json_response({"status":"error","error":"invalid_key"},status=400)
            return web.json_response(await dispatch(arcade.key,k,down))
        elif action == "config":
            if "difficulty" in data and data["difficulty"] is None:
                return web.json_response({"status":"error","error":"invalid_arcade_config"},status=400)
            return web.json_response(await dispatch(arcade.configure,data.get("sound_enabled"),data.get("sound_volume"),data.get("difficulty")))
        elif action == "players":
            return web.json_response(await dispatch(arcade.players, data.get("count")))
        elif action == "input":
            return web.json_response(await dispatch(arcade.input_state,data.get("down"),data.get("pressed")))
        elif action == "heartbeat":
            return web.json_response(await dispatch(arcade.heartbeat))
        elif action == "status":
            return web.json_response(await asyncio.to_thread(arcade.read_status))
        else:
            return web.json_response({"status": "error", "error": "unknown_action"}, status=400)
    except web.HTTPException:
        raise
    except (ValueError, TypeError) as e:
        return web.json_response({"status":"error", "error":str(e)}, status=400)
    except Exception as e:
        return web.json_response({"status": "error", "error": str(e)}, status=500)

async def handle_arcade_frame(request: web.Request):
    """获取街机卡带实时帧与 HUD 状态"""
    from arcade_runner import get_arcade_session
    arcade = get_arcade_session(controller, broadcast_ws)
    frame_info = await asyncio.to_thread(arcade.get_frame)
    return web.json_response(frame_info)

async def handle_retry_warmup(request: web.Request):
    """手动触发模型预热重试（用于重试耗尽后用户恢复 Ollama 后的重新连接）"""
    if globals().get('shutting_down', False):
        return web.json_response({"error": "Server is shutting down"}, status=503)
    app = request.app
    if app.get("simulate"):
        return web.json_response({"status": "skipped", "message": "模拟模式无需预热模型"})
    existing_task = app.get('warmup_task')
    startup = getattr(listener, '_startup_thread', None)
    if (existing_task and not existing_task.done()) or (startup and startup.is_alive()):
        return web.json_response({"status": "busy", "message": "Warmup is already in progress"}, status=409)

    app['warmup_task'] = asyncio.create_task(background_model_warmup(app, max_retries=3, initial_backoff=0.5))
    return web.json_response({"status": "ok", "message": "Model warmup retry initiated"})

async def handle_status(request: web.Request):
    """获取系统整体拓扑状态与全时 WiFi / 硬件双通道信息 (含各子系统独立健康度)"""
    listener_healthy = bool(listener and listener.is_healthy()) if listener else False
    listener_threads = listener.get_thread_status() if listener else {"process": False, "worker": False, "watchdog": False}

    # ASR 独立状态
    if listener:
        if getattr(listener, '_heal_circuit_broken', False):
            asr_status = "error"
        elif getattr(listener, 'whisper_model', None) is not None:
            asr_status = "ready"
        else:
            asr_status = "disabled"
    else:
        asr_status = "disabled"

    # KWS 唤醒词独立状态
    kws_status = "ready" if (listener and getattr(listener, 'wake_detector', None) is not None) else "disabled"

    # TTS 语音合成独立状态
    tts_error = getattr(agent, 'last_tts_error', None) or (getattr(voice, 'last_tts_error', None) if voice is not None else None)
    if voice is not None:
        if (
            voice.__class__.__name__ == 'SilentVoice'
            or getattr(voice, 'is_silent', False)
            or not hasattr(voice, 'synthesize_speech_bundle')
            or (hasattr(voice, 'tts') and getattr(voice, 'tts', None) is None)
        ):
            tts_status = "silent_fallback"
        elif tts_error:
            tts_status = "error"
        else:
            tts_status = "ready"
    else:
        tts_status = "disabled"

    arcade = request.app.get("cleanup_state", {}).get("arcade")
    service_id = getattr(arcade, "service_id", None)
    if controller.port=='SIMULATION':
        sim_healthy = bool(listener and (listener.check_healthy() if hasattr(listener, 'check_healthy') else True))
        return web.json_response(dict(status='online',simulated=True,arcade_service=service_id,host_ip=request.app.get("bind_host", "127.0.0.1"),
             port='SIMULATION',is_connected=True,audio_usb_connected=False,wake_detector_ready=False,wake_available=False,
             listener_listening=bool(listener and getattr(listener, 'is_listening', False) and sim_healthy),
             listener_paused=bool(listener and getattr(listener, 'is_paused', False)),
             listener_stop_pending=bool(listener and getattr(listener, 'stop_pending', False)),
             listener_threads_alive=bool(listener and getattr(listener, 'is_listening', False)),
             listener_healthy=sim_healthy,
             listener_threads=listener.get_threads_status() if listener and hasattr(listener, 'get_threads_status') else {'process': False, 'worker': False, 'watchdog': False},
             model_status=getattr(agent, 'model_status', 'ready'),
             model_ready=bool(getattr(agent, 'model_ready', True)),
             model_recovery_guidance=getattr(agent, 'model_recovery_guidance', None),
             asr_status=asr_status,
             kws_status=kws_status,
             tts_status=tts_status,
             wifi={'wifi_online':False,'simulated':True,'last_command':controller.status()},
             model_error=agent.last_model_error,translation_error=agent.last_translation_error,tts_error=tts_error))
    from wifi_gateway import get_wifi_gateway
    gw = get_wifi_gateway()
    probe=await asyncio.to_thread(gw.request,'{"cmd":"status"}')
    wifi_info = gw.get_status()
    if probe.get("status") == "ok":
        wifi_info = dict(wifi_info)
        wifi_info["last_command"] = dict(probe)
        if "mode" in probe:
            wifi_info["last_mode"] = probe["mode"]
    local_ip = get_local_ip(wifi_info.get("board_sta_ip"))
    startup_state = request.app.get('voice_startup_state', 'disabled')
    wake = getattr(listener, "wake_available", None)
    if startup_state == 'waiting_wake' and not (listener and listener.is_listening and listener_healthy):
        startup_state = 'error'

    return web.json_response({
        "status": "online",
        "simulated": False,
        "arcade_service": service_id,
        "host_ip": local_ip,
        "lan_url": f"http://{local_ip}:{WEB_PORT}",
        "port": controller.port,
        "is_connected": probe.get('status')=='ok' or (probe.get('error') in ('telemetry_busy', 'ack_timeout') and wifi_info['wifi_online']),
        "control_probe": probe.get('error') or probe.get('status'),
        "audio_usb_connected": controller.is_connected,
        "board_audio_recent": bool(listener and listener.has_board_audio and time.time() - listener._last_board_frame_time < 3),
        "model_error": agent.last_model_error,
        "model_status": getattr(agent, 'model_status', 'uninitialized'),
        "model_ready": bool(getattr(agent, 'model_ready', False)),
        "model_recovery_guidance": getattr(agent, 'model_recovery_guidance', None),
        "translation_error": agent.last_translation_error,
        "tts_error": tts_error,
        "asr_status": asr_status,
        "asr_backend": getattr(listener, 'asr_backend', None),
        "vad_mode": getattr(listener, 'vad_mode', None),
        "wake_reply_ready": isinstance(getattr(listener, 'wake_reply_pcm', None), bytes) and bool(listener.wake_reply_pcm),
        "wake_reply_error": getattr(listener, 'last_wake_error', None),
        "wake_japanese_errors": getattr(voice, 'wake_reply_errors', {}),
        "wake_words": ['助手', '红莉栖', '牧濑红莉栖', '克里斯', '克里斯蒂娜'],
        "kws_status": kws_status,
        "tts_status": tts_status,
        "listener_listening": bool(listener and listener.is_listening and listener_healthy),
        "listener_healthy": listener_healthy,
        "listener_start_error": getattr(listener, 'last_start_error', None) if listener else None,
        "voice_startup_state": startup_state,
        "listener_threads": listener_threads,
        "listener_threads_alive": bool(listener and listener.has_live_threads()),
        "listener_paused": bool(listener and listener.is_paused),
        "wake_interrupt_enabled": bool(listener and getattr(listener, 'duplex', False)),
        "turn_cancelled": bool(listener and getattr(listener, 'turn_cancelled', None)
                               and listener.turn_cancelled.is_set()),
        "listener_stop_pending": bool(listener and getattr(listener, 'stop_pending', False)),
        "wifi": wifi_info,
        "volume": wifi_info.get('last_command', {}).get('volume', 70),
        "last_audio_error": getattr(controller, 'last_audio_error', None),
        "audio_stream_stats": getattr(getattr(controller, '_network_audio', None), 'last_stream_stats', {}),
        "ready_sound_status": getattr(controller, 'ready_sound_status', 'not_attempted'),
        "ready_sound_error": getattr(controller, 'ready_sound_error', None),
        "pcm_connected": bool(getattr(controller, 'audio_connected', False)),
        "pcm_error": getattr(getattr(controller, '_network_audio', None), 'last_error', None),
        "capture_error": getattr(listener, 'last_capture_error', None),
        "pcm_recoveries": getattr(listener, 'pcm_recoveries', 0),
        "wake_detector_ready": bool(listener and listener.wake_detector and listener_healthy),
        "wake_available": bool(wake and wake()),
        "wake_attempts": getattr(listener, 'wake_attempts', 0),
        "last_wake_probe": getattr(listener, 'last_wake_probe', None),
        "world_line": "1.048596%"
    })

# ==========================================
# WebSocket 实时全双工长连接
# ==========================================
async def handle_ws(request: web.Request):
    if len(active_websockets) >= 32:
        return web.json_response({"error":"websocket_capacity"}, status=503)
    ws = web.WebSocketResponse(max_msg_size=64*1024)
    await ws.prepare(request)
    active_websockets.add(ws)
    from mcp_server import McpSession
    mcp=McpSession(pro_api.mcp_definitions,pro_api.mcp_execute)
    print(f"[WebSocket] 手机客户端已接入: {request.remote}")

    # 发送初次上线欢迎状态
    await ws.send_str(json.dumps({
        "type": "welcome",
        "host_ip": HOST_IP,
        "volume": voice.volume
    }, ensure_ascii=False))

    try:
        async for msg in ws:
            if not request.app['access_policy'].allow_rate(request.remote or 'unknown'):
                await ws.close(code=1008,message=b'Rate limit exceeded')
                break
            if msg.type == web.WSMsgType.TEXT:
                try:
                    payload = json.loads(msg.data)
                    action = payload.get("action")
                    if action == "ping":
                        await ws.send_str(json.dumps({"type": "pong"}))
                    elif payload.get('type')=='mcp':
                        policy = request.app.get('access_policy')
                        if policy is not None and not policy.has_admin_auth(request):
                            await ws.send_json({
                                "jsonrpc": "2.0",
                                "id": payload.get("id"),
                                "error": {"code": -32001, "message": "pairing_required"},
                            })
                            continue
                        dispatch = memory_job(getattr(agent, "memory", None), mcp.dispatch)
                        response = await asyncio.to_thread(dispatch, payload)
                        if response:await ws.send_json(response)
                except Exception:
                    pass
            elif msg.type == web.WSMsgType.ERROR:
                print(f"[WebSocket 错误]: {ws.exception()}")
    finally:
        active_websockets.discard(ws)
        print(f"[WebSocket] 客户端已断开: {request.remote}")

    return ws

# ==========================================
# 静态首页入口
# ==========================================
async def handle_index(request: web.Request):
    index_path = os.path.join(STATIC_DIR, "index.html")
    response = web.FileResponse(index_path)
    return response

async def handle_apk_download(request: web.Request):
    candidates = [
        os.environ.get("KURISU_APK_PATH"),
        os.path.join(STATIC_DIR, "Kurisu_Amadeus.apk"),
        os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "android-app", "Kurisu_Amadeus_Pro.apk")),
    ]
    apk_path = next((p for p in candidates if p and os.path.isfile(p)), None)
    if not apk_path:
        return web.json_response({"status": "error", "error": "apk_not_found"}, status=404)
    return web.FileResponse(
        apk_path,
        headers={
            "Content-Type": "application/vnd.android.package-archive",
            "Content-Disposition": 'attachment; filename="Kurisu_Amadeus_Pro.apk"',
        },
    )

async def handle_health(request: web.Request):
    """PC 端服务健康探测接口，供 APK 与客户端探活"""
    return web.json_response({
        "status": "ok",
        "service": "KurisuPro",
        "version": "2.2.2"
    })

async def handle_ceremony(request: web.Request):
    """手动触发上电自检与配对握手正向反馈仪式"""
    loop = asyncio.get_running_loop()
    async with chat_lock:
        owns_pause = listener is not None and not listener.is_paused
        if owns_pause:
            await loop.run_in_executor(None, listener.pause)
        try:
            ok = await device_call(controller.run_boot_ceremony, False)
        finally:
            if owns_pause:
                await loop.run_in_executor(None, listener.resume)
    if not ok:
        return web.json_response({'status': 'error', 'error': 'ready_sound_not_confirmed'}, status=503)
    await broadcast_ws({"type": "ceremony_started"})
    return web.json_response({"status": "ok", "message": "Boot ceremony triggered"})

# ==========================================
# 全自动麦克风免触语音拾音交互链路
# ==========================================
def on_voice_detected(speech_text: str, turn_id: Optional[int] = None):
    """当麦克风检测到用户说话时的回调"""
    global server_loop, listener
    active_listener = globals().get('listener', None)
    if globals().get('shutting_down', False):
        print("[WebServer] 关停中，丢弃新的免触语音输入。")
        if active_listener and hasattr(active_listener, 'finish_turn'):
            active_listener.finish_turn(turn_id=turn_id, text=speech_text)
        return
    if not speech_text or not speech_text.strip():
        if active_listener and hasattr(active_listener, 'finish_turn'):
            active_listener.finish_turn(turn_id=turn_id, text=speech_text)
        return
    if turn_id is None and active_listener is not None:
        turn_id = getattr(active_listener, '_active_turn_id', 0)
    print(f"\n[免触麦克风输入]: {speech_text} (turn={turn_id})")

    cancel_event = getattr(active_listener, 'turn_cancelled', None) if active_listener else None
    if cancel_event is None:
        cancel_event = threading.Event()

    loop = globals().get('server_loop', None)
    if loop is None or loop.is_closed():
        print("[WebServer] 事件循环不可用或已关闭，同步清理 listener 轮次状态。")
        if active_listener and hasattr(active_listener, 'finish_turn'):
            active_listener.finish_turn(turn_id=turn_id, text=speech_text)
        return

    try:
        proc = globals().get('process_voice_interaction')
        try:
            coro = proc(speech_text, turn_id=turn_id, cancel_event=cancel_event)
        except TypeError:
            coro = proc(speech_text)

        future = asyncio.run_coroutine_threadsafe(coro, loop)
        if active_listener is None:
            # 测试桩或无独立监听器线程环境：同步等待协程处理完毕
            future.result(timeout=10.0)
        else:
            # 生产环境：ASR 工作线程保持即时响应，非阻塞等待执行完成回调
            def _on_voice_done(fut):
                try:
                    exc = fut.exception()
                    if exc:
                        print(f"[免触语音交互异常]: {exc}")
                        if active_listener and hasattr(active_listener, 'finish_turn'):
                            active_listener.finish_turn(turn_id=turn_id, text=speech_text)
                except Exception:
                    pass
            future.add_done_callback(_on_voice_done)
    except Exception as e:
        print(f"[WebServer] 提交语音任务失败: {e}，同步清理 listener 轮次状态。")
        if active_listener and hasattr(active_listener, 'finish_turn'):
            active_listener.finish_turn(turn_id=turn_id, text=speech_text)

on_voice_detected.is_async_turn = True

async def process_voice_interaction(speech_text: str, turn_id: Optional[int] = None, cancel_event: Optional[threading.Event] = None):
    """异步执行大模型思考并向全端广播"""
    global listener, agent
    if globals().get('shutting_down', False):
        if listener and hasattr(listener, 'finish_turn'):
            listener.finish_turn(turn_id=turn_id, text=speech_text)
        return

    # Check for stale or cancelled turn BEFORE run_chat
    if listener:
        active_id = getattr(listener, '_active_turn_id', turn_id)
        if turn_id is not None and active_id is not None and turn_id != active_id:
            print(f"[语音状态] turn {turn_id} 已过期 (当前 active={active_id})，在 run_chat 前拦截并丢弃。")
            if hasattr(listener, 'finish_turn'):
                listener.finish_turn(turn_id=turn_id, text=speech_text)
            return
    if cancel_event is not None and cancel_event.is_set():
        print(f"[语音状态] turn {turn_id} 专属取消事件已触发，在 run_chat 前拦截并丢弃。")
        if listener and hasattr(listener, 'finish_turn'):
            listener.finish_turn(turn_id=turn_id, text=speech_text)
        return
    if listener and getattr(listener, 'turn_cancelled', None) and listener.turn_cancelled.is_set():
        print(f"[语音状态] listener 轮次已取消，在 run_chat 前拦截并丢弃。")
        if hasattr(listener, 'finish_turn'):
            listener.finish_turn(turn_id=turn_id, text=speech_text)
        return

    # Hold the original pre-pause through voice cleanup. The worker and any
    # replacement Web turns take separate claims, even if cancellation arrives
    # before an executor worker has completed.
    global active_chat_turn_id
    target = listener
    coordinator = chat_pause_coordinator
    active_chat_turn_id += 1
    voice_owner = active_chat_turn_id
    adopted = coordinator.adopt_voice_pause(target, turn_id, voice_owner)
    preempted = False
    try:
        cancel = cancel_event or (getattr(target, 'turn_cancelled', None) if target else None)
        result = await run_chat(speech_text, cancelled=cancel)
        if cancel is not None and cancel.is_set():
            print('[语音状态] cancelled: 不广播已取消的旧回复')
            return
        if listener:
            active_id = getattr(listener, '_active_turn_id', turn_id)
            if turn_id is not None and active_id is not None and turn_id != active_id:
                print(f'[语音状态] turn {turn_id} 在执行后发现已被新轮次 {active_id} 抢占，不广播旧回复')
                return
        reply = result["reply"]
        print(f"[免触语音回复]: {reply}")
        print(f"[语音分段耗时]: {json.dumps(result.get('timings', {}), ensure_ascii=False)}")

        await broadcast_ws({
            "type": "chat_reply",
            "user": speech_text,
            "text": reply,
            "music_attempt": result.get("music_attempt"),
        })
    except asyncio.CancelledError:
        preempted = True
        raise
    except Exception as e:
        print(f"[免触语音交互异常]: {e}")
    finally:
        if adopted:
            def finish_voice():
                try:
                    target.finish_turn(turn_id=turn_id, text=speech_text, resume_capture=False,
                                       preempted=preempted)
                finally:
                    interrupted = turn_id != target._active_turn_id or not target.is_paused
                    coordinator.release(target, voice_owner,
                                        shutting_down or interrupted or target is not listener)
            finishing = asyncio.create_task(asyncio.to_thread(finish_voice))
            try:
                await asyncio.shield(finishing)
            except asyncio.CancelledError:
                await finishing
                raise
        elif target and hasattr(target, 'finish_turn'):
            target.finish_turn(turn_id=turn_id, text=speech_text)

# ==========================================
# 主启动器
# ==========================================
async def on_startup(app: web.Application):
    # 先做完整检查；若被拒绝，严禁修改当前 shutting_down 状态
    check_reinit_allowed()
    global server_loop, agent, controller, pro_api, shutting_down
    controller = get_light_controller(simulate=app['simulate'])
    shutting_down = False
    server_loop = asyncio.get_running_loop()
    agent = pro_api = None
    try:
        from arcade_runner import bind_web_arcade
        app["cleanup_state"]["arcade"] = bind_web_arcade(controller, broadcast_ws)
        await _start_services(app)
    except BaseException:
        # aiohttp may skip cleanup handlers when startup fails.
        await on_cleanup(app)
        raise


async def _start_services(app: web.Application):
    global listener, HOST_IP, agent, voice, pro_api
    if app['simulate']:
        from simulator import SilentVoice
        from semantic_control import exact_plan

        class OfflinePlanner:
            def plan(self, text, history=()):
                return exact_plan(text) or {"kind": "clarify", "actions": []}

        voice = SilentVoice()
        agent = KurisuAgent(controller=controller, voice=voice)
        agent.offline_preview = True
        agent.semantic = OfflinePlanner()
        agent.model_status="ready"
        agent.model_ready=True
    else:
        if not app.get('no_audio', False):
            try:
                import torch
                from voice_engine import get_voice_engine
                voice = get_voice_engine()
            except Exception as audio_err:
                print(f"[WebServer] 语音依赖或硬件缺失，降级至无语音控制模式 (SilentVoice): {audio_err}")
                app['no_audio'] = True
                from simulator import SilentVoice
                voice = SilentVoice(enable_translation=True)
        else:
            from simulator import SilentVoice
            voice = SilentVoice(enable_translation=True)
        agent = KurisuAgent(controller=controller, voice=voice)
    from advanced_api import ProApi
    pro_api=ProApi(controller,agent,voice)
    pro_api.start()
    if app['simulate']:return

    # Network availability is not voice readiness. Mid announces success after
    # activation, not before loading the recognizer/model and capture pipeline.
    app['voice_startup_state'] = 'connecting'
    t_phase0 = time.perf_counter()
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, controller.wait_for_control, 8.0):
        await loop.run_in_executor(None, controller.set_board_led, 'connected')
        print('[语音状态] initializing: Wi-Fi控制回执已确认，准备语音；暂不播放就绪提示音')
    else:
        print("[WebServer] 尚未收到板端 Wi-Fi 回执，未宣告配对成功。")
    t_handshake = (time.perf_counter() - t_phase0) * 1000.0
    print(f"[WebServer 启动耗时] 阶段1 板端连接/握手: {t_handshake:.1f}ms")

    from wifi_gateway import get_wifi_gateway
    HOST_IP = get_local_ip(get_wifi_gateway().board_sta_ip)
    from service_discovery import ServiceAdvertisement
    pairing_required = not app['access_policy'].trust_private
    app['discovery']=ServiceAdvertisement(pairing_required=pairing_required)
    await asyncio.to_thread(app['discovery'].start,HOST_IP,WEB_PORT)
    print(f"[WebServer] 手机控制地址：http://{HOST_IP}:{WEB_PORT} (pairing_required={pairing_required})")

    if not (app.get('no_audio') or app.get('xiaozhi_bridge')):
        app['voice_startup_state'] = 'preparing_voice'
        await loop.run_in_executor(None, controller.set_board_led, 'initializing')
        try:
            t_synth0 = time.perf_counter()
            if hasattr(voice, 'warmup'):
                if not await loop.run_in_executor(None, voice.warmup):
                    raise RuntimeError('角色语音真实预热失败')
            t_synth = (time.perf_counter() - t_synth0) * 1000.0
            print(f"[WebServer 启动耗时] 阶段2 角色语音预热: {t_synth:.1f}ms")
            if hasattr(voice, 'prepare_control_replies'):
                count = await loop.run_in_executor(None, voice.prepare_control_replies)
                print(f'[WebServer] 常用控制语音缓存已准备: {count} 段（未播放或执行硬件操作）')
        except Exception as synth_err:
            print(f"[WebServer] 角色语音预热异常: {synth_err}")

        # 2. 初始化全自动麦克风免触拾音监听
        try:
            t_listen0 = time.perf_counter()
            from voice_listener import get_voice_listener
            listener = get_voice_listener(on_voice_detected)
            if hasattr(voice, 'prepare_wake_reply'):
                try:
                    listener.wake_reply_pcm = await loop.run_in_executor(None, voice.prepare_wake_reply)
                    if hasattr(voice, 'prepare_wake_replies'):
                        listener.wake_reply_pcms = await loop.run_in_executor(None, voice.prepare_wake_replies)
                except Exception as exc:
                    listener.last_wake_error = f'唤醒短应答准备失败: {exc}'
                    print(f'[WebServer] {listener.last_wake_error}')
            t_listen = (time.perf_counter() - t_listen0) * 1000.0
            print(f"[WebServer 启动耗时] 阶段3 语音监听器初始化: {t_listen:.1f}ms")
        except Exception as listen_err:
            print(f"[WebServer] 语音监听器初始化失败 (保持降级运行，网页直接控制可用): {listen_err}")
            listener = None

    app['voice_startup_state'] = 'disabled' if app.get('no_audio') or app.get('xiaozhi_bridge') else 'warming_model'

    # 3. 异步解耦后台模型预热与自动恢复任务，解耦 Web 主服务启动 (仅在非模拟模式下启动)
    if not app.get('simulate'):
        app['warmup_task'] = asyncio.create_task(background_model_warmup(app))
        print("[WebServer] 后台模型预热任务已创建，Web 路由已就绪（降级运行模式就绪）。")

async def _start_voice_capture(target, ready_callback, abort_event, timeout=30.0):
    """Keep slow capture setup off the event loop and visible to cleanup."""
    cancelled = threading.Event()
    result = []

    def stopping():
        return cancelled.is_set() or (abort_event and abort_event.is_set()) or shutting_down

    def start():
        if stopping():
            return
        try:
            if target.is_listening and not target.is_healthy():
                if not target.stop(2.0) or stopping():
                    return
            ok = target.start(ready_callback=ready_callback)
            if stopping():
                if ok:
                    target.stop(2.0)
                return
            result.append(ok and getattr(target, 'is_healthy', lambda: True)())
        except Exception as exc:
            target.last_start_error = str(exc)
            print(f'[WebServer] 语音启动失败: {exc}')

    previous = getattr(target, '_startup_thread', None)
    if previous and previous.is_alive():
        return False
    thread = threading.Thread(target=start, daemon=True, name='kurisu_voice_startup')
    target._startup_thread = thread
    thread.start()
    deadline = time.monotonic() + timeout
    try:
        while thread.is_alive():
            if stopping() or time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.02)
        return bool(result and result[0] and not stopping())
    finally:
        if thread.is_alive():
            cancelled.set()
            cancel = getattr(target, 'cancel_start', None)
            if cancel:
                cancel()


async def background_model_warmup(app: web.Application, max_retries: int = 5, initial_backoff: float = 1.0):
    """后台解耦预热语义模型，并在失败时受控重试；成功后自动使能语音监听"""
    global listener, agent, controller
    if app.get("simulate") or not agent or not getattr(agent, 'semantic', None):
        return

    agent.model_status = "warming_up"
    agent.model_ready = False
    backoff = initial_backoff
    warmup_state = app.get('warmup_state')
    abort_event = warmup_state['abort_event'] if warmup_state else app.get('warmup_abort_event')

    for attempt in range(1, max_retries + 1):
        if abort_event and abort_event.is_set():
            agent.model_status = "cancelled"
            break
        if globals().get('shutting_down', False):
            agent.model_status = "cancelled"
            break

        try:
            print(f"[WebServer] 正在后台预热本地语义模型 (尝试 {attempt}/{max_retries})...")
            t_warm0 = time.perf_counter()

            warmup_done = threading.Event()
            warmup_exc = []

            def _run_warmup():
                try:
                    agent.semantic.warmup(timeout=90.0, abort_event=abort_event)
                except Exception as ex:
                    warmup_exc.append(ex)
                finally:
                    warmup_done.set()

            warmup_th = threading.Thread(target=_run_warmup, daemon=True, name=f"kurisu_warmup_attempt_{attempt}")
            if warmup_state:
                warmup_state['thread'] = warmup_th
            warmup_th.start()

            # 异步非阻塞等待底层工作线程执行完成或取消
            while not warmup_done.is_set():
                await asyncio.sleep(0.02)

            if warmup_exc:
                raise warmup_exc[0]

            t_warm = (time.perf_counter() - t_warm0) * 1000.0
            print(f"[WebServer 启动耗时] 阶段4 本地语义模型预热成功: {t_warm:.1f}ms")
            agent.model_status = "ready"
            agent.model_ready = True
            agent.last_model_error = None
            agent.model_recovery_guidance = None

            if listener:
                if getattr(listener, 'is_paused', False):
                    print("[WebServer] 模型已就绪，但语音监听处于暂停状态，保持暂停。")
                elif not listener.is_listening or not listener.is_healthy():
                    if not app.get('no_audio') and not app.get('xiaozhi_bridge') and not getattr(listener, 'wake_reply_pcm', None):
                        app['voice_startup_state'] = 'error'
                        print('[WebServer] 唤醒应答未准备好，不播放成功音、不放行自动语音；网页灯控仍可用。')
                        if controller:
                            await asyncio.get_running_loop().run_in_executor(None, controller.set_board_led, 'off')
                        return
                    app['voice_startup_state'] = 'starting_capture'
                    started = await _start_voice_capture(listener, controller.run_boot_ceremony, abort_event)
                    if shutting_down or (abort_event and abort_event.is_set()):
                        return
                    app['voice_startup_state'] = 'waiting_wake' if started else 'error'
                    if started:
                        print("[WebServer] 语音监听已随模型就绪自动启动。")
                    else:
                        print("[WebServer] 语音监听自动启动失败 (上组线程退出中或硬件忙)。")
                        startup = getattr(listener, '_startup_thread', None)
                        if controller and not (startup and startup.is_alive()):
                            await asyncio.get_running_loop().run_in_executor(None, controller.set_board_led, 'off')
                else:
                    app['voice_startup_state'] = 'waiting_wake'
            elif controller:
                await asyncio.get_running_loop().run_in_executor(None, controller.set_board_led, 'off')
            return
        except (asyncio.CancelledError, InterruptedError):
            print("[WebServer] 后台模型预热任务被取消/中断。")
            agent.model_status = "cancelled"
            startup = getattr(listener, '_startup_thread', None)
            if (controller and not shutting_down and not (startup and startup.is_alive())
                    and not (listener and getattr(listener, 'is_listening', False))):
                try:
                    await asyncio.to_thread(controller.set_board_led, 'off')
                except Exception:
                    pass
            raise asyncio.CancelledError()
        except Exception as error:
            agent.model_status = "error"
            agent.model_ready = False
            agent.last_model_error = str(error)
            print(f"[WebServer] 模型预热失败 (尝试 {attempt}/{max_retries}，保持降级运行)：{error}")
            if attempt < max_retries:
                if abort_event and abort_event.is_set():
                    agent.model_status = "cancelled"
                    break
                if globals().get('shutting_down', False):
                    agent.model_status = "cancelled"
                    break
                try:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                except asyncio.CancelledError:
                    agent.model_status = "cancelled"
                    raise
            else:
                agent.model_status = "unreachable"
                agent.model_ready = False
                guidance = f"本地大模型服务不可达。请检查 Ollama 服务是否已启动 (如执行 `ollama serve`)，并核对模型 '{getattr(agent.semantic, 'model', 'qwen2.5:7b')}' 是否已拉取。恢复后可通过 POST /api/retry_warmup 触发重试。"
                agent.model_recovery_guidance = guidance
                print(f"[WebServer] {guidance}")
                if controller and not (listener and getattr(listener, 'is_listening', False)):
                    await asyncio.get_running_loop().run_in_executor(None, controller.set_board_led, 'off')

async def on_cleanup(app: web.Application):
    global listener, agent, controller, pro_api, shutting_down
    shutting_down = True
    warmup_state = app.get('warmup_state')
    abort_event = warmup_state['abort_event'] if warmup_state else app.get('warmup_abort_event')
    if abort_event:
        abort_event.set()

    warmup_task = app.get('warmup_task')
    if warmup_task and not warmup_task.done():
        warmup_task.cancel()
        try:
            await asyncio.wait_for(warmup_task, timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass

    # 等待底层独立预热工作线程退出，明确超时状态与资源归属
    warmup_thread = warmup_state['thread'] if warmup_state else app.get('warmup_thread')
    if warmup_thread and warmup_thread.is_alive():
        await asyncio.to_thread(warmup_thread.join, 1.0)
        if warmup_thread.is_alive():
            # 真实网络阻塞等原因导致工作线程未能在有界超时内退出：
            # 绝不虚假宣称线程已被回收，如实记录 exit_complete=False 并保留 unresponsive_thread 归属引用
            if warmup_state:
                warmup_state['exit_complete'] = False
                warmup_state['unresponsive_thread'] = warmup_thread
            print(f"[WebServer] 预热工作线程在 1.0s 内未退出 (可能网络阻塞)，明确标记 exit_complete=False，归属: {warmup_thread.name}")
        else:
            if warmup_state:
                warmup_state['exit_complete'] = True
                warmup_state['unresponsive_thread'] = None
    elif warmup_state:
        warmup_state['exit_complete'] = True
        warmup_state['unresponsive_thread'] = None

    cleanup_state = app.get('cleanup_state')
    if cleanup_state is None:
        cleanup_state = {
            'listener_stopped': None,
            'exit_complete': None,
            'unresponsive_threads': [],
            'retained_resources': {},
            'deferred_cleanup_scheduled': False,
        }

    # 1. 停止后台周期任务、视觉采集与音乐播放，禁止接收新交互 (在所属事件循环关闭前完成异步收尾)
    stop_failure = None
    if pro_api:
        try:
            if hasattr(pro_api, 'stop_tasks'):
                await pro_api.stop_tasks()
            else:
                await pro_api.cleanup()
            cleanup_state['pro_api_tasks_stopped'] = True
            cleanup_state['pro_api_cleaned'] = True
        except Exception as ex:
            stop_failure = str(ex)
            cleanup_state['task_stop_error'] = stop_failure
            print(f"[WebServer] pro_api 任务停止异常: {ex}")

    if app.get('discovery'):
        try:
            await asyncio.to_thread(app['discovery'].close)
        except Exception:
            pass

    # 2. 在事件循环仍运行时，停止监听并等待正在执行的交互
    listener_stopped = True
    if listener:
        # 在线程池中执行 stop，避免阻塞 asyncio 事件循环导致工作线程死锁
        stop_ok = await asyncio.to_thread(listener.stop, 2.0)
        has_live = bool(getattr(listener, 'has_live_threads', lambda: False)())
        if not stop_ok or has_live:
            listener_stopped = False
            pending = list(getattr(listener, 'stop_pending_threads', []))
            print(f"[WebServer] 监听器停止未完成 (超时挂起或有存活工作/收尾线程: {pending})")

    cleanup_state['listener_stopped'] = listener_stopped

    # 2b. 等待正在排队或执行中的聊天工作记录（依据每个工作独立的 done_event，绝不受线程池复用干扰）
    chat_wait_timeout = 2.0
    t_chat_start = time.monotonic()
    while time.monotonic() - t_chat_start < chat_wait_timeout:
        current_jobs = get_active_chat_jobs()
        if not current_jobs or all(j.is_done() for j in current_jobs):
            break
        await asyncio.sleep(0.05)

    pending_jobs = [j for j in get_active_chat_jobs() if not j.is_done()]
    chat_stopped = (len(pending_jobs) == 0)
    cleanup_state['chat_stopped'] = chat_stopped
    cleanup_state['pending_chat_jobs'] = pending_jobs
    arcade = cleanup_state.pop("arcade", None)
    if arcade is not None:
        from arcade_runner import release_web_arcade
        await release_web_arcade(arcade)
    if not chat_stopped:
        print(f"[WebServer] 聊天交互工作仍在排队或执行中 (未完成工作记录数: {len(pending_jobs)})")

    # 汇总所有未退出的活跃交互与监听工作
    active_workers = _live_service_threads(pro_api, listener)
    all_interactions_stopped = listener_stopped and chat_stopped and not active_workers

    # 3. 确认所有使用者（监听器与底层聊天工作）退出后，再关闭记忆数据库和控制器；超时则保留资源、报告未完成
    target_ctrl = controller
    target_listener = listener
    target_api = pro_api
    target_agent = agent
    target_memory = getattr(agent, 'memory', None) or (pro_api.agent.memory if pro_api and hasattr(pro_api, 'agent') else None)

    def _close_shared_resources():
        global listener
        if 'close_errors' not in cleanup_state:
            cleanup_state['close_errors'] = {}

        # 释放记忆数据库 (必须在所有使用者完全退出后关闭)
        if target_api and hasattr(target_api, 'close_resources'):
            try:
                target_api.close_resources()
                if target_memory and hasattr(target_memory, 'closed') and not target_memory.closed:
                    cleanup_state['memory_closed'] = False
                    cleanup_state['close_errors']['memory'] = "MemoryStore is not marked closed after close_resources()"
                    cleanup_state['retained_resources']['memory'] = target_memory
                else:
                    cleanup_state['memory_closed'] = True
            except Exception as ex:
                cleanup_state['memory_closed'] = False
                cleanup_state['close_errors']['memory'] = str(ex)
                cleanup_state['retained_resources']['memory'] = target_memory
                print(f"[WebServer] pro_api 资源关闭异常: {ex}")
        elif target_memory and hasattr(target_memory, 'close'):
            try:
                target_memory.close()
                if hasattr(target_memory, 'closed') and not target_memory.closed:
                    cleanup_state['memory_closed'] = False
                    cleanup_state['close_errors']['memory'] = "MemoryStore is not marked closed after close()"
                    cleanup_state['retained_resources']['memory'] = target_memory
                else:
                    cleanup_state['memory_closed'] = True
            except Exception as ex:
                cleanup_state['memory_closed'] = False
                cleanup_state['close_errors']['memory'] = str(ex)
                cleanup_state['retained_resources']['memory'] = target_memory
                print(f"[WebServer] memory 关闭异常: {ex}")
        else:
            cleanup_state['memory_closed'] = True

        # 释放硬件控制器
        if target_ctrl and hasattr(target_ctrl, 'close'):
            try:
                target_ctrl.close()
                release_light_controller(target_ctrl)
                if listener is target_listener and getattr(listener, 'controller', None) is target_ctrl:
                    listener = None
                cleanup_state['controller_closed'] = True
            except Exception as ex:
                cleanup_state['controller_closed'] = False
                cleanup_state['close_errors']['controller'] = str(ex)
                cleanup_state['retained_resources']['controller'] = target_ctrl
                print(f"[WebServer] controller 关闭异常: {ex}")
        else:
            cleanup_state['controller_closed'] = True

    if all_interactions_stopped:
        _close_shared_resources()
        warmup_ok = app.get('warmup_state', {}).get('exit_complete')
        no_errors = len(cleanup_state.get('close_errors', {})) == 0
        cleanup_state['exit_complete'] = bool(
            (warmup_ok is not False) and stop_failure is None
            and no_errors
            and cleanup_state.get('memory_closed', False)
            and cleanup_state.get('controller_closed', False)
        )
    else:
        # 核心关键闭环：仍有未退出的监听或聊天任务时，严禁提前关闭仍在使用的 controller 与 memory 数据库！
        cleanup_state['exit_complete'] = False
        cleanup_state['controller_closed'] = False
        cleanup_state['memory_closed'] = False
        cleanup_state['deferred_cleaned'] = False
        cleanup_state['unresponsive_threads'] = list(active_workers)
        cleanup_state['pending_chat_jobs'] = list(pending_jobs)
        cleanup_state['retained_resources']['controller'] = target_ctrl
        cleanup_state['retained_resources']['memory'] = target_memory
        cleanup_state['deferred_cleanup_scheduled'] = True
        print(f"[WebServer] 交互或监听退出未完成，保持控制器与记忆库引用，安排安全延后清理 (保护工作线程数: {len(active_workers)}, 保护聊天工作数: {len(pending_jobs)})")

        target_workers = list(active_workers)
        target_chat_jobs = list(pending_jobs)

        def _safe_deferred_cleanup():
            # 使用统一等待截止时间，绝非每个任务各自等待累计超长
            max_wait_total = float(os.environ.get('KURISU_DEFERRED_CLEANUP_TIMEOUT', '3.0'))
            deadline = time.monotonic() + max_wait_total

            # 1. 等待未退出的采集、播放与监听线程 (真正随任务退出而终止的独立 OS 线程)
            for th in target_workers:
                if th and th.is_alive():
                    remaining = max(0.0, deadline - time.monotonic())
                    if remaining > 0.0:
                        th.join(timeout=remaining)

            # 2. 等待未退出的聊天工作记录 (依据每次交互独立的 done_event，绝不受线程池复用干扰)
            for job in target_chat_jobs:
                if not job.is_done():
                    remaining = max(0.0, deadline - time.monotonic())
                    if remaining > 0.0:
                        job.wait(timeout=remaining)

            # 到期后重新检查完成状态
            still_alive_threads = _live_service_threads(target_api, target_listener)
            for worker in target_workers:
                if worker.is_alive() and worker not in still_alive_threads:
                    still_alive_threads.append(worker)
            still_pending_jobs = [j for j in target_chat_jobs if not j.is_done()]
            if still_alive_threads or still_pending_jobs:
                # 超时仍有任务未完成：继续保留资源并报告未完成，禁止关闭控制器与记忆库、禁止标记清理完成
                cleanup_state['exit_complete'] = False
                cleanup_state['controller_closed'] = False
                cleanup_state['memory_closed'] = False
                cleanup_state['deferred_cleaned'] = False
                cleanup_state['unresponsive_threads'] = still_alive_threads
                cleanup_state['pending_chat_jobs'] = still_pending_jobs
                print(f"[WebServer] 延后清理截止时间到达，仍有任务存活 (线程: {[th.name for th in still_alive_threads]}, 聊天工作: {still_pending_jobs})，继续保留控制器与记忆库，禁止关闭，标记退出未完成")
                # Keep the bounded shutdown deadline. Resource users that
                # return later still need an owner after the event loop exits.
                def wait_for_release():
                    for job in still_pending_jobs:
                        job.wait()
                    remaining = still_alive_threads
                    while remaining:
                        for worker in remaining:
                            worker.join()
                        remaining = _live_service_threads(target_api, target_listener)
                    _finish_cleanup()

                late = threading.Thread(target=wait_for_release, daemon=True,
                                        name="webserver_deferred_cleanup_late")
                cleanup_state["late_cleanup_thread"] = late
                late.start()
            else:
                _finish_cleanup()

        def _finish_cleanup():
            # Only the final waiter closes the shared resources.
            cleanup_state['listener_stopped'] = True
            cleanup_state['chat_stopped'] = True
            cleanup_state['pro_api_tasks_stopped'] = True
            cleanup_state['pro_api_cleaned'] = True
            cleanup_state['unresponsive_threads'] = []
            cleanup_state['pending_chat_jobs'] = []
            _close_shared_resources()
            cleanup_state['deferred_cleaned'] = True
            warmup_ok = app.get('warmup_state', {}).get('exit_complete', True)
            no_errors = len(cleanup_state.get('close_errors', {})) == 0
            cleanup_state['exit_complete'] = bool(
                (warmup_ok is not False)
                and no_errors
                and cleanup_state.get('memory_closed', False)
                and cleanup_state.get('controller_closed', False)
            )
            if cleanup_state['exit_complete']:
                print("[WebServer] 活跃工作/收尾任务已全部完成，延后关闭记忆库与 controller 完成。")
            else:
                print(f"[WebServer] 延后关闭存在异常，标记 exit_complete=False: {cleanup_state.get('close_errors')}")

        deferred_th = threading.Thread(target=_safe_deferred_cleanup, daemon=True, name="webserver_deferred_cleanup")
        deferred_th.start()
        cleanup_state['deferred_cleanup_thread'] = deferred_th

async def on_shutdown(app):
    # Wake scan requests before aiohttp waits for outstanding HTTP handlers.
    if hasattr(pro_api, "cancel_scans"):
        pro_api.cancel_scans()
    for ws in list(active_websockets):await ws.close(code=1001,message=b'Server shutdown')
    connection=app.get('xiaozhi_connection')
    if connection:
        await connection.close();await connection.ws.close(code=1001,message=b'Server shutdown')

@web.middleware
async def no_cache_cors_middleware(request: web.Request, handler):
    if request.method == "OPTIONS":
        response = web.Response()
    else:
        try:
            response = await handler(request)
        except web.HTTPException as ex:
            response = ex
    path = request.path.lower()
    if path.endswith((".html", ".js", ".css")) or path == "/" or path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

def create_app(simulate=False,no_audio=False) -> web.Application:
    # 严格先进行完整生命周期与旧任务/旧线程检查；若被拒绝，旧服务的 shutting_down 准入状态与资源归属必须保持不变
    check_reinit_allowed()
    global shutting_down
    shutting_down = False
    from access_control import AccessPolicy, access_middleware, pair, auth_challenge, resolve_trust_private
    app = web.Application(client_max_size=21*1024*1024, middlewares=[access_middleware, no_cache_cors_middleware])
    trust_private = resolve_trust_private()
    app['access_policy'] = AccessPolicy(token=os.environ.get('KURISU_ACCESS_TOKEN'),
        origins=filter(None, os.environ.get('KURISU_ALLOWED_ORIGINS','').split(',')),
        trust_private=trust_private)
    app.router.add_post('/api/pair', pair)
    app.router.add_post('/api/auth/challenge', auth_challenge)
    app.router.add_get('/api/health', handle_health)
    app.router.add_get('/api/auth/challenge', auth_challenge)
    simulate = simulate or os.environ.get('KURISU_SIMULATE') == '1'
    app['simulate']=simulate;app['no_audio']=no_audio
    warmup_abort_ev = threading.Event()
    app['warmup_state'] = {
        'abort_event': warmup_abort_ev,
        'thread': None,
        'exit_complete': None,
        'unresponsive_thread': None,
    }
    app['warmup_abort_event'] = warmup_abort_ev
    app['cleanup_state'] = {
        'listener_stopped': None,
        'chat_stopped': None,
        'pending_chat_jobs': [],
        'exit_complete': None,
        'unresponsive_threads': [],
        'retained_resources': {},
        'deferred_cleanup_scheduled': False,
        'pro_api_tasks_stopped': False,
        'pro_api_cleaned': False,
        'memory_closed': False,
        'controller_closed': False,
        'deferred_cleaned': False,
        'close_errors': {},
    }
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.on_shutdown.append(on_shutdown)
    app.router.add_get("/", handle_index)
    app.router.add_get("/apk", handle_apk_download)
    app.router.add_get("/download/Kurisu_Amadeus.apk", handle_apk_download)
    app.router.add_post("/api/chat", handle_chat)
    app.router.add_post("/api/retry_warmup", handle_retry_warmup)
    app.router.add_post("/api/ceremony", handle_ceremony)
    app.router.add_post("/api/mode", handle_mode)
    app.router.add_post("/api/volume", handle_volume)
    app.router.add_post("/api/cmd", handle_cmd)
    app.router.add_post("/api/game", handle_game)
    app.router.add_get("/api/game/mario/frame", handle_mario_frame)
    app.router.add_post("/api/arcade", handle_arcade)
    app.router.add_get("/api/arcade/frame", handle_arcade_frame)
    app.router.add_get("/api/status", handle_status)
    app.router.add_get("/ws", handle_ws)
    from advanced_api import register
    register(app,lambda:pro_api)
    from xiaozhi_bridge import register as register_xiaozhi
    app['xiaozhi_bridge']=os.environ.get('KURISU_XIAOZHI_BRIDGE')=='1'
    register_xiaozhi(app,lambda:pro_api,app['xiaozhi_bridge'],simulate)
    app.router.add_static("/", STATIC_DIR)
    return app

if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--simulate',action='store_true',help='No serial/UDP/camera/microphone/model/speaker access')
    parser.add_argument('--no-audio',action='store_true')
    parser.add_argument('--host', help='Default: 127.0.0.1 in simulation, 0.0.0.0 for paired LAN clients')
    parser.add_argument('--port',type=int,default=8080)
    args=parser.parse_args();WEB_PORT=args.port
    if args.simulate:os.environ['KURISU_SIMULATE']='1'
    from music_engine import DEFAULT_MUSIC_GAIN
    if 'KURISU_MUSIC_GAIN' not in os.environ:os.environ['KURISU_MUSIC_GAIN']=str(DEFAULT_MUSIC_GAIN)
    from access_control import load_access_token
    os.environ['KURISU_ACCESS_TOKEN'] = load_access_token()
    app = create_app(args.simulate,args.no_audio)
    host = args.host or ("127.0.0.1" if app["simulate"] else "0.0.0.0")
    app["bind_host"] = host
    print("\n" + "="*60)
    if app["simulate"]:
        print(f"离线演示模式 · 监听地址 {host} · 端口 {WEB_PORT}")
    else:
        print("  🚀 未来道具研究所 · 牧濑红莉栖具身中枢 (全时强制 WiFi 通信)")
        print("  ● 控制协议: 强制经由局域网 WiFi UDP 8888 直通传输 (不论 USB 是否插接)")
        print(f"  ● 电脑本机访问: http://localhost:{WEB_PORT}")
        print("  ● 手机控制地址将在板端连接后显示")
    print("="*60 + "\n")
    web.run_app(app, host=host, port=WEB_PORT)
