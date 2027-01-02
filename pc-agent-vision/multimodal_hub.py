"""One camera owner and one arbitration policy for visual interaction modes."""

from collections import OrderedDict
import json
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from pro_paths import data_dir
from visual_features import GazeCalibration, VisualFeatures


class ControlArbiter:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.until = 0
        self.lock = threading.RLock()

    def claim_user(self, seconds=15):
        with self.lock:
            self.until = self.clock() + seconds

    def allows_automatic(self):
        with self.lock:
            return self.clock() >= self.until


class _RemoteMediaPipeHandle:
    """Reference-counted MediaPipe session resource preventing concurrent process() and close()."""

    def __init__(self, hands, face):
        self.hands = hands
        self.face = face
        self.infer_lock = threading.Lock()
        self._ref_lock = threading.Lock()
        self._active_refs = 0
        self._close_requested = False
        self._closed = False

    def try_acquire(self) -> bool:
        with self._ref_lock:
            if self._close_requested or self._closed:
                return False
            self._active_refs += 1
            return True

    def infer(self, rgb):
        with self.infer_lock:
            if self._closed:
                return None, None
            return self.hands.process(rgb), self.face.process(rgb)

    def release(self):
        should_close = False
        with self._ref_lock:
            if self._active_refs > 0:
                self._active_refs -= 1
            if self._close_requested and self._active_refs == 0 and not self._closed:
                self._closed = True
                should_close = True
        if should_close:
            self._close_models()

    def request_close(self):
        should_close = False
        with self._ref_lock:
            self._close_requested = True
            if self._active_refs == 0 and not self._closed:
                self._closed = True
                should_close = True
        if should_close:
            self._close_models()

    def _close_models(self):
        with self.infer_lock:
            for model in (self.hands, self.face):
                if model is not None:
                    try:
                        model.close()
                    except Exception:
                        pass


class MultimodalHub:
    MODES = {"pet", "fingertip", "sandbox", "gesture_game", "gaze_game", "identity"}
    MAX_REMOTE_PENDING_FRAMES = 2
    FIRST_FRAME_TIMEOUT = 30.0

    def __init__(self, controller, voice=None):
        self.controller = controller
        self.voice = voice
        self.arbiter = ControlArbiter()
        controller._arbiter = self.arbiter
        controller._vision_hub = self
        self.automatic_enabled = True
        self.features = VisualFeatures()
        self.stop_event = threading.Event()
        self.thread = None
        self._pending_capture = None
        self.mode = "pet"
        self.last_observation = {}
        self._observation_profile = None
        self.error = None
        self.camera = 0
        self.last_seen = time.monotonic()
        self.last_input = 0
        self.last_greet = 0
        self._set_restore_target(None)
        self._readback = None
        self.started = False
        self.source = "none"
        self.active_session_id = None
        self.session_epoch = 0
        self.pending_direction = None
        self.direction_since = 0
        self.last_face = None
        self.face_sample_at = None
        self.face_session = None
        self.face_lock = threading.RLock()
        self.identity = None
        self.smile_since = None
        self.strain_since = None
        self.last_celebration = 0
        self.observed_at = 0
        self.latest_jpeg = None
        self.frame_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._camera_generation = 0
        self._pc_owner = None
        self._pc_order = OrderedDict()  # bounded per-tab high water marks, never published
        self._stops_in_progress = 0
        player = getattr(controller, "_music_player", None)
        self.display_lock = getattr(player, "display_lock", None) or getattr(controller, "_sim_lock", None) or threading.RLock()
        self._remote_mp_handle = None
        self._remote_hands = None
        self._remote_face = None
        self._remote_pending_frames = 0
        self._remote_frame_seq = 0
        self._first_frame_timer = None
        self._frame_cmd_ctx = threading.local()
        self.input_rotation = 0
        self.input_mirrored = True
        self.input_width = 0
        self.input_height = 0
        self.calibration_invalidated_reason = None
        self.last_device_command_attempted = False
        self.last_device_command_acknowledged = None
        self.last_device_command_at = 0.0
        self.last_device_error = None

    def current_calibration_profile(self, source=None, camera_id=None, rotation=None, mirrored=None, width=None, height=None):
        src = source if source is not None else (self.source if self.source in ("camera", "remote") else "camera")
        cam = self.camera if camera_id is None else camera_id
        rot = self.input_rotation if rotation is None else rotation
        mir = self.input_mirrored if mirrored is None else mirrored
        w = self.input_width if width is None else width
        h = self.input_height if height is None else height
        return self.features.gaze.normalize_profile({
            "source": src,
            "camera_id": cam,
            "rotation": rot,
            "mirrored": mir,
            "width": w,
            "height": h,
        })

    def _calibration_context(self):
        return dict(session_id=self.active_session_id, profile=self.current_calibration_profile())

    def calibrate(self, samples, path, *, expected=None, **overrides):
        """Publish a fit only for the capture that supplied its samples."""
        with self._state_lock:
            context = self._calibration_context()
            if expected is not None and (not self.started or not self.active_session_id
                                         or self.stop_event.is_set() or expected != context):
                raise ValueError("摄像头或画面设置已变化，请重新校准。")
            # Older API clients may submit offline samples with a source profile.
            profile = context["profile"] if expected is not None else self.current_calibration_profile(**overrides)
        candidate = GazeCalibration()
        error = candidate.fit(samples, profile=profile)
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                pending = Path(tmp.name)
            try:
                pending.write_text(json.dumps(candidate.to_payload()), encoding="utf-8")
                with self._state_lock:
                    if context != self._calibration_context() or (expected is not None and self.stop_event.is_set()):
                        raise ValueError("摄像头或画面设置已变化，请重新校准。")
                    pending.replace(path)
                    self.features.gaze = candidate
                    self.calibration_invalidated_reason = None
            finally:
                pending.unlink(missing_ok=True)
        except OSError as exc:
            raise RuntimeError("无法保存视线校准，请检查本地数据目录。") from exc
        return error, profile

    def _check_calibration_compatibility(self, profile=None):
        prof = profile or self.current_calibration_profile()
        ok, reason = self.features.gaze.is_compatible_with(prof)
        self.calibration_invalidated_reason = None if ok else reason
        return ok, reason

    def _take_remote_mp(self):
        """Detach this session's models under _state_lock, then close outside it."""
        handle = self._remote_mp_handle
        self._remote_mp_handle = None
        self._remote_hands = None
        self._remote_face = None
        return handle

    def _record_device_command(self, ok):
        ack_ok = bool(ok)
        ctx = getattr(self._frame_cmd_ctx, "current", None)
        if ctx is not None:
            meta = ctx.get("frame_meta")
            if meta is not None and not self._is_frame_valid(meta):
                return ack_ok
            ctx["attempted"] = True
            ctx["command_count"] += 1
            if not ack_ok:
                ctx["failed_count"] += 1
            ctx["acknowledged"] = (ctx["failed_count"] == 0)
            ctx["error"] = None if ctx["failed_count"] == 0 else "板端未确认视觉联动指令"
        self.last_device_command_attempted = True
        self.last_device_command_acknowledged = ack_ok if ctx is None else ctx["acknowledged"]
        self.last_device_command_at = time.time()
        self.last_device_error = None if self.last_device_command_acknowledged else "板端未确认视觉联动指令"
        return ack_ok

    def _reset_device_command_state(self):
        self.last_device_command_attempted = False
        self.last_device_command_acknowledged = None
        self.last_device_command_at = 0.0
        self.last_device_error = None

    def get_latest_jpeg(self):
        if hasattr(self, "frame_lock"):
            with self.frame_lock:
                return self.latest_jpeg
        return None

    def _validate_vision_mode(
        self,
        mode,
        target_source="camera",
        target_camera=0,
        target_rotation=None,
        target_mirrored=None,
    ):
        if mode not in self.MODES:
            raise ValueError(f"不支持的视觉交互模式: {mode}")

        if mode in ("gesture_game", "gaze_game"):
            current_mode = getattr(self.controller, "mode", None)
            if current_mode is None:
                try:
                    from wifi_gateway import get_wifi_gateway
                    current_mode = get_wifi_gateway().last_mode
                except Exception:
                    current_mode = None

            if isinstance(current_mode, int):
                is_supported_game = False
                if current_mode in (19, 21):
                    is_supported_game = True
                elif current_mode == 32:
                    try:
                        from arcade_runner import get_arcade_session
                        gid = get_arcade_session(self.controller).status.get("game_id")
                        if gid in (33, 41):
                            is_supported_game = True
                    except Exception:
                        pass
                if not is_supported_game:
                    raise ValueError("手势/视线游戏需要先在街机菜单中选择支持体感控制的游戏卡带（#033 贪吃蛇 或 #041 俄罗斯方块）并启动游戏。")
            elif current_mode is None:
                raise ValueError("手势/视线游戏需要先在街机菜单中选择支持体感控制的游戏卡带（#033 贪吃蛇 或 #041 俄罗斯方块）并启动游戏。")

            if mode == "gaze_game":
                gaze = getattr(getattr(self, "features", None), "gaze", None)
                if gaze is not None:
                    if gaze.coefficients is None:
                        raise ValueError("视线游戏需要先完成视线校准，请先在视线校准区域完成校准。")
                    # Check source compatibility without mutating active session state prior to commit.
                    if getattr(gaze, "profile", None) is not None:
                        target_profile = self.current_calibration_profile(
                            source=target_source,
                            camera_id=target_camera,
                            rotation=target_rotation,
                            mirrored=target_mirrored,
                            width=0,
                            height=0,
                        )
                        ok, reason = gaze.is_compatible_with(target_profile)
                        if not ok:
                            raise ValueError(f"摄像头来源或几何配置已变更（{reason}），旧视线校准已失效，请重新完成视线校准。")

        return {"pet": 17, "identity": 17, "fingertip": 26, "sandbox": 27}.get(mode)

    def _request_vision_mode(self, desired):
        if desired is not None:
            ok = bool(self.controller.send_json({"cmd": "mode", "val": desired}))
            if not ok:
                with self._state_lock:
                    if not self.started:
                        self._record_device_command(False)
                raise ConnectionError(f"视觉显示模式切换失败 (mode {desired})，未收到板端回执")

    def _set_restore_target(self, mode):
        self.previous_auto_mode = mode
        self._restore_attempts = 0
        self._next_restore = 0

    def pet_restore_state(self):
        """Preserve the remaining retry budget only for automatic ambient lighting."""
        with self._state_lock:
            if self.mode == "pet" and self.previous_auto_mode == 17:
                return self._restore_attempts, self._next_restore
            if self._readback:
                return self._readback[2]
            return None

    def _automatic_mode(self, mode, frame_meta, now):
        # A frame can wait behind music or a new camera session after inference.
        # Revalidate at dispatch, under the same lock as the new display owner.
        with self.display_lock:
            if not self.automatic_enabled or not self.arbiter.allows_automatic() or not self._is_frame_valid(frame_meta):
                return False
            epoch = self.session_epoch
            ok = self.controller.send_json({"cmd": "mode", "val": mode})
            with self._state_lock:
                if not self._is_frame_valid(frame_meta):
                    return False
                if self._record_device_command(ok):
                    self._set_restore_target(17 if mode == 31 else None)
                    return True
            if mode == 31:
                # The board may have entered ambient mode despite a lost ACK.
                self.reconcile_mode(epoch, now, restore=(0, 0))
            return False

    def _cancel_first_frame_timer(self):
        if self._first_frame_timer is not None:
            self._first_frame_timer.cancel()
            self._first_frame_timer = None

    def _reset_observations(self):
        self._cancel_first_frame_timer()
        """Reset short-lived frame state under _state_lock, keeping calibration and identities."""
        self.last_observation = {}
        self._observation_profile = None
        self.observed_at = 0
        self.last_seen = time.monotonic()
        self.last_input = self.direction_since = 0
        self.pending_direction = None
        self.smile_since = self.strain_since = None
        self._set_restore_target(None)
        self._readback = None
        self._record_face(None)
        with self.frame_lock:
            self.latest_jpeg = None
        # Old inference may still finish. Keep its blink history separate.
        gaze = self.features.gaze
        self.features = VisualFeatures()
        self.features.gaze = gaze

    def _begin_session(self, mode):
        self.session_epoch += 1
        self._reset_observations()
        self.automatic_enabled = True
        self.arbiter.until = 0
        self.mode = mode
        if mode in ("gesture_game", "gaze_game"):
            self._reset_device_command_state()

    def _require_pc_owner(self, page):
        # An explicit start may take over. A selection can only continue a live
        # capture from the same page, including rapid changes with replies in flight.
        if (not page or self.source != "camera" or not self.started
                or self.stop_event.is_set() or page[0] != self._pc_owner
                or not self.thread or not self.thread.is_alive()):
            raise RuntimeError("Camera mode switch requires an active capture on this page")

    def camera_start_ticket(self, switch_page=None):
        """Snapshot before dispatch so even a queued start can be cancelled."""
        with self._state_lock:
            if self._stops_in_progress:
                raise RuntimeError("Camera is still stopping")
            if switch_page:
                self._require_pc_owner(switch_page)
            return self._camera_generation

    def _record_pc_order(self, owner, order):
        self._pc_order[owner] = order
        self._pc_order.move_to_end(owner)
        while len(self._pc_order) > 256:
            self._pc_order.popitem(last=False)

    def stop_page(self, owner, order):
        """Cancel this tab's delayed requests even if no start reply arrived."""
        with self._state_lock:
            if order <= self._pc_order.get(owner, 0):
                return None
            self._record_pc_order(owner, order)
            if self.source != "camera" or owner != self._pc_owner:
                return None
            target = self.active_session_id
        # Recheck the exact session under the stop lock. Never fall back to global stop.
        if target:
            return self.stop(camera_session_id=target)

    def _check_camera_start(self, ticket, camera, page=None, switching=False):
        with self._state_lock:
            if switching:
                self._require_pc_owner(page)
            if page and page[1] <= self._pc_order.get(page[0], 0):
                raise RuntimeError("Camera request superseded")
            if ticket != self._camera_generation or self._stops_in_progress:
                raise RuntimeError("Camera start cancelled by stop")
            if self.thread and self.thread.is_alive():
                if self.stop_event.is_set() or not self.started or self.source != "camera":
                    raise RuntimeError("Camera has not released yet")
                if camera is None:
                    raise RuntimeError("Stop the local camera before starting remote session")
                if camera != self.camera:
                    raise ValueError("Stop the camera before changing its index")

    @contextmanager
    def _camera_handoff(self, camera, ticket):
        """Only replace a live phone stream after the camera worker has a frame."""
        if self.source != "remote":
            yield None
            return
        ready, decision = threading.Event(), threading.Event()
        errors = []

        def admit():
            ready.set()
            decision.wait()
            return self.thread is threading.current_thread()

        def prepare():
            try:
                self._capture(camera, admit)
            except Exception as exc:
                errors.append(str(exc))
            finally:
                ready.set()

        worker = threading.Thread(target=prepare, daemon=True)
        with self._state_lock:
            # Stop must either invalidate this ticket or see a started worker.
            self._check_camera_start(ticket, camera)
            self._pending_capture = worker
            worker.start()
        try:
            if not ready.wait(4):
                raise ConnectionError("等待电脑摄像头首帧超时")
            if errors or not worker.is_alive():
                raise ConnectionError(errors[0] if errors else "电脑摄像头启动失败")
            yield worker
        finally:
            # An aborted worker releases its own capture and models without
            # publishing frames or resetting the still-active phone session.
            decision.set()
            if self.thread is not worker:
                worker.join(timeout=0.5)

    def start(self, mode="pet", camera=0, *, ticket=None, page=None, switching=False):
        if camera in ("remote", -1, "phone"):
            return self.start_remote(mode=mode, ticket=ticket)
        if mode not in self.MODES or type(camera) is not int or not 0 <= camera <= 9:
            raise ValueError("Invalid vision mode/camera")
        if ticket is None:
            ticket = self.camera_start_ticket()
        old_remote_handle = None
        with self.display_lock:
            self._check_camera_start(ticket, camera, page, switching)
            desired_mode = self._validate_vision_mode(
                mode,
                target_source="camera",
                target_camera=camera,
                target_rotation=0,
                target_mirrored=True,
            )
            if self._pending_capture and self._pending_capture is not self.thread and self._pending_capture.is_alive():
                raise RuntimeError("Camera has not released yet")
            phone_id = self.active_session_id
            with self._camera_handoff(camera, ticket) as candidate:
                self._check_camera_start(ticket, camera, page, switching)
                if candidate and self.active_session_id != phone_id:
                    raise RuntimeError("Phone session ended during camera handoff")
                self._request_vision_mode(desired_mode)
                # Stop may have arrived while opening the camera or awaiting the board.
                with self._state_lock:
                    self._check_camera_start(ticket, camera, page, switching)
                    if candidate and self.active_session_id != phone_id:
                        raise RuntimeError("Phone session ended during camera handoff")
                    prev_source = self.source
                    if prev_source == "remote":
                        old_remote_handle = self._take_remote_mp()
                    self._begin_session(mode)
                    if desired_mode is not None:
                        self._record_device_command(True)
                    self.active_session_id = f"cam_{self.session_epoch}_{int(time.time())}"
                    self._pc_owner = page[0] if page else None
                    if page:
                        self._record_pc_order(*page)
                    self.source = "camera"
                    self.input_rotation = 0
                    self.input_mirrored = True
                    if prev_source != "camera":
                        self.input_width = 0
                        self.input_height = 0
                    self.started = True
                    self.camera = camera
                    self._check_calibration_compatibility()
                    if not (self.thread and self.thread.is_alive()):
                        self.error = None
                        self.stop_event.clear()
                        self.thread = candidate or threading.Thread(target=self._capture, daemon=True)
                        if candidate is None:
                            try:
                                self.thread.start()
                            except RuntimeError as exc:
                                self.thread = None
                                self.started = False
                                self.source = "none"
                                self.active_session_id = self._pc_owner = None
                                self.error = str(exc)
                                raise
                    session_id = self.active_session_id
        if old_remote_handle is not None:
            old_remote_handle.request_close()
        return session_id

    def start_remote(self, mode="pet", rotation=0, mirrored=True, *, ticket=None, on_expire=None):
        if mode not in self.MODES:
            raise ValueError("Invalid vision mode")
        rotation = int(rotation) % 360
        if ticket is None:
            ticket = self.camera_start_ticket()
        with self.display_lock:
            # A PC start may have published its worker while we waited for the display.
            self._check_camera_start(ticket, None)
            desired_mode = self._validate_vision_mode(
                mode,
                target_source="remote",
                target_camera=None,
                target_rotation=rotation,
                target_mirrored=mirrored,
            )
            self._request_vision_mode(desired_mode)
            with self._state_lock:
                # A full stop can invalidate either source while waiting for the board.
                self._check_camera_start(ticket, None)
                handle = self._take_remote_mp()
                self.stop_event.clear()
                self._begin_session(mode)
                if desired_mode is not None:
                    self._record_device_command(True)
                session_id = f"remote_{self.session_epoch}_{int(time.time())}"
                self.active_session_id = session_id
                self.source = "remote"
                self.input_rotation = rotation
                self.input_mirrored = bool(mirrored)
                self.input_width = 0
                self.input_height = 0
                self.started = True
                self.error = None
                self._check_calibration_compatibility()
                # No reply may reach the phone. Only the first decoded frame
                # admitted for this session confirms the stream.
                def expire():
                    if self.stop_remote(session_id, pending_only=True) and on_expire:
                        on_expire(session_id)

                timer = threading.Timer(self.FIRST_FRAME_TIMEOUT, expire)
                timer.daemon = True
                self._first_frame_timer = timer
                timer.start()
        if handle is not None:
            handle.request_close()
        return session_id

    @contextmanager
    def started_session(self, source, session_id):
        """Keep a start reply and its capability bound to the same live session."""
        with self._state_lock:
            if (not self.started or self.stop_event.is_set() or self.source != source
                    or not session_id or self.active_session_id != session_id
                    or (source == "camera" and not (self.thread and self.thread.is_alive()))):
                raise RuntimeError("Vision start cancelled or superseded")
            yield self.status()

    def _compatible_mode(self, mode):
        compatible = {
            "pet": {17},
            "identity": {17},
            "fingertip": {26},
            "sandbox": {27},
            "gesture_game": {19, 21, 32},
            "gaze_game": {19, 21, 32},
        }
        return mode in compatible.get(self.mode, set())

    def manual_mode(self, mode):
        with self._state_lock:
            # Invalidate in-flight frames before dispatch, including consecutive
            # manual selections. A failed older request cannot restore control.
            self.session_epoch += 1
            self.automatic_enabled = self._compatible_mode(mode)
            self._readback = None
            self._set_restore_target(None)
            return self.session_epoch

    def reconcile_mode(self, epoch, now=None, restore=None):
        """Recover after a failed command only when the actual mode is known."""
        now = time.monotonic() if now is None else now
        with self._state_lock:
            if self.session_epoch != epoch or not self.started:
                return
            self.automatic_enabled = False
            self._readback = (epoch, now + 1.0, restore)
        if getattr(self.controller, "port", None) == "SIMULATION":
            actual = self.controller.mode
        else:
            try:
                result = self.controller.command_result({"cmd": "status"})
            except (AttributeError, OSError, RuntimeError, ValueError):
                return
            actual = result.get("mode") if isinstance(result, dict) and result.get("status") == "ok" else None
        if type(actual) is int and 0 <= actual <= 32:
            with self._state_lock:
                if self.session_epoch == epoch:
                    automatic_ambient = self.mode == "pet" and actual == 31 and restore is not None
                    self.automatic_enabled = automatic_ambient or self._compatible_mode(actual)
                    if automatic_ambient:
                        self.previous_auto_mode = 17
                        self._restore_attempts, self._next_restore = restore
                    self._readback = None

    def stop_remote(self, session_id=None, *, pending_only=False):
        """A delayed phone stop must never clean up a newer session."""
        with self._state_lock:
            if pending_only and self._first_frame_timer is None:
                return False
            if self.source != "remote" or (session_id is not None and self.active_session_id != session_id):
                return False
            self.started = False
            self.source = "none"
            self.active_session_id = None
            self.session_epoch += 1
            self._reset_observations()
            handle = self._take_remote_mp()
            self._reset_device_command_state()
        if handle is not None:
            handle.request_close()
        return True

    def stop(self, *, camera_session_id=None):
        with self._state_lock:
            # A page can lose its PC session while its stop is queued.
            if camera_session_id is not None and (
                self.source != "camera" or self.active_session_id != camera_session_id
            ):
                return None
            self._camera_generation += 1
            self._stops_in_progress += 1
            self.stop_event.set()
            worker = self.thread
        try:
            # Capture may need the state or display lock to finish.
            if worker:
                worker.join(timeout=4)
                if worker.is_alive():
                    raise RuntimeError("Camera has not released yet")
            with self._state_lock:
                stopped_session = self.active_session_id
                self.started = False
                self.source = "none"
                self.active_session_id = None
                self.session_epoch += 1
                self._reset_observations()
                handle = self._take_remote_mp()
                self._reset_device_command_state()
            if handle is not None:
                handle.request_close()
            return stopped_session
        finally:
            with self._state_lock:
                self._stops_in_progress -= 1

    def _record_face(self, image, frame_meta=None):
        """Publish a detached sample; a missing/invalid crop invalidates enrollment."""
        with self._state_lock, self.face_lock:
            if frame_meta is not None and not self._is_frame_valid(frame_meta):
                return
            self.face_session = (self.active_session_id, self.session_epoch) if image is not None else None
            self.last_face = image.copy() if image is not None else None
            self.face_sample_at = time.monotonic() if image is not None else None

    def _is_frame_valid(self, frame_meta=None):
        """Check whether in-flight frame still belongs to the active session and epoch."""
        if frame_meta is None:
            # Allow explicit synthetic/simulation observation injection
            if getattr(self.controller, "port", None) == "SIMULATION" or not self.started:
                return True
            return self.started and not self.stop_event.is_set()
        source, session_id, epoch = frame_meta
        with self._state_lock:
            if not self.started or self.stop_event.is_set():
                return False
            if self.source != source:
                return False
            if self.session_epoch != epoch:
                return False
            if self.active_session_id != session_id:
                return False
            return True

    def _process_cv_frame(
        self,
        image,
        hands_or_handle,
        face=None,
        is_flipped=False,
        frame_meta=None,
        raw_mirrored=None,
        apply_flip=None,
        source=None,
        rotation=None,
        apply_rotation=False,
    ):
        import cv2
        import numpy as np
        import mediapipe as mp

        frame_rotation = self.input_rotation if rotation is None else (int(rotation) % 360)
        if apply_rotation and frame_rotation in (90, 180, 270):
            rot_code = {
                90: cv2.ROTATE_90_CLOCKWISE,
                180: cv2.ROTATE_180,
                270: cv2.ROTATE_90_COUNTERCLOCKWISE,
            }[frame_rotation]
            image = cv2.rotate(image, rot_code)

        do_flip = (not is_flipped) if apply_flip is None else bool(apply_flip)
        declared_raw_mirrored = bool(is_flipped) if raw_mirrored is None else bool(raw_mirrored)
        if do_flip:
            image = cv2.flip(image, 1)
        effective_mirrored = (not declared_raw_mirrored) if do_flip else declared_raw_mirrored

        h, w = image.shape[:2]
        side = min(h, w)
        image = image[
            (h - side) // 2 : (h + side) // 2, (w - side) // 2 : (w + side) // 2
        ]
        with self._state_lock:
            if not self._is_frame_valid(frame_meta):
                return {"present": False, "stale": True}
            features = self.features
            self.input_width = int(w)
            self.input_height = int(h)
            frame_source = source or (frame_meta[0] if frame_meta else None) or (self.source if self.source in ("camera", "remote") else "camera")
            active_profile = self.current_calibration_profile(
                source=frame_source,
                camera_id=self.camera if frame_source == "camera" else None,
                rotation=frame_rotation,
                mirrored=effective_mirrored,
                width=w,
                height=h,
            )
            self._check_calibration_compatibility(active_profile)

        preview = image.copy()
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        if isinstance(hands_or_handle, _RemoteMediaPipeHandle):
            hand, faces = hands_or_handle.infer(rgb)
            if hand is None or faces is None:
                return {"present": False, "stale": True}
        else:
            hand = hands_or_handle.process(rgb)
            faces = face.process(rgb)

        # Check validity right after ML inference; if session was stopped or switched, discard
        if not self._is_frame_valid(frame_meta):
            return {"present": False, "stale": True}

        observation = {"present": bool(faces.multi_face_landmarks)}
        if hand.multi_hand_landmarks:
            hl = hand.multi_hand_landmarks[0]
            observation["hand"] = features.hand(
                [[v.x, v.y, v.z] for v in hl.landmark]
            )
            mp.solutions.drawing_utils.draw_landmarks(
                preview, hl, mp.solutions.hands.HAND_CONNECTIONS
            )
            pt8 = hl.landmark[8]
            cx, cy = int(pt8.x * side), int(pt8.y * side)
            cv2.circle(preview, (cx, cy), 8, (0, 255, 0), -1)
            cv2.circle(preview, (cx, cy), 12, (255, 255, 255), 2)
            if observation.get("hand", {}).get("pinch"):
                cv2.putText(preview, "PINCH", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
        if faces.multi_face_landmarks:
            fl = faces.multi_face_landmarks[0]
            points = [[v.x, v.y, v.z] for v in fl.landmark]
            observation.update(features.face(points, time.monotonic(), side, side, active_profile=active_profile))

            pts = np.array(points)
            lo = np.clip(pts[:, :2].min(axis=0), 0, 1)
            hi = np.clip(pts[:, :2].max(axis=0), 0, 1)
            x1, y1 = int(lo[0] * side), int(lo[1] * side)
            x2, y2 = int(hi[0] * side), int(hi[1] * side)
            cv2.rectangle(preview, (x1, y1), (x2, y2), (255, 120, 0), 2)

            crop = image[y1:y2, x1:x2]
            image_sample = (
                cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (100, 100))
                if crop.size else None
            )
            self._record_face(image_sample, frame_meta)
            if self.mode == "identity" and self.identity is None:
                from identity_store import IdentityStore

                self.identity = IdentityStore()
            if self.mode == "identity" and self.identity and self._is_frame_valid(frame_meta):
                label, confidence = self.identity.predict(image_sample)
                observation["identity"] = label
                observation["identity_distance"] = confidence
                cv2.putText(preview, f"{label}", (x1, max(20, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        else:
            self._record_face(None, frame_meta)

        if not self._is_frame_valid(frame_meta):
            return {"present": False, "stale": True}

        enc_ok, enc_buf = cv2.imencode(".jpg", preview, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if enc_ok:
            with self._state_lock, self.frame_lock:
                if self._is_frame_valid(frame_meta):
                    self.latest_jpeg = enc_buf.tobytes()

        if self._is_frame_valid(frame_meta):
            self.process(observation, frame_meta=frame_meta, profile=active_profile)
        return observation

    def process_remote_frame(self, raw_bytes, mode=None, session_id=None, rotation=None, mirrored=None, apply_rotation=False):
        import cv2
        import numpy as np
        import mediapipe as mp

        nparr = np.frombuffer(raw_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("Failed to decode image")

        handle = None
        acquired_slot = False
        frame_cmd = None
        prev_ctx = getattr(self._frame_cmd_ctx, "current", None)
        with self._state_lock:
            if not self.started or self.stop_event.is_set():
                raise RuntimeError("Vision session is stopped")
            if self.source == "camera":
                raise RuntimeError("Local camera is active; remote frame rejected")
            if self.source != "remote":
                raise RuntimeError("No remote vision session active")
            if not session_id:
                raise RuntimeError("Missing vision session ID")
            if session_id != self.active_session_id:
                raise RuntimeError("Stale or invalid session ID")
            if self._remote_pending_frames >= self.MAX_REMOTE_PENDING_FRAMES:
                return {
                    "present": False,
                    "dropped": True,
                    "reason": "queue_full",
                    "device_command": {
                        "session_id": session_id,
                        "epoch": self.session_epoch,
                        "frame_seq": None,
                        "attempted": False,
                        "command_count": 0,
                        "failed_count": 0,
                        "acknowledged": None,
                        "error": "queue_full",
                    },
                }
            self._cancel_first_frame_timer()
            self._remote_pending_frames += 1
            self._remote_frame_seq += 1
            frame_seq = self._remote_frame_seq
            acquired_slot = True

            try:
                if mode and mode in self.MODES:
                    self.mode = mode
                if rotation is not None:
                    self.input_rotation = int(rotation) % 360
                if mirrored is not None:
                    self.input_mirrored = bool(mirrored)

                frame_meta = (self.source, session_id, self.session_epoch)
                frame_rotation = self.input_rotation
                frame_mirrored = bool(self.input_mirrored)
                frame_cmd = {
                    "session_id": session_id,
                    "epoch": self.session_epoch,
                    "frame_seq": frame_seq,
                    "attempted": False,
                    "command_count": 0,
                    "failed_count": 0,
                    "acknowledged": None,
                    "error": None,
                    "frame_meta": frame_meta,
                }

                if self._remote_hands is not None or self._remote_face is not None:
                    if (
                        self._remote_mp_handle is None
                        or self._remote_mp_handle.hands is not self._remote_hands
                        or self._remote_mp_handle.face is not self._remote_face
                    ):
                        if self._remote_mp_handle is not None:
                            self._remote_mp_handle.request_close()
                        self._remote_mp_handle = _RemoteMediaPipeHandle(
                            self._remote_hands,
                            self._remote_face,
                        )
                elif self._remote_mp_handle is None and hasattr(mp, "solutions"):
                    hands_obj = mp.solutions.hands.Hands(max_num_hands=1, model_complexity=0)
                    face_obj = mp.solutions.face_mesh.FaceMesh(max_num_faces=1, refine_landmarks=True)
                    self._remote_hands = hands_obj
                    self._remote_face = face_obj
                    self._remote_mp_handle = _RemoteMediaPipeHandle(hands_obj, face_obj)
                handle = self._remote_mp_handle
                if handle is not None and not handle.try_acquire():
                    handle = None
            except Exception:
                self._remote_pending_frames = max(0, self._remote_pending_frames - 1)
                raise

        self._frame_cmd_ctx.current = frame_cmd
        try:
            if handle is not None:
                obs = self._process_cv_frame(
                    img,
                    handle,
                    is_flipped=False,
                    raw_mirrored=False,
                    apply_flip=bool(frame_mirrored),
                    source="remote",
                    rotation=frame_rotation,
                    apply_rotation=bool(apply_rotation),
                    frame_meta=frame_meta,
                )
            else:
                obs = {"present": False}
            if obs.get("stale") or not self._is_frame_valid(frame_meta):
                obs["device_command"] = {
                    "session_id": session_id,
                    "epoch": frame_meta[2],
                    "frame_seq": frame_seq,
                    "attempted": False,
                    "command_count": 0,
                    "failed_count": 0,
                    "acknowledged": None,
                    "error": "frame_stale",
                }
            else:
                obs["device_command"] = {
                    "session_id": session_id,
                    "epoch": frame_meta[2],
                    "frame_seq": frame_seq,
                    "attempted": bool(frame_cmd["attempted"]),
                    "command_count": int(frame_cmd["command_count"]),
                    "failed_count": int(frame_cmd["failed_count"]),
                    "acknowledged": frame_cmd["acknowledged"] if frame_cmd["attempted"] else None,
                    "error": frame_cmd["error"] if frame_cmd["attempted"] else None,
                }
            return obs
        except Exception as exc:
            with self._state_lock:
                if self._is_frame_valid(frame_meta):
                    self.error = f"远程视觉推理异常: {exc}"
            raise
        finally:
            self._frame_cmd_ctx.current = prev_ctx
            if handle is not None:
                handle.release()
            if acquired_slot:
                with self._state_lock:
                    self._remote_pending_frames = max(0, self._remote_pending_frames - 1)

    def _retire_capture(self, error=None):
        # A live OS thread can already be closing its models. Invalidate it
        # before cleanup and never invalidate a replacement or a phone stream.
        with self._state_lock:
            if self.thread is not threading.current_thread() or self.source != "camera":
                return
            if self.started:
                self.started = False
                self._camera_generation += 1
            if error is not None:
                self.error = str(error)

    @contextmanager
    def _capture_lifetime(self):
        try:
            yield
        finally:
            self._retire_capture()

    def _capture(self, camera=None, admit=None):
        cap = None
        published = admit is None
        try:
            import cv2
            import mediapipe as mp
            import sys

            if camera is None:
                camera = self.camera
            # Use DirectShow on Windows to avoid MSMF capture failures
            if sys.platform == "win32":
                cap = cv2.VideoCapture(camera, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    cap.release()
                    cap = cv2.VideoCapture(camera)
            else:
                cap = cv2.VideoCapture(camera)

            if not cap.isOpened():
                raise RuntimeError("Cannot open selected camera")
            with mp.solutions.hands.Hands(
                max_num_hands=1, model_complexity=0
            ) as hands, mp.solutions.face_mesh.FaceMesh(
                max_num_faces=1, refine_landmarks=True
            ) as face, self._capture_lifetime():
                first_frame = None
                if admit is not None:
                    ok, first_frame = cap.read()
                    if not ok or first_frame is None:
                        raise RuntimeError("Cannot read first camera frame")
                    if not admit():
                        return
                    published = True
                while not self.stop_event.is_set():
                    with self._state_lock:
                        if not self.started or self.source != "camera" or self.stop_event.is_set():
                            break
                        meta = ("camera", self.active_session_id, self.session_epoch)
                    if first_frame is not None:
                        image, first_frame = first_frame, None
                    else:
                        ok, image = cap.read()
                        if not ok:
                            raise RuntimeError("Camera stream ended")
                    self._process_cv_frame(
                        image,
                        hands,
                        face,
                        is_flipped=False,
                        raw_mirrored=False,
                        apply_flip=True,
                        source="camera",
                        rotation=0,
                        frame_meta=meta,
                    )
                    self.stop_event.wait(0.04)
        except Exception as exc:
            if not published:
                raise
            self._retire_capture(exc)
        finally:
            if published:
                self._retire_capture()
            try:
                if cap is not None:
                    cap.release()
            finally:
                if published and self.thread is threading.current_thread():
                    self._record_face(None)
                    with self.frame_lock:
                        self.latest_jpeg = None

    def process(self, observation, now=None, frame_meta=None, profile=None):
        with self._state_lock:
            if not self._is_frame_valid(frame_meta):
                return
            if frame_meta is None and self.started:
                frame_meta = (self.source, self.active_session_id, self.session_epoch)
            self.observed_at = time.time()
            now = time.monotonic() if now is None else now
            self.last_observation = dict(observation)
            # Capture settings can change while the next frame is in inference.
            self._observation_profile = profile or self.current_calibration_profile()
            present = observation.get("present", False)
            if present:
                self.last_seen = now
            smiling = present and bool(observation.get("smiling"))
            strained = present and observation.get("frustration", 0) > 0.7
            self.smile_since = (
                (now if self.smile_since is None else self.smile_since) if smiling else None
            )
            self.strain_since = (
                (now if self.strain_since is None else self.strain_since) if strained else None
            )
        if not self._is_frame_valid(frame_meta):
            return
        # Context does not switch a user-selected display mode.
        self.controller.pet_context(
            datetime.now().hour,
            observation.get("gaze_x", 0.5) * 2 - 1,
            present or now - self.last_seen < 15,
            bool(observation.get("tired", False)),
        )
        readback = self._readback
        if readback and now >= readback[1]:
            self.reconcile_mode(readback[0], now, readback[2])
        if not self.automatic_enabled or not self.arbiter.allows_automatic() or not self._is_frame_valid(frame_meta):
            return
        hand = observation.get("hand", {})
        from wifi_gateway import get_wifi_gateway

        mode = getattr(self.controller, "mode", None)
        if mode is None:
            mode = get_wifi_gateway().last_mode
        if self.mode in ("fingertip", "sandbox"):
            desired = 26 if self.mode == "fingertip" else 27
            if mode != desired:
                # Starting a session already acquired its display. A later
                # board reply may reflect a manual choice on a second client.
                # Keep that choice until an explicit takeover, including when
                # the timer ends. Unknown telemetry must never trigger a write.
                if frame_meta is not None:
                    with self._state_lock:
                        if self._is_frame_valid(frame_meta) and type(mode) is int and 0 <= mode <= 32:
                            self.automatic_enabled = False
                    return
                # An injected observation can run without opening a camera.
                if (getattr(self.controller, "port", None) != "SIMULATION"
                        or not self._automatic_mode(desired, frame_meta, now)):
                    return
            if not self._is_frame_valid(frame_meta):
                return
            if self.mode == "fingertip":
                self._record_device_command(
                    self.controller.track(
                        hand.get("x", 0.5), hand.get("y", 0.5), bool(hand), 1 if hand else 0
                    )
                )
            else:
                self._record_device_command(
                    self.controller.hand(
                        hand.get("x", 0.5),
                        hand.get("y", 0.5),
                        hand.get("z", 0),
                        hand.get("pinch", False),
                        bool(hand),
                    )
                )
        elif self.mode in ("gaze_game", "gesture_game") and mode in (19, 21,32):
            if not self._is_frame_valid(frame_meta):
                return
            game_mode=mode
            if mode==32:
                from arcade_runner import get_arcade_session
                gid=get_arcade_session(self.controller).status.get('game_id')
                if gid not in (33,41):return
                game_mode=19 if gid==33 else 21
            x = observation.get("gaze_x", 0.5) if self.mode == "gaze_game" else hand.get("x", 0.5)
            y = observation.get("gaze_y", 0.5) if self.mode == "gaze_game" else hand.get("y", 0.5)
            valid = (
                present and observation.get("calibrated", False)
                if self.mode == "gaze_game"
                else bool(hand)
            )
            direction = (
                (
                    "left"
                    if x < 0.3
                    else "right" if x > 0.7 else "up" if y < 0.3 else "down" if y > 0.7 else None
                )
                if valid
                else None
            )
            if not valid:
                direction = None
            with self._state_lock:
                if not self._is_frame_valid(frame_meta):
                    return
                changed = direction != self.pending_direction
                if changed:
                    self.pending_direction = direction
                    self.direction_since = now
                send_input = direction and now - self.direction_since > 0.2 and now - self.last_input > 0.3
                if send_input:
                    reaction = min(10000, (now - self.last_input) * 1000) if self.last_input else 1000
                    self.last_input = now
            if changed and direction is None and mode == 32 and self._is_frame_valid(frame_meta):
                try:
                    from arcade_runner import get_arcade_session
                    get_arcade_session(self.controller).input_state(0, 0)
                except Exception:
                    pass
            if send_input:
                game_success = bool(
                    observation.get(
                        "game_success",
                        observation.get("success", observation.get("frustration", 0) <= 0.6),
                    )
                )
                if not self._is_frame_valid(frame_meta):
                    return
                self.controller.performance(
                    reaction, observation.get("frustration", 0), game_success
                )
                if not self._is_frame_valid(frame_meta):
                    return
                if game_mode == 19:
                    dx, dy = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}[
                        direction
                    ]
                    self._record_device_command(self.controller.snake_move(dx, dy))
                else:
                    self._record_device_command(
                        self.controller.tetris_action(
                            {"left": "left", "right": "right", "up": "rot", "down": "drop"}[direction]
                        )
                    )
        elif self.mode == "pet":
            if not self._is_frame_valid(frame_meta):
                return
            if now - self.last_seen > 15 and mode == 17:
                self._automatic_mode(31, frame_meta, now)
            elif present and mode == 31:
                with self._state_lock:
                    if (not self._is_frame_valid(frame_meta) or self.previous_auto_mode != 17
                            or now < self._next_restore or self._restore_attempts >= 3):
                        return
                    self._restore_attempts += 1
                    self._next_restore = now + 1.0
                self._automatic_mode(17, frame_meta, now)
            if (
                (observation.get("tired")
                or (self.strain_since is not None and now - self.strain_since > 2))
                and mode == 17
                and now - self.last_greet > 120
            ):
                self.last_greet = now
                self._automatic_mode(31, frame_meta, now)
                if self.voice and self._is_frame_valid(frame_meta):
                    self.voice.speak("休息一下眼睛吧。\n少し目を休めてね。", block=False)
            elif (
                mode == 17
                and self.smile_since is not None
                and now - self.smile_since > 1
                and now - self.last_celebration > 20
            ):
                if self._record_device_command(self.controller.send_json({"cmd": "celebrate"})):
                    self.last_celebration = now
        elif self.mode == "identity" and observation.get("identity") and now - self.last_greet > 15:
            self.last_greet = now
            if self.voice and self._is_frame_valid(frame_meta):
                self.voice.speak(
                    f"欢迎回来，{observation['identity']}。\nおかえりなさい。", block=False
                )

    def enroll(self, name):
        with self._state_lock, self.face_lock:
            age = (
                time.monotonic() - self.face_sample_at
                if self.face_sample_at is not None else None
            )
            if (
                not self.started or not self.last_observation.get("present", False)
                or self.face_session != (self.active_session_id, self.session_epoch)
                or self.last_face is None or age is None or not 0 <= age <= 1.0
            ):
                raise ValueError("No current face to enroll; a sample within 1 second is required")
            if self.identity is None:
                from identity_store import IdentityStore

                self.identity = IdentityStore()
            return self.identity.enroll(name, self.last_face.copy())

    def status(self):
        with self._state_lock:
            age = time.time() - self.observed_at if self.observed_at else None
            context = self._calibration_context()
            cal_ok, cal_reason = self._check_calibration_compatibility(context["profile"])
            return dict(
                running=self.started,
                awaiting_first_frame=self.source == "remote" and self._first_frame_timer is not None,
                source=self.source,
                session_id=self.active_session_id,
                mode=self.mode,
                automatic_enabled=self.automatic_enabled,
                error=self.error,
                age_seconds=age,
                fresh=bool(self.started and age is not None and age < 3),
                observation=self.last_observation,
                calibration_context=context,
                calibration_frame_current=self._observation_profile == context["profile"],
                calibration_valid=cal_ok,
                calibration_profile=getattr(self.features.gaze, "profile", None),
                calibration_invalidated_reason=cal_reason,
                device_command_attempted=self.last_device_command_attempted,
                device_command_acknowledged=self.last_device_command_acknowledged,
                device_error=self.last_device_error,
            )
