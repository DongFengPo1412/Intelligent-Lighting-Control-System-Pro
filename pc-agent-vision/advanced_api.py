"""Functional Pro API, with explicit simulation and separately enabled sensors."""

import asyncio
import json
import math
import os
import time
import threading
import uuid
from concurrent.futures import Future
from pathlib import Path
from aiohttp import web
from mcp_server import McpSession
from memory_store import MemoryCleared, memory_job
from multimodal_hub import MultimodalHub
from music_engine import MusicPlayer
from music_library import MusicLibrary, LibraryPlayback, TrackUnavailable
from music_commands import MusicCommands
from pro_paths import data_dir, cache_dir


class ProApi:
    def __init__(self, controller, agent, voice):
        self.controller = controller
        self.agent = agent
        self.voice = voice
        self.vision = MultimodalHub(controller, voice)
        self.music = MusicPlayer(controller)
        self.library = MusicLibrary(
            data_dir() / "music-library.json", cache_dir() / "music-library-tags.json"
        )
        self.controller._music_library = self.library
        self.playback = LibraryPlayback(self.library, self.music)
        self.music_commands = MusicCommands(self.library, self.playback)
        self.agent.music_commands = self.music_commands
        self.scan_task = None
        self.sessions = {}
        self.life_task = None
        self.agent.sensor_context = self.sensor_context
        self.controller._sensor_context = self.sensor_context
        from light_tools import LIGHT_TOOL_DEFINITIONS, execute_tool
        from pro_tools import DEFINITIONS, execute

        self.mcp_definitions = LIGHT_TOOL_DEFINITIONS + DEFINITIONS
        self.mcp_execute = lambda name, args: (
            execute(name, args, controller, agent.memory)
            if name.startswith("self.")
            else execute_tool(name, args)
        )
        calibration = data_dir() / "gaze-calibration.json"
        if calibration.exists():
            try:
                payload = json.loads(calibration.read_text(encoding="utf-8"))
                self.vision.features.gaze.load_payload(payload)
            except (OSError, ValueError, TypeError) as exc:
                self.vision.error = str(exc)

    def sensor_context(self):
        from realtime_context import system_clock_snapshot

        return dict(
            simulated=self.controller.port == "SIMULATION",
            clock=system_clock_snapshot(),
            vision=self.vision.status(),
            music=dict(
                running=self.music.running,
                features=self.music.features,
                error=self.music.error,
            ),
        )

    def start(self):
        self._stop_scan = threading.Event()
        self._scan_requests = asyncio.Lock()
        self.life_task = asyncio.create_task(self._life_clock())
        if self.library.root and self.controller.port != "SIMULATION":
            # Track the actual worker: cancelling an asyncio wrapper cannot
            # interrupt a blocked filesystem read.
            self._scan_worker = threading.Thread(
                target=self.library.scan, kwargs={"cancelled": self._stop_scan},
                name="music_library_scan", daemon=True,
            )
            self._scan_worker.start()

    def cancel_scans(self):
        if hasattr(self, "_stop_scan"):
            self._stop_scan.set()
        if self.scan_task is not None:
            self.scan_task.cancel()

    async def _refresh_library(self, operation, data):
        async with self._scan_requests:
            if self._stop_scan.is_set():
                raise ConnectionError("服务正在关闭，曲库扫描已取消。")
            worker = getattr(self, "_scan_worker", None)
            if worker is not None and worker.is_alive():
                raise ValueError("曲库正在扫描，请稍后再试。")

            # A blocked directory read can outlive the HTTP request. Keep
            # ownership of the thread until it has observed cancellation.
            future = Future()

            def refresh():
                if not future.set_running_or_notify_cancel():
                    return
                try:
                    options = dict(cancelled=self._stop_scan, playback=self.playback)
                    catalog = (self.library.configure(data["root"], **options)
                               if operation == "configure" else self.library.scan(**options))
                    future.set_result(catalog)
                except Exception as exc:
                    future.set_exception(exc)

            self._scan_worker = threading.Thread(target=refresh, name="music_library_scan", daemon=True)
            self._scan_worker.start()
            self.scan_task = asyncio.wrap_future(future)
            try:
                catalog = await self.scan_task
                if catalog is None:
                    raise ConnectionError("服务正在关闭，曲库扫描已取消。")
                return catalog
            except asyncio.CancelledError:
                if self._stop_scan.is_set():
                    raise ConnectionError("服务正在关闭，曲库扫描已取消。") from None
                raise
            finally:
                self.scan_task = None

    async def _wait_for_library(self):
        # A later play/upload must not be cleared by an earlier refresh. Wait
        # on the event loop, never in the worker pool needed by shutdown.
        async with self._scan_requests:
            if self._stop_scan.is_set():
                raise ConnectionError("服务正在关闭。")

    def music_status(self):
        # Polling runs on the event loop. A worker may be decoding, awaiting
        # a device ACK or handing off capture before publishing its queue.
        queue, player = self.playback, self.music
        if queue.operations.acquire(blocking=False):
            try:
                if player.operations.acquire(blocking=False):
                    try:
                        result = queue.status()
                        phase = queue.playback_phase()
                        listener = getattr(self.controller, "_voice_listener", None)
                        wake = getattr(listener, "wake_available", None)
                        available = bool(wake and wake())
                        result.update(
                            transitioning=False, phase=phase, running=player.running,
                            sending=phase == "sending", features=player.features,
                            visual_fluid=player.visual_fluid, analysis=player.analysis_stats,
                            library=self.library.status(), gain=player.gain, highpass_hz=player.highpass_hz,
                            voice_wake=player.running and available, wake_available=available,
                        )
                        return result
                    finally:
                        player.operations.release()
            finally:
                queue.operations.release()
        return dict(transitioning=True, phase="transitioning", current=None,
                    queue_count=0, queue_index=-1, music_attempt=None, candidates=[],
                    running=False, sending=False, paused=False, stop_pending=player.stop_pending,
                    duration=0, position=0, error=None, features={}, analysis={},
                    visual_fluid=None, voice_wake=False, wake_available=False, library={},
                    gain=player.gain, highpass_hz=player.highpass_hz)

    def _music_command(self, command, *args):
        # Unlike polling, an HTTP command must return its own committed state.
        # Run both steps in the worker before another queue operation can start.
        with self.playback.operations:
            command(*args)
            with self.music.operations:
                return self.music_status()

    async def _life_clock(self):
        from datetime import datetime

        while True:
            if not self.vision.started:
                try:
                    await asyncio.to_thread(
                        self.controller.pet_context, datetime.now().hour, 0, True, False
                    )
                except (ConnectionError, OSError):
                    pass
            await asyncio.sleep(30)

    async def handle(self, request):
        action = request.match_info["action"]
        try:
            if action == "frame" and request.method == "GET":
                frame = await asyncio.to_thread(self.controller.frame)
                return web.json_response(
                    frame, status=200 if frame.get("status") == "ok" else 503
                )
            if action == "status":
                connection = request.app.get("xiaozhi_connection")
                is_sim = getattr(self.controller, "port", "") == "SIMULATION"
                conn_attr = getattr(self.controller, "control_connected", False)
                is_connected = conn_attr() if callable(conn_attr) else bool(conn_attr)
                firmware_val = "simulation" if is_sim else ("online" if is_connected else "offline")
                return web.json_response(
                    dict(
                        simulated=is_sim,
                        vision=self.vision.status(),
                        music=self.music_status(),
                        xiaozhi=dict(
                            connected=connection is not None,
                            tools=connection.remote_tools if connection else [],
                        ),
                        continuous=os.environ.get("KURISU_CONTINUOUS", "1") == "1",
                        firmware_validation=firmware_val,
                        firmware_connected=is_connected,
                    )
                )
            if action == "memory" and request.method == "GET":
                return web.json_response(self.agent.memory.list())
            if action == "library" and request.method == "GET":
                result = await asyncio.to_thread(
                    self.library.search,
                    request.query.get("q", ""),
                    int(request.query.get("offset", 0)),
                    int(request.query.get("limit", 30)),
                )
                return web.json_response(result)
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError("JSON object required")
            if action == "library":
                operation = data.get("action", "scan")
                if operation not in ("configure", "scan"):
                    raise ValueError("Unknown library operation")

                result = await self._refresh_library(operation, data)
            elif action == "memory":
                if request.method == "DELETE":
                    result = {"removed": self.agent.memory.forget(data["id"])}
                elif data.get("clear") is True:
                    await asyncio.to_thread(self.agent.clear_memory)
                    result = {"cleared": True}
                else:
                    result = {
                        "id": await asyncio.to_thread(
                            memory_job(self.agent.memory, self.agent.memory.remember),
                            data["text"],
                            data.get("id"),
                            data.get("kind", "fact"),
                        )
                    }
            elif action == "documents":
                text = data["text"]
                ids = await asyncio.to_thread(
                    memory_job(self.agent.memory, self.agent.memory.remember_document), text
                )
                result = {"chunks": len(ids), "ids": ids}
            elif action == "canvas":
                ok = await asyncio.to_thread(self.controller.canvas, data["hex"])
                if ok:
                    ok = await asyncio.to_thread(self.controller.set_mode, 29)
                if not ok:
                    raise ConnectionError("Canvas not acknowledged")
                result = {"applied": True}
            elif action == "difficulty":
                if not await asyncio.to_thread(
                    self.controller.difficulty, data["level"], data["adaptive"]
                ):
                    raise ConnectionError("Difficulty not acknowledged")
                result = {"applied": True}
            elif action == "track-calibrate":
                if not await asyncio.to_thread(self.controller.track_calibrate, **data):
                    raise ConnectionError("Tracker calibration not acknowledged")
                result = {"applied": True}
            elif action == "device-tool":
                connection = request.app.get("xiaozhi_connection")
                if connection is None:
                    raise ConnectionError("No native XiaoZhi client connected")
                tool = next(
                    (
                        t
                        for t in connection.remote_tools
                        if t.get("name") == data["name"]
                    ),
                    None,
                )
                if tool is None:
                    raise ValueError("Tool was not advertised by the device")
                from mcp_server import validate_arguments

                validate_arguments(data.get("arguments", {}), tool["inputSchema"])
                result = await connection.request_device(
                    "tools/call",
                    {"name": data["name"], "arguments": data.get("arguments", {})},
                )
            elif action == "vision":
                if type(data.get("enabled")) is not bool:
                    raise ValueError("enabled must be a boolean")
                source_raw = str(data.get("source") or "camera").strip().lower()
                is_remote_req = source_raw in ("remote", "phone")
                source = "remote" if is_remote_req else "camera"
                policy = request.app.get("access_policy")
                is_admin = True if policy is None else policy.has_admin_auth(request)
                active_source = getattr(self.vision, "source", "none")
                active_sid = getattr(self.vision, "active_session_id", None)
                is_running = bool(getattr(self.vision, "started", False))

                if source == "camera" and not is_admin:
                    return web.json_response(
                        {"error": "pc_camera_requires_admin_auth", "pairing_required": True},
                        status=401,
                    )
                if is_remote_req and data.get("enabled") and is_running:
                    if active_source == "camera" and not is_admin:
                        return web.json_response(
                            {"error": "pc_camera_active_requires_admin_auth", "pairing_required": True},
                            status=401,
                        )
                    if active_source == "remote" and active_sid:
                        if policy is not None and not policy.is_vision_session_owner(request, session_id=active_sid):
                            return web.json_response(
                                {"error": "vision_session_ownership_required", "pairing_required": True},
                                status=401,
                            )
                if not data.get("enabled") and is_running:
                    if active_source == "camera" and not is_admin:
                        return web.json_response(
                            {"error": "pc_camera_requires_admin_auth", "pairing_required": True},
                            status=401,
                        )
                    if active_source == "remote" and active_sid:
                        target_sid = data.get("session_id") or active_sid
                        if policy is not None and not policy.is_vision_session_owner(request, session_id=target_sid):
                            return web.json_response(
                                {"error": "vision_session_ownership_required", "pairing_required": True},
                                status=401,
                            )

                page = None
                if source == "camera" and ("pc_page" in data or "pc_order" in data):
                    owner, order = data.get("pc_page"), data.get("pc_order")
                    if (not isinstance(owner, str) or len(owner) != 32
                            or any(ch not in "0123456789abcdef" for ch in owner)
                            or type(order) is not int or not 0 < order < 2**53):
                        raise ValueError("Invalid camera page or operation")
                    page = (owner, order)
                switching = data.get("pc_switch", False)
                if type(switching) is not bool or (switching and (not page or not data.get("enabled"))):
                    raise ValueError("Invalid camera mode switch")

                if self.controller.port == "SIMULATION" and data.get("enabled"):
                    raise ValueError(
                        "Simulation does not open a camera; use observations"
                    )

                vision_cap_cookie = None
                clear_vision_cookie = False
                if data.get("enabled"):
                    ticket = self.vision.camera_start_ticket(page) if switching else self.vision.camera_start_ticket()
                    session_id = None
                    try:
                        if source == "remote":
                            session_id = await asyncio.to_thread(
                                self.vision.start_remote,
                                data.get("mode", "pet"),
                                data.get("rotation", 0),
                                data.get("mirrored", True),
                                ticket=ticket,
                                on_expire=policy.revoke_vision_capability if policy is not None else None,
                            )
                        else:
                            camera = data.get("camera", 0)
                            if type(camera) is not int or not 0 <= camera <= 9:
                                raise ValueError("Invalid PC camera index")
                            session_id = await asyncio.to_thread(
                                self.vision.start,
                                data.get("mode", "pet"),
                                camera,
                                ticket=ticket,
                                **({"page": page} if page else {}),
                                **({"switching": True} if switching else {}),
                            )
                        # Another page may have taken over since the worker returned.
                        with self.vision.started_session(source, session_id) as result:
                            if policy is not None:
                                vision_cap_cookie = policy.issue_vision_capability(
                                    session_id, request.remote or "127.0.0.1", source=source,
                                )
                                result["vision_token"] = vision_cap_cookie
                    except Exception:
                        if source == "remote" and session_id:
                            await asyncio.to_thread(self.vision.stop_remote, session_id)
                        raise
                else:
                    if source == "remote":
                        # Bind a legacy stop without an explicit ID to the session we inspected.
                        session_id = data.get("session_id", active_sid)
                        if session_id and not await asyncio.to_thread(self.vision.stop_remote, session_id):
                            session_id = None
                    elif page:
                        session_id = await asyncio.to_thread(self.vision.stop_page, *page)
                    elif data.get("session_id") is not None:
                        session_id = await asyncio.to_thread(
                            self.vision.stop, camera_session_id=data["session_id"]
                        )
                    else:
                        session_id = await asyncio.to_thread(self.vision.stop)
                    if policy is not None and session_id:
                        policy.revoke_vision_capability(session_id)
                        clear_vision_cookie = True
                    result = self.vision.status()
                resp = web.json_response(result)
                if vision_cap_cookie:
                    resp.set_cookie(
                        "kurisu_vision_session",
                        vision_cap_cookie,
                        httponly=True,
                        samesite="Strict",
                        secure=request.secure,
                    )
                elif clear_vision_cookie:
                    resp.del_cookie("kurisu_vision_session")
                return resp
            elif action == "observations":
                if data.get("mode", "pet") not in self.vision.MODES or not isinstance(
                    data.get("observation"), dict
                ):
                    raise ValueError("Invalid simulated observation/mode")
                if self.controller.port != "SIMULATION":
                    raise ValueError("Synthetic observations are simulation-only")
                self.vision.mode = data.get("mode", "pet")
                await asyncio.to_thread(self.vision.process, data["observation"])
                result = self.vision.status()
            elif action == "calibrate":
                error, profile = self.vision.calibrate(
                    data["samples"], data_dir() / "gaze-calibration.json",
                    expected=data.get("calibration_context"),
                    source=data.get("source"),
                    camera_id=data.get("camera"),
                    rotation=data.get("rotation"),
                    mirrored=data.get("mirrored"),
                    width=data.get("width"),
                    height=data.get("height"),
                )
                result = {
                    "rms_training_error": error,
                    "independent_accuracy_measured": False,
                    "profile": profile,
                }
            elif action == "enroll":
                result = await asyncio.to_thread(self.vision.enroll, data["name"])
            elif action == "music":
                await self._wait_for_library()
                operation = data.get("action")
                if data.get("stop") or operation == "stop":
                    result = await asyncio.to_thread(self._music_command, self.playback.stop)
                elif operation == "pause":
                    result = await asyncio.to_thread(self._music_command, self.playback.pause)
                elif operation == "resume":
                    result = await asyncio.to_thread(self._music_command, self.playback.resume)
                elif operation == "seek" or "seek" in data:
                    target_pos = data["seek"] if "seek" in data else data.get("position")
                    token = data.get("seek_token")
                    if "seek_token" in data and (not isinstance(token, str) or not token):
                        raise ValueError("播放状态未知，本次定位未执行。")
                    result = await asyncio.to_thread(
                        self._music_command, self.playback.seek, target_pos, token
                    )
                elif operation in ("next", "previous"):
                    result = await asyncio.to_thread(
                        self._music_command, self.playback.step, 1 if operation == "next" else -1
                    )
                elif operation == "options":
                    result = await asyncio.to_thread(
                        self._music_command, self.playback.set_options, data.get("repeat"), data.get("order")
                    )
                elif operation == "gain" or "gain" in data:
                    new_gain = float(data.get("gain", 1.0))
                    highpass = float(data.get("highpass_hz", self.music.highpass_hz))
                    if not math.isfinite(new_gain) or not 0 < new_gain <= 5.0:
                        raise ValueError("Music gain must be finite and in (0, 5]")
                    if not math.isfinite(highpass) or not 60 <= highpass <= 400:
                        raise ValueError("Speaker highpass must be in 60..400 Hz")
                    self.music.gain = new_gain
                    self.music.highpass_hz = highpass
                    result = self.music_status()
                elif "track_id" in data:
                    result = await asyncio.to_thread(
                        self._music_command, self.playback.play,
                        data["track_id"],
                        data.get("visual", "fluid"),
                        data.get("scope", ""),
                        data.get("single", False),
                    )
                elif "query" in data:
                    result = await asyncio.to_thread(
                        self.music_commands.select, data["query"]
                    )
                    return web.json_response(result)
                elif "url" in data:
                    visual = data.get("visual", "fluid")
                    if visual not in ("fluid", "spectrum"):
                        raise ValueError("Music visual must be fluid or spectrum")
                    raise ValueError("网络音频直链已被安全策略禁用，请使用本地音乐上传(/api/pro/music-upload)或本地曲库")
                else:
                    raise ValueError(
                        "Specify stop or an uploaded track; upload files via /api/pro/music-upload"
                    )
            else:
                raise ValueError("Unknown operation")
            return web.json_response(result)
        except MemoryCleared:
            return web.json_response({"error": "memory_cleared"}, status=409)
        except (KeyError, ValueError, TypeError, RuntimeError, TrackUnavailable) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except ConnectionError as exc:
            return web.json_response({"error": str(exc)}, status=503)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def upload_music(self, request):
        try:
            raw = await request.read()
            if not raw or len(raw) > 20 * 1024 * 1024:
                raise ValueError("Music size must be <=20 MiB")
            visual = request.query.get("visual", "fluid")
            if visual not in ("fluid", "spectrum"):
                raise ValueError("Music visual must be fluid or spectrum")
            await self._wait_for_library()
            await asyncio.to_thread(self.playback.play_upload, raw, visual == "fluid")
            return web.json_response(
                # Existing API field denotes startup of the host worker only.
                {"started": True, "simulated": self.controller.port == "SIMULATION"}
            )
        except (ValueError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except ConnectionError as exc:
            return web.json_response({"error": str(exc)}, status=503)
        except web.HTTPException as exc:
            return web.json_response({"error": exc.reason}, status=exc.status)
        except Exception:
            return web.json_response({"error": "Unable to start music playback"}, status=500)

    async def mcp(self, request):
        from urllib.parse import urlsplit

        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            return web.Response(status=403)
        version = request.headers.get("MCP-Protocol-Version")
        if version and version not in McpSession.VERSIONS:
            return web.Response(status=400)
        sid = request.headers.get("Mcp-Session-Id")
        if request.method == "DELETE":
            if sid not in self.sessions:
                return web.Response(status=404)
            del self.sessions[sid]
            return web.Response(status=204)
        try:
            message = await request.json()
        except Exception:
            return web.json_response(
                dict(
                    jsonrpc="2.0",
                    id=None,
                    error=dict(code=-32700, message="Parse error"),
                ),
                status=400,
            )
        if sid and sid not in self.sessions:
            return web.Response(status=404)
        if sid:
            session = self.sessions[sid][0]
            self.sessions[sid] = (session, time.monotonic())
        else:
            session = McpSession(self.mcp_definitions, self.mcp_execute)
        response = await asyncio.to_thread(memory_job(self.agent.memory, session.dispatch), message)
        if (
            not sid
            and isinstance(message, dict)
            and message.get("method") == "initialize"
            and response
            and "result" in response
        ):
            sid = uuid.uuid4().hex
            now = time.monotonic()
            self.sessions = {
                k: v for k, v in self.sessions.items() if now - v[1] < 3600
            }
            if len(self.sessions) >= 64:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[sid] = (session, now)
        if response is None:
            return web.Response(status=202)
        return web.json_response(
            response, headers={"Mcp-Session-Id": sid} if sid else {}
        )

    async def stop_tasks(self):
        """停止后台周期任务、视觉采集与音乐播放，禁止接收新交互"""
        if self.life_task:
            self.life_task.cancel()
            await asyncio.gather(self.life_task, return_exceptions=True)
            self.life_task = None
        worker = getattr(self, "_scan_worker", None)
        scan = self.scan_task
        self.cancel_scans()

        # Signal both consumers before waiting for either one's join timeout.
        vision, playback = await asyncio.gather(
            asyncio.to_thread(self.vision.stop),
            asyncio.to_thread(self.playback.stop, False),
            return_exceptions=True,
        )
        if scan is not None:
            await asyncio.gather(scan, return_exceptions=True)
            self.scan_task = None
        if worker is not None and worker.is_alive():
            await asyncio.to_thread(worker.join, 1.0)
            if worker.is_alive():
                raise RuntimeError("Music library scan has not stopped")
        if isinstance(playback, ConnectionError):
            # A missing board ACK must not prevent local shutdown.
            print(f"[Music] {playback}")
            playback = None
        for failure in (vision, playback):
            if isinstance(failure, BaseException):
                raise failure

    def close_resources(self):
        """确认使用者退出后，释放记忆数据库等底层共享持久化资源"""
        if hasattr(self.agent, "memory") and self.agent.memory and hasattr(self.agent.memory, "close"):
            try:
                self.agent.memory.close()
            except Exception:
                pass

    async def cleanup(self):
        await self.stop_tasks()
        self.close_resources()


def register(app, api_getter):
    async def handle(request):
        return await api_getter().handle(request)

    async def mcp(request):
        return await api_getter().mcp(request)

    async def upload(request):
        return await api_getter().upload_music(request)

    async def camera_feed(request):
        api = api_getter()
        if not api or not hasattr(api, "vision"):
            return web.Response(status=503, text="Vision not ready")
        response = web.StreamResponse(
            status=200,
            reason="OK",
            headers={
                "Content-Type": "multipart/x-mixed-replace; boundary=frame",
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "Access-Control-Allow-Origin": "*",
            },
        )
        await response.prepare(request)
        try:
            while True:
                jpeg = api.vision.get_latest_jpeg()
                if jpeg:
                    chunk = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
                    )
                    await response.write(chunk)
                await asyncio.sleep(0.05)
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        return response

    async def camera_frame(request):
        api = api_getter()
        if not api or not hasattr(api, "vision"):
            return web.Response(status=503, text="Vision not ready")
        jpeg = api.vision.get_latest_jpeg()
        if not jpeg:
            return web.Response(status=404, text="No camera frame available")
        return web.Response(
            body=jpeg,
            content_type="image/jpeg",
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def camera_devices(request):
        if request.app.get("simulate"):
            return web.json_response({"devices": [], "simulated": True})
        api = api_getter()
        if api is None:
            return web.json_response({"error": "Vision not ready"}, status=503)
        if getattr(api.controller, "port", None) == "SIMULATION":
            return web.json_response({"devices": [], "simulated": True})

        def detect():
            import cv2
            import sys

            devices = []
            backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
            for idx in range(3):
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, backend)
                    if cap.isOpened():
                        ok, frame = cap.read()
                        if ok and frame is not None and getattr(frame, "size", 1):
                            devices.append({"id": idx, "name": f"电脑摄像头 {idx}"})
                except Exception as exc:
                    print(f"[Vision] Camera {idx} probe failed: {exc}")
                finally:
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception as exc:
                            print(f"[Vision] Camera {idx} release failed: {exc}")
            return devices

        devices = await asyncio.to_thread(detect)
        return web.json_response({"devices": devices})

    async def upload_frame(request):
        api = api_getter()
        if not api or not hasattr(api, "vision"):
            return web.Response(status=503, text="Vision not ready")
        raw = await request.read()
        if not raw:
            return web.Response(status=400, text="Empty frame")
        mode = request.headers.get("X-Vision-Mode") or request.query.get("mode")
        session_id = request.headers.get("X-Vision-Session") or request.query.get("session_id")
        rot_hdr = request.headers.get("X-Camera-Rotation")
        mir_hdr = request.headers.get("X-Camera-Mirrored")
        apply_rot_hdr = request.headers.get("X-Camera-Rotate")
        rotation = int(rot_hdr) if rot_hdr is not None and rot_hdr.lstrip("-").isdigit() else None
        mirrored = None if mir_hdr is None else (mir_hdr.lower() in ("1", "true", "yes"))
        apply_rotation = bool(apply_rot_hdr and apply_rot_hdr.lower() in ("1", "true", "yes"))
        try:
            obs = await asyncio.to_thread(
                api.vision.process_remote_frame,
                raw,
                mode,
                session_id,
                rotation,
                mirrored,
                apply_rotation,
            )
            vision_status = api.vision.status()
            frame_cmd = obs.get("device_command")
            if isinstance(frame_cmd, dict):
                cmd_attempted = bool(frame_cmd.get("attempted", False))
                cmd_ack = frame_cmd.get("acknowledged") if cmd_attempted else None
                cmd_error = frame_cmd.get("error") if cmd_attempted else None
                frame_seq = frame_cmd.get("frame_seq")
                cmd_session = frame_cmd.get("session_id")
            else:
                cmd_attempted = False
                cmd_ack = None
                cmd_error = obs.get("reason") if (obs.get("stale") or obs.get("dropped")) else None
                frame_seq = None
                cmd_session = session_id
            if obs.get("stale") or obs.get("dropped"):
                cmd_attempted = False
                cmd_ack = None
            return web.json_response(
                {
                    "status": "ok",
                    "upload_accepted": not bool(obs.get("dropped")),
                    "observation_fresh": bool(not obs.get("stale") and not obs.get("dropped") and vision_status.get("fresh")),
                    "session_id": cmd_session,
                    "frame_seq": frame_seq,
                    "device_command_attempted": cmd_attempted,
                    "device_command_acknowledged": cmd_ack,
                    "device_error": cmd_error,
                    "device_command": frame_cmd,
                    "observation": obs,
                    "vision": vision_status,
                }
            )
        except Exception as exc:
            status_code = 409 if any(k in str(exc).lower() for k in ("stopped", "stale", "missing", "rejected", "no remote")) else 400
            return web.json_response({"error": str(exc)}, status=status_code)

    app.router.add_get("/api/pro/camera/feed", camera_feed)
    app.router.add_get("/api/pro/camera/frame", camera_frame)
    app.router.add_post("/api/pro/camera/frame", upload_frame)
    app.router.add_post("/api/pro/vision/frame", upload_frame)
    app.router.add_get("/api/pro/camera/devices", camera_devices)
    app.router.add_post("/api/pro/music-upload", upload)
    app.router.add_route("*", "/api/pro/{action}", handle)
    app.router.add_post("/mcp", mcp)
    app.router.add_delete("/mcp", mcp)
