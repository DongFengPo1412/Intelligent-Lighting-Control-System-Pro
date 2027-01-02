"""
LightController: acknowledged Wi-Fi control and USB/optional Wi-Fi PCM audio.
Simulation substitutes the controller without opening any devices.
"""

import os
import sys
import time
import json
import threading
from typing import Optional, Dict, Any, Callable
import serial
import serial.tools.list_ports
from pro_control import ProControlMixin, DIRECT_MODES, integer
from turn_scope import command_cancelled


class ArcadeSelectionChanged(RuntimeError):
    """A newer selection or exit superseded this mode request."""


def _display_command(controller, payload, send):
    """Order acknowledged display changes with the music player's final restore."""
    music = getattr(controller, "_music_player", None)
    if command_cancelled():
        return False
    if music is None or not isinstance(payload, dict):
        return send()
    cmd = str(payload.get("cmd", "")).lower()
    changes_mode = (
        cmd in ("mode", "countdown", "pet", "kurisu")
        or (cmd in ("canvas", "pixel", "canvas_chunk") and payload.get("auto_mode") is True)
        or (cmd == "arcade" and payload.get("action") == "select")
    )
    if not changes_mode:
        return send()
    with music.display_lock:
        if command_cancelled():
            return False
        reply = send()
        if reply is True or (isinstance(reply, dict) and reply.get("status") == "ok"):
            mode = payload.get("val", payload.get("mode")) if cmd == "mode" else None
            if music.running and mode in (15, 30):
                music.visual_fluid = mode == 30
                music.display_owner = music.cancel
            else:
                music.display_owner = None
        return reply


def _manual_display(controller, mode, send):
    """Suspend stale vision frames before dispatch, then reconcile on failure."""
    arbiter = getattr(controller, "_arbiter", None)
    hub = getattr(controller, "_vision_hub", None)
    if not hub:
        if command_cancelled():
            return False
        if arbiter:
            arbiter.claim_user()
        return False if command_cancelled() else send()
    # Serialize the intent and its dispatch with automatic display writes.
    # Never hold the vision state lock during board I/O.
    with hub.display_lock:
        if command_cancelled():
            return False
        restore = hub.pet_restore_state() if mode != 31 else None
        if command_cancelled():
            return False
        if arbiter:
            arbiter.claim_user()
        epoch = hub.manual_mode(mode)
        accepted = False
        try:
            if command_cancelled():
                return False
            reply = send()
            accepted = reply is True or (isinstance(reply, dict) and reply.get("status") == "ok")
            return reply
        finally:
            if not accepted:
                hub.reconcile_mode(epoch, restore=restore)


class _PendingSpeech:
    """Bind unsent speech to the music attempt that preceded its synthesis."""

    def __init__(self, player, turn):
        self.player = player
        self.attempt = player.cancel
        self.turn = turn
        self.started = False

    def is_set(self):
        if self.turn is not None and self.turn.is_set():
            return True
        # Do not take player.operations here. A stop can own that lock while
        # waiting for the PCM producer, and a retry can clear stop_pending.
        return not self.started and (
            self.player.stop_pending or self.player.running or self.player.cancel is not self.attempt
        )

    def record_sent(self, size):
        if size:
            # A later song must wait for an admitted utterance to drain. The
            # original turn and transport cancellation signals still apply.
            self.started = True


class LightController(ProControlMixin):
    def __init__(self, port: Optional[str] = None, baudrate: int = 115200, timeout: float = 0.5):
        self.baudrate = baudrate
        self.timeout = timeout
        self.port = port or self.auto_detect_port()
        self.ser: Optional[serial.Serial] = None
        self._lock = threading.RLock()
        self._rx_thread: Optional[threading.Thread] = None
        self._running = True
        self._mic_enabled = False
        self.on_mic_data: Optional[Callable[[bytes], None]] = None
        self.on_status_data: Optional[Callable[[Dict[str, Any]], None]] = None
        self._chime_pcm: bytes = self._load_mid_sound('popup') or self._create_chime_pcm()
        self._ready_pcm: bytes = self._load_mid_sound('success')
        # Normal operation is wireless even with USB power attached. USB audio
        # remains an explicit diagnostic choice; never silently fall back to it.
        self.audio_transport = os.environ.get('KURISU_AUDIO_TRANSPORT', 'wifi').strip().lower()
        if self.audio_transport not in ('wifi', 'usb'):
            raise ValueError('KURISU_AUDIO_TRANSPORT must be wifi or usb')
        self._network_audio = None
        self.playback_cancel = threading.Event()
        self.playback_started_at = None
        self._boot_ceremony_lock = threading.Lock()
        self._ready_sound_boot_id = None
        self.ready_sound_status = 'not_attempted'
        self.ready_sound_error = None

        if self.audio_transport == 'wifi':
            self.is_connected = False
        else:
            self.connect()
            self._start_reader()

    @property
    def audio_connected(self):
        if self.audio_transport == 'wifi':
            return bool(self._network_audio and self._network_audio.connected)
        return self.is_connected

    def connect_audio(self):
        if self.audio_transport != 'wifi':return self.is_connected
        if self._network_audio is None:
            from network_audio import WiFiPcmClient
            self._network_audio = WiFiPcmClient(self)
        return self._network_audio.connect()

    def _start_reader(self):
        """启动后台串口数据解复用接收线程 (区分麦克风二进制帧与普通文本/JSON)"""
        if self._rx_thread and self._rx_thread.is_alive():
            return
        self._rx_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._rx_thread.start()

    def _reader_loop(self):
        buf = bytearray()
        while self._running:
            if not self.is_connected or not self.ser or not self.ser.is_open:
                time.sleep(0.1)
                continue
            try:
                raw = self.ser.read(self.ser.in_waiting or 1)
                if not raw:
                    continue
                buf.extend(raw)

                # 解析缓冲区：搜索 0x55 0xAA 二进制音频帧
                while len(buf) > 0:
                    # 查找 0x55 0xAA
                    idx_sync = -1
                    for i in range(len(buf) - 1):
                        if buf[i] == 0x55 and buf[i+1] == 0xAA:
                            idx_sync = i
                            break
                    
                    if idx_sync == -1:
                        # 没有音频同步字，作为普通文本行解析
                        if b'\n' in buf:
                            newline_pos = buf.index(b'\n')
                            line_bytes = buf[:newline_pos].strip()
                            buf = buf[newline_pos+1:]
                            if line_bytes:
                                try:
                                    text = line_bytes.decode('utf-8', errors='ignore')
                                    if text.startswith('{'):
                                        data = json.loads(text)
                                        if self.on_status_data:
                                            self.on_status_data(data)
                                    else:
                                        print(f"[ESP32-S3 Log]: {text}")
                                except Exception:
                                    pass
                        else:
                            # 限制文本缓冲区大小
                            if len(buf) > 512:
                                buf = buf[-128:]
                        break
                    else:
                        # 在同步字之前有普通文本
                        if idx_sync > 0:
                            line_bytes = buf[:idx_sync].strip()
                            buf = buf[idx_sync:]
                            if b'\n' in line_bytes:
                                try:
                                    text = line_bytes.decode('utf-8', errors='ignore')
                                    print(f"[ESP32-S3 Log]: {text}")
                                except Exception:
                                    pass

                        # 检查帧头完整度 0x55 0xAA len_hi len_lo
                        if len(buf) < 4:
                            break
                        payload_len = (buf[2] << 8) | buf[3]
                        if len(buf) < 4 + payload_len:
                            # 帧未收全，等待后续字节
                            break
                        
                        # 完整麦克风音频帧就绪
                        pcm_payload = bytes(buf[4:4 + payload_len])
                        buf = buf[4 + payload_len:]
                        if self.on_mic_data:
                            self.on_mic_data(pcm_payload)
            except Exception as e:
                time.sleep(0.05)

    def auto_detect_port(self) -> str:
        """自动搜寻 ESP32-S3 JTAG 端口 (VID:PID = 303A:1001) 或回退至 COM9"""
        ports = list(serial.tools.list_ports.comports())
        for p in ports:
            if p.vid == 0x303A and p.pid == 0x1001:
                return p.device
            if "JTAG" in p.description or "ESP32" in p.description:
                return p.device
        # 默认回退到已经验证成功的 COM9
        return "COM9"

    def connect(self) -> bool:
        """建立串口物理连接 (用于物理供电与底层声学流，交互控制恒定使用 WiFi)"""
        with self._lock:
            try:
                if self.ser:
                    try:
                        self.ser.close()
                    except Exception:
                        pass
                    self.ser = None
                ser = serial.Serial()
                ser.port = self.port
                ser.baudrate = self.baudrate
                ser.timeout = self.timeout
                ser.dtr = False
                ser.rts = False
                ser.open()
                self.ser = ser
                time.sleep(0.15) # 等待 DTR/RTS 稳定
                self.is_connected = True
                print(f"[LightController] 识别到 ESP32-S3 USB 接口: {self.port} (核心交互控制强制通过 WiFi 通信)")
                return True
            except Exception as e:
                self.is_connected = False
                print("[LightController] 识别为外部独立电源供电模式 (核心交互控制强制通过 WiFi 通信)")
                return False

    def send_raw(self, line: str) -> bool:
        """
        发送单行控制指令 (核心规范: 恒定必须使用 WiFi 通信)
        不论是 USB 接在电脑上还是外部单独供电，所有光场与交互控制指令均强制使用 WiFi (UDP 8888) 发送与执行！
        """
        line_clean = line.strip()
        if not line_clean:
            return False

        from wifi_gateway import get_wifi_gateway
        return get_wifi_gateway().send_command(line_clean)

    @property
    def control_connected(self) -> bool:
        from wifi_gateway import get_wifi_gateway
        return get_wifi_gateway().is_online()

    def wait_for_control(self, timeout: float = 8.0) -> bool:
        from wifi_gateway import get_wifi_gateway
        gateway = get_wifi_gateway()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if gateway.send_command('{"cmd":"status"}', timeout=0.8, retries=1):
                return True
            time.sleep(0.1)
        return False

    def send_json(self, payload: Dict[str, Any]) -> bool:
        """发送标准 cJSON 指令包"""
        line = json.dumps(payload, separators=(',', ':'))
        return _display_command(self, payload, lambda: self.send_raw(line))

    def command_result(self, payload):
        from wifi_gateway import get_wifi_gateway
        line = json.dumps(payload, separators=(',', ':'))
        return _display_command(self, payload, lambda: get_wifi_gateway().request(line))

    def _music_stop_pending(self):
        if getattr(getattr(self, '_music_player', None), 'stop_pending', False):
            self.last_audio_error = '设备未确认音乐停止'
            return True
        return False

    def _playback_token(self, cancelled):
        player = getattr(self, '_music_player', None)
        if player is None or cancelled is player.cancel or isinstance(cancelled, _PendingSpeech):
            return cancelled
        return _PendingSpeech(player, cancelled)

    def play_audio_stream(self, chunks, chunk_samples=512, cancelled=None):
        """Keep one WiFi playback session across incremental speech segments."""
        cancelled = self._playback_token(cancelled)
        if self._music_stop_pending() or (cancelled is not None and cancelled.is_set()):
            return False
        if self.audio_transport != 'wifi':
            return self.play_audio_pcm(b''.join(chunks), chunk_samples, cancelled=cancelled)
        if not self.connect_audio():
            return False
        options = {'cancelled': cancelled} if cancelled is not None else {}
        ok = self._network_audio.play_stream(chunks, chunk_samples, **options)
        self.last_audio_error = self._network_audio.last_error if not ok else None
        return ok

    def play_audio_pcm(self, pcm_data: bytes, chunk_samples: int = 512, cancelled=None) -> bool:
        """
        向板载 MAX98357A 扬声器下行直推 16kHz 16-bit 单声道 PCM 音频流
        协议格式: [0xAA, 0x55, len_hi, len_lo, <pcm payload>]
        内置基于绝对单调时钟的防溢流控算法：
        - 始终维持 120ms 的 DMA 硬件安全蓄水深度 (Pre-roll Jitter Buffer)
        - 杜绝传统相对 sleep 累计时钟漂移，从数学与通信链路上彻底杜绝溢出丢包与欠载断流
        """
        cancelled = self._playback_token(cancelled)
        if not pcm_data or self._music_stop_pending():
            return False
        if len(pcm_data) % 2:
            raise ValueError('PCM16 payload must contain complete samples')
        if cancelled is not None and cancelled.is_set():return False
        if getattr(self, 'audio_transport', 'usb') == 'wifi':
            if not self.connect_audio():return False
            options = {'cancelled': cancelled} if cancelled is not None else {}
            ok = self._network_audio.play(pcm_data, chunk_samples, **options)
            self.last_audio_error = self._network_audio.last_error if not ok else None
            return ok
        self.last_audio_error = None
            
        chunk_bytes = chunk_samples * 2 # 16-bit = 2 bytes/sample
        total_len = len(pcm_data)
        offset = 0

        # 启用 Windows 1ms 高精度多媒体计时器
        has_winmm = False
        try:
            if sys.platform == 'win32':
                import ctypes
                ctypes.windll.winmm.timeBeginPeriod(1)
                has_winmm = True
        except Exception:
            pass

        with self._lock:
            if not self.is_connected or not self.ser:
                if not self.connect():
                    if has_winmm:
                        ctypes.windll.winmm.timeEndPeriod(1)
                    return False

            restore_mic = self._mic_enabled
            muted = False
            try:
                if cancelled is not None and cancelled.is_set():
                    return False
                self.playback_cancel.clear()
                # 硬件级静音：下发关闭麦克风推流指令，杜绝扬声器自激啸叫与回声循环
                if not self.enable_mic(False):
                    return False
                muted = True
                time.sleep(0.04)
                from network_audio import audio_baseline, audio_counters, audio_delta
                before_audio = audio_baseline(
                    self,
                    lambda: self.playback_cancel.is_set() or (cancelled is not None and cancelled.is_set()),
                )
                if before_audio is None:
                    self.last_audio_error = 'audio_baseline_unavailable'
                    return False

                # 设定 120ms 的前置安全蓄水深度，无论多长音频均严控水位不溢出、不欠载
                target_lead_sec = 0.120
                record_sent = getattr(cancelled, "record_sent", None)
                if record_sent is not None:
                    record_sent(0)
                start_clock = time.perf_counter()
                self.playback_started_at = time.monotonic()

                while offset < total_len:
                    if self.playback_cancel.is_set() or (cancelled is not None and cancelled.is_set()):
                        self.send_json({'cmd':'audio_abort'})
                        self.last_audio_error='playback_cancelled'
                        return False
                    part = pcm_data[offset : offset + chunk_bytes]
                    part_len = len(part)
                    header = bytearray([0xAA, 0x55, (part_len >> 8) & 0xFF, part_len & 0xFF])
                    written = self.ser.write(header + part)
                    if record_sent is not None:
                        if written != len(header) + part_len:
                            return False
                        record_sent(part_len)
                    offset += part_len

                    # 16000 采样/秒 * 2 字节/采样 = 32000 字节/秒
                    sent_audio_duration = offset / 32000.0
                    target_time = start_clock + (sent_audio_duration - target_lead_sec)
                    now = time.perf_counter()
                    sleep_time = target_time - now

                    if sleep_time > 0.002: # 超过 2ms 精度则休眠节流，严防 USB RX 缓冲溢出丢包
                        time.sleep(sleep_time)

                self.ser.flush()
                # 确保在退出前让板载 DMA 将最后的尾音完整播完，避免后续指令过早切入造成尾音破损或杂音
                total_duration = total_len / 32000.0
                rem_play = (start_clock + total_duration) - time.perf_counter()
                if rem_play > 0:
                    time.sleep(rem_play)
                
                # 物理消音缓冲：等待 350ms 让空气回声与声学余震彻底消散
                time.sleep(0.35)

                # Sending bytes is not playback confirmation. Check board counters.
                deadline = time.monotonic() + 2.2
                while True:
                    if self.playback_cancel.is_set() or (cancelled is not None and cancelled.is_set()):
                        self.last_audio_error = 'playback_cancelled'
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.last_audio_error = 'audio_status_timeout'
                        return False
                    status = self.command_result({'cmd': 'status'})
                    if self.playback_cancel.is_set() or (cancelled is not None and cancelled.is_set()):
                        self.last_audio_error = 'playback_cancelled'
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.last_audio_error = 'audio_status_timeout'
                        return False
                    if status.get('error') != 'telemetry_busy':
                        break
                    self.playback_cancel.wait(min(0.05, remaining))
                after_audio = audio_counters(status)
                if after_audio is None:
                    self.last_audio_error = 'audio_counters_invalid' if status.get('status') == 'ok' else 'audio_status_timeout'
                    return False
                expected = total_len // 2
                delta = audio_delta(before_audio, after_audio)
                ok = (delta['audio_rx'] == expected
                      and delta['audio_played'] == expected and not delta['audio_dropped'] and not delta['audio_errors'])
                if not ok:
                    self.last_audio_error = {'expected_samples': expected, **delta}
                    print(f'[板端音频未完整确认]: {self.last_audio_error}')
                return ok
            except Exception as e:
                print(f"[LightController] 音频推流异常: {e}")
                return False
            finally:
                # Preserve the listener's pause ownership: playback must not
                # re-enable capture while the model callback is still running.
                if muted and restore_mic:
                    self.enable_mic(True)
                if has_winmm:
                    try:
                        ctypes.windll.winmm.timeEndPeriod(1)
                    except Exception:
                        pass

    @staticmethod
    def _create_chime_pcm(sample_rate: int = 16000) -> bytes:
        """生成清脆灵动的配对/唤醒双音阶上扬提示音 (880Hz -> 1320Hz)"""
        try:
            import numpy as np
            t1 = np.linspace(0, 0.08, int(sample_rate * 0.08), False)
            t2 = np.linspace(0, 0.12, int(sample_rate * 0.12), False)
            s1 = np.sin(2 * np.pi * 880 * t1) * 0.45
            s2 = np.sin(2 * np.pi * 1320 * t2) * 0.55
            env1 = np.sin(np.linspace(0, np.pi, len(s1)))**0.5
            env2 = np.sin(np.linspace(0, np.pi, len(s2)))**0.5
            audio = np.concatenate([s1 * env1, s2 * env2])
            return (audio * 32767).astype(np.int16).tobytes()
        except Exception:
            return b""

    @staticmethod
    def _load_mid_sound(name):
        """Decoded Mid/XiaoZhi notifications, retaining source level and timing."""
        import wave
        from pathlib import Path
        path = Path(__file__).parent / 'assets' / 'audio' / f'mid_{name}.wav'
        try:
            with wave.open(str(path), 'rb') as sound:
                if (sound.getnchannels(), sound.getsampwidth(), sound.getframerate()) != (1, 2, 16000):
                    raise ValueError('notification must be mono PCM16/16000Hz')
                pcm = sound.readframes(sound.getnframes())
                if not pcm or len(pcm) > 64000 or len(pcm) % 2:
                    raise ValueError('notification must be nonempty and at most 2 seconds')
                return pcm
        except (OSError, ValueError, wave.Error) as exc:
            print(f'[提示音资源不可用] {name}: {exc}')
            return b''

    def play_beep(self) -> bool:
        """Play Mid's wake popup over paired PCM, retaining the diagnostic fallback."""
        if self._music_stop_pending():
            return False
        if hasattr(self, '_chime_pcm') and self._chime_pcm:
            return self.play_audio_pcm(self._chime_pcm)
        return self.send_json({"cmd": "beep"})

    def set_volume(self, volume: int) -> bool:
        """设置 ESP32-S3 板载扬声器音量 (0-100，默认 70，采用平方律动态调校)"""
        print(f"[LightController] 设置板载扬声器音量: {volume}%")
        return self.send_json({"cmd": "volume", "val": integer(volume,0,100)})

    def set_board_led(self, mode: str = "green") -> bool:
        """
        控制 ESP32-S3 核心板载独立 RGB 指示灯 (GPIO 48):
        - "pairing" / "breathe": 中阶蓝灯500ms明灭 (模式 1，兼容旧名称)
        - "speaking": 翠绿色常亮 (模式 2: 正在播报语音)
        - "thinking" / "active": 青蓝微呼吸律动 (模式 3: 思考中/大模型运算)
        - "listening": 微光暗红 (模式 4: 唤醒后等待问题)
        - "hearing": 鲜亮红光 (模式 5: 检测到用户说话 VAD 激活)
        - "connected" / "blue": 中阶蓝色常亮 (模式 6: 连接语音通道)
        - "initializing": 中阶绿色500ms明灭 (本地语音初始化)
        - "off": 熄灭 (联网待机、等待唤醒词)
        """
        print(f"[LightController] 设置板载指示灯 (GPIO 48): {mode}")
        ok = self.send_json({"cmd": "board_led", "mode": mode})
        if ok:self._last_board_led_mode = mode
        return ok

    def run_boot_ceremony(self, async_mode: bool = False):
        """Confirm paired control/audio, play ready sound, then await wake.

        The voice startup owner calls this only after models and capture workers
        are prepared. It does not configure Wi-Fi or change the matrix/volume.
        """
        def _ceremony_locked():
            if not self.wait_for_control(3.0):
                print("[配对失败] 未收到 Wi-Fi 回执")
                return False
            if not self.connect_audio():
                print('[语音启动失败] 板载音频未连接，不播放就绪提示音')
                return False
            boot_id = getattr(getattr(self, '_network_audio', None), 'boot_id', None)
            if getattr(self, 'audio_transport', None) == 'wifi' and not boot_id:
                self.ready_sound_error = '缺少设备开机标识，未播放就绪提示音'
                return False
            if boot_id and boot_id == getattr(self, '_ready_sound_boot_id', None):
                print('[就绪提示] 本次开机已尝试播放，不因重连或重复调用再次播放')
                return getattr(self, 'ready_sound_status', None) == 'confirmed'
            if not self.set_board_led("connected"):
                return False
            ready_pcm = getattr(self, '_ready_pcm', b'')
            # Claim BEFORE sending: an uncertain ACK must not replay an audible
            # one-shot event. Only a new board boot can re-arm this announcement.
            self._ready_sound_boot_id = boot_id
            self.ready_sound_status = 'attempted'
            self.ready_sound_error = None
            try:
                played = self.play_audio_pcm(ready_pcm) if ready_pcm else self.play_beep()
            except Exception as exc:
                played = False
                self.ready_sound_error = str(exc)
            if not played:
                self.ready_sound_status = 'unconfirmed'
                self.ready_sound_error = self.ready_sound_error or '就绪提示音播放未获确认；本次开机不自动重播'
                print("[语音启动失败] 就绪提示音播放未获确认")
                return False
            self.ready_sound_status = 'confirmed'
            waiting_question = getattr(getattr(self, '_voice_listener', None), 'is_awake', False)
            return self.set_board_led('listening' if waiting_question else 'off')

        lock = getattr(self, '_boot_ceremony_lock', None)
        if lock is None:
            lock = self._boot_ceremony_lock = threading.Lock()
        def _ceremony():
            with lock:
                return _ceremony_locked()

        if async_mode:
            thread = threading.Thread(target=_ceremony, daemon=True)
            thread.start()
            return thread
        return _ceremony()

    # ==========================
    # 核心具身光场交互 API
    # ==========================

    def countdown(self, seconds: int) -> bool:
        """启动物理沙漏倒计时 (秒)"""
        print(f"[具身指令] 启动物理沙漏倒计时: {seconds} 秒")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise ValueError("Countdown seconds must be an integer")
        if not 1 <= seconds <= 86400:
            raise ValueError("Countdown must be between 1 and 86400 seconds")
        return _manual_display(self, 25, lambda: self.send_json({"cmd": "countdown", "seconds": seconds}))

    def stop_countdown(self) -> bool:
        """停止倒计时"""
        print(f"[具身指令] 停止物理倒计时")
        return self.send_json({"cmd": "stop_countdown"})

    def enable_mic(self, enable: bool = True) -> bool:
        """开启或挂起 ESP32-S3 板载 INMP441 麦克风硬件音频采集回传"""
        print(f"[具身指令] 板载麦克风数据流: {'开启' if enable else '挂起'}")
        if enable and getattr(self,'audio_transport','usb')=='wifi' and not self.connect_audio():return False
        ok = self.send_json({"cmd": "mic", "enable": bool(enable)})
        if ok:
            self._mic_enabled = bool(enable)
        return ok

    def start_arcade(self, target: Any) -> Dict[str, Any]:
        """Launch a registered arcade cartridge via unified ArcadeSession."""
        from arcade_catalog import resolve_arcade_game
        resolved = resolve_arcade_game(target)
        if not resolved:
            return {
                "status": "error",
                "error": "unknown_game",
                "message": f"未知的街机游戏: {target}",
            }
        gid, name = resolved
        from arcade_runner import get_arcade_session
        session = get_arcade_session(self)
        if hasattr(session, 'select_game') and hasattr(session, 'start'):
            sel_res = session.select_game(gid)
            if sel_res.get("status") != "ok":
                return sel_res
            # Chat/mode and Web requests can interleave after selection, even
            # for the same game. Verify this receipt under the start lock.
            selected = sel_res.get("game_status") or {}
            if selected.get("game_id") != gid:
                return {"status": "error", "error": "cartridge_mismatch"}
            start_res = session.start(expected_game=selected)
            if start_res.get("status") != "ok":
                return start_res

            if start_res.get("simulated"):
                sim_status = start_res.get("game_status") or {}
                confirmed_gid = sim_status.get("game_id", 0)
                confirmed_state = sim_status.get("state", -1)
                if not confirmed_gid:
                    return {
                        "status": "error",
                        "error": "missing_game_id",
                        "message": "模拟会话缺少游戏 ID 确认",
                    }
                if confirmed_gid != gid:
                    return {
                        "status": "error",
                        "error": "cartridge_mismatch",
                        "message": f"卡带 ID ({confirmed_gid}) 与目标 ({gid}) 不一致",
                    }
                if confirmed_state != 1:
                    return {
                        "status": "error",
                        "error": "not_running",
                        "message": f"游戏状态未处于运行中 (state: {confirmed_state})",
                    }
                return {
                    "status": "ok",
                    "game_id": gid,
                    "game_name": name,
                    "source": "simulator",
                    "simulated": True,
                    "message": f"已成功启动 #{gid:03d} {name}",
                }

            # Hardware mode: verify fresh start ACK from board; reject cached selection
            hw_reply = start_res.get("hardware_reply") or {}
            arc_data = hw_reply.get("arcade") or {}
            if not arc_data or "game_id" not in arc_data or "state" not in arc_data:
                if hasattr(session, "read_status"):
                    st_res = session.read_status()
                    if st_res.get("status") == "ok":
                        hw_st = st_res.get("hardware_reply") or {}
                        arc_data = hw_st.get("arcade") or {}

            confirmed_gid = arc_data.get("game_id", 0) if isinstance(arc_data, dict) else 0
            confirmed_state = arc_data.get("state") if isinstance(arc_data, dict) else None

            if not confirmed_gid:
                return {
                    "status": "error",
                    "error": "missing_game_id",
                    "message": "板端启动回执缺少游戏 ID 确认",
                }
            if confirmed_gid != gid:
                return {
                    "status": "error",
                    "error": "cartridge_mismatch",
                    "message": f"板端确认卡带 ID ({confirmed_gid}) 与目标 ({gid}) 不一致",
                }
            if confirmed_state != 1:  # 1 is STATE_PLAYING
                return {
                    "status": "error",
                    "error": "not_running",
                    "message": f"板端游戏状态未处于运行中 (state: {confirmed_state})",
                }

            return {
                "status": "ok",
                "game_id": gid,
                "game_name": name,
                "source": start_res.get("source", "esp32_hardware"),
                "simulated": False,
                "message": f"已成功启动 #{gid:03d} {name}",
            }
        elif hasattr(session, 'legacy_control'):
            res = _manual_display(self, 32, lambda: session.legacy_control(gid, 'start'))
            if res is False:
                return {"status": "error", "error": "turn_cancelled"}
            if res.get('status') == 'ok':
                return {
                    "status": "ok",
                    "game_id": gid,
                    "game_name": name,
                    "message": f"已成功启动 #{gid:03d} {name}",
                }
            return res
        return {"status": "error", "error": "unsupported_session"}

    def set_mode(self, mode_num: int) -> bool:
        """Select a direct mode (0..31 except 18/25); countdown requires seconds."""
        print(f"[具身指令] 设置模式编号: {mode_num}")
        if isinstance(mode_num, bool) or not isinstance(mode_num, int):
            raise ValueError("Mode must be an integer")
        if mode_num not in DIRECT_MODES:
            raise ValueError("Invalid display mode")
        if mode_num in (19,21):
            res = self.start_arcade(33 if mode_num==19 else 41)
            if res.get("error") == "stale_arcade":
                raise ArcadeSelectionChanged("stale_arcade")
            return res.get('status') == 'ok'
        return _manual_display(self, mode_num, lambda: self.send_json({"cmd": "mode", "val": mode_num}))

    def snake_move(self, dx: int, dy: int) -> bool:
        """贪吃蛇方向输入 (dx: -1, 0, 1; dy: -1, 0, 1)"""
        integer(dx,-1,1);integer(dy,-1,1)
        if abs(dx)+abs(dy)!=1:raise ValueError('Snake direction must be one cardinal step')
        from arcade_runner import get_arcade_session
        key={(-1,0):'left',(1,0):'right',(0,-1):'up',(0,1):'down'}[(dx,dy)]
        return get_arcade_session(self).legacy_control(33,'pulse',key).get('status')=='ok'

    def tetris_action(self, action: str) -> bool:
        """俄罗斯方块动作控制 (left, right, rot, drop)"""
        if action not in ('left','right','rot','drop'):raise ValueError('Invalid Tetris action')
        from arcade_runner import get_arcade_session
        return get_arcade_session(self).legacy_control(41,'pulse',{'rot':'up','drop':'b'}.get(action,action)).get('status')=='ok'

    def set_theme(self, theme: str) -> bool:
        """设置视觉主题 (支持英文别名、数字编号、以及语义意象词汇)"""
        theme_str = theme.lower().strip()
        if theme_str in {"countdown", "timer", "hourglass", "sand"}:
            raise ValueError("Countdown requires seconds; use countdown(seconds)")
        
        # 如果直接是数字，直接切换编号
        if theme_str.isdigit():
            return self.set_mode(int(theme_str))

        theme_map = {
            "fire": "fire",
            "flame": "fire",
            "matrix": "matrix",
            "code": "matrix",
            "rainbow": "rainbow",
            "aurora": "aurora",
            "meteor": "meteor",
            "stars": "stars",
            "star": "stars",
            "ripple": "ripple",
            "smile": "smile",
            "cry": "cry",
            "neutral": "neutral",
            "dynamic": "dynamic",
            "face": "dynamic",
            "emoji": "dynamic",
            "kurisu": "kurisu",
            "pet": "kurisu",
            "off": "off",
            "red": "mode 1",
            "blue": "mode 2",
            "green": "mode 3",
            "cycle": "cycle",
            "palette": "cycle",
            "rain": "rain",
            "raindrop": "rain",
            "ocean": "mode 10",
            "sea": "mode 10",
            "feedback": "mode 16",
            "ai": "mode 16",
            "lantern": "mode 23",
            "snake": "mode 19",
            "tetris": "mode 21",
            "spectrum": "mode 15",
        }
        cmd = theme_map.get(theme_str)
        if cmd is None:
            raise ValueError(f"Unknown theme: {theme}")
        print(f"[具身指令] 切换光场特效主题: {cmd}")
        aliases={'fire':23,'matrix':24,'rainbow':4,'aurora':5,'meteor':6,'stars':7,'ripple':10,
                 'smile':11,'cry':12,'neutral':13,'dynamic':14,'kurisu':17,'off':0,'cycle':8,'rain':9}
        return self.set_mode(int(cmd[5:]) if cmd.startswith('mode ') else aliases[cmd])

    def set_brightness(self, val: int) -> bool:
        """调整全局亮度 (1-255，推荐 10-30 以维持 3.3V 单端总线安全)"""
        integer(val,0,60)
        print(f"[具身指令] 设置亮度: {val}")
        return self.send_json({"cmd": "brightness", "val": val})

    def trigger_steins_gate(self) -> bool:
        """
        触发《命运石之门》世界线变动率彩蛋:
        板端数字滚动后锁定 1.048596%；这是作品彩蛋，不是测量值。
        """
        print("[具身指令] ★★★ 触发世界线变动率 1.048596% (Steins;Gate) ★★★")
        return self.set_mode(28)

    def close(self):
        if self._network_audio:self._network_audio.close()
        self._running = False
        with self._lock:
            if self.ser and self.ser.is_open:
                self.ser.close()
                self.is_connected = False
                print("[LightController] 串口已释放")

# 单例导出
_controller_instance: Optional[LightController] = None
_controller_lock = threading.Lock()


def get_light_controller(*, simulate: Optional[bool] = None) -> LightController:
    """Services request a fresh owner. Helpers share the current instance."""
    global _controller_instance
    with _controller_lock:
        if _controller_instance is not None:
            if simulate is not None:
                raise RuntimeError("Close the active controller before starting another service")
            return _controller_instance
        if simulate or os.environ.get('KURISU_SIMULATE') == '1':
            from simulator import SimulatedController
            _controller_instance = SimulatedController()
        else:
            _controller_instance = LightController()
        return _controller_instance


def is_active_controller(controller: LightController) -> bool:
    """Check ownership without constructing a replacement during cleanup."""
    with _controller_lock:
        return controller is not None and _controller_instance is controller


def release_light_controller(controller: LightController) -> None:
    """Forget only the instance whose owner completed shutdown."""
    global _controller_instance
    with _controller_lock:
        if _controller_instance is controller:
            _controller_instance = None
