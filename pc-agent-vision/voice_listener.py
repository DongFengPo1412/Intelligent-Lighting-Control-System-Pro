"""Board microphone capture, VAD segmentation and acoustic-gated wake state.
Standby audio must pass an independent keyword model before unprompted Whisper.
Awake commands use domain-biased ASR and complete before capture resumes.
"""

import os
import sys
import torch
import re
import time
import queue
import threading
from contextlib import nullcontext
import collections
import json
import wave
from typing import Optional, Callable, Tuple
import numpy as np
import webrtcvad
from faster_whisper.vad import get_speech_timestamps

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

from light_controller import get_light_controller
from conversation_session import ConversationSession

# 配置代理兜底
if not os.environ.get("HTTP_PROXY") and not os.environ.get("http_proxy"):
    os.environ["HTTP_PROXY"] = "http://127.0.0.1:7890"
    os.environ["HTTPS_PROXY"] = "http://127.0.0.1:7890"

class _AcknowledgedWake(bytes):
    """Only this queued utterance already received the duplex greeting."""


class VoiceListener:
    INCOMPLETE_PREFIXES = {"我想看", "想看", "要看", "我要看", "帮我开", "帮我换", "换成", "改成", "把灯", "切换到", "显示", "展示"}
    _active_turn_id = 0
    _turn_in_flight = False
    _web_interrupt = None

    def __init__(self, callback: Optional[Callable[[str], None]] = None):
        self.callback = callback

        self.is_listening = False
        self.is_paused = False
        self._pcm_queue: queue.Queue = queue.Queue(maxsize=400)
        self._utterance_queue: queue.Queue = queue.Queue(maxsize=3)
        self._is_processing = False
        self._current_led_mode = "listening"

        self._process_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        self._work_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self.stop_pending = False
        self.stop_pending_threads: List[str] = []
        self.last_start_error = None
        self.ready_callback = None
        self._pending_prefix = ""
        self._speech_active = False

        # 会话代次与硬件收尾管理 (防止旧会话异步收尾线程干扰新会话)
        self._session_generation = 0
        self._teardown_thread: Optional[threading.Thread] = None

        # 看门狗受控自愈控制 (重试上限、指数退避、持续健康防抖与失败熔断)
        self._heal_attempts = 0
        self._max_heal_retries = 3
        self._heal_backoff = 1.0
        self._last_heal_time = 0.0
        self._healthy_since = 0.0
        self._heal_stable_duration = 5.0  # 核心线程需持续健康 5.0 秒以上方可完全复位自愈计数
        self._heal_circuit_broken = False
        self.heal_status = "ok"

        # 唤醒状态机 (True 表示已唤醒，正在等待具体指令)
        self.is_awake = False
        self.session = ConversationSession(os.environ.get('KURISU_CONTINUOUS', '1') != '0')
        self.duplex = (
            os.environ.get('KURISU_BARGE_IN') == '1'
            and os.environ.get('KURISU_AUDIO_TRANSPORT', 'wifi').strip().lower() == 'wifi'
        )
        self._barge_audio = bytearray()
        self._barge_last = 0.
        self._barge_thread = None
        self._barge_pending = None
        self._barge_woke = False
        self.turn_cancelled = None
        self._active_turn_id = 0
        self._turn_in_flight = False
        self._wake_ack_active = False
        self._music_monitor = False
        self._music_capture = None
        self._music_suspended = False
        self.music_wake_ready = False
        self.last_awake_time = 0.0
        # Match an ongoing conversation rather than demanding a wake word
        # between ordinary questions. Still expire safely after real inactivity.
        self.awake_timeout = float(os.environ.get('KURISU_CONVERSATION_IDLE_SECONDS', '60'))
        if not 10 <= self.awake_timeout <= 300:
            raise ValueError('KURISU_CONVERSATION_IDLE_SECONDS must be 10..300')

        # 硬件控制器引用
        self.controller = get_light_controller()
        if self.duplex:
            from echo_cancellation import EchoCanceller
            self.controller.echo_canceller = EchoCanceller(delay_samples=int(os.environ.get('KURISU_ECHO_DELAY_MS','120'))*16)
        self.has_board_audio = False
        self._last_board_frame_time = 0.0
        self._last_pcm_recovery = 0.0
        self.pcm_recoveries = 0
        self._capture_boot_id = None
        self.last_capture_error = None
        self._resume_warmup_frames = 0

        # WebRTC VAD mode follows Mid's mode 0; accuracy still needs listening tests.
        self._configure_vad()

        self.wake_detector = None
        try:
            from wake_detector import WakeDetector, DEFAULT_KWS_THRESHOLD
            kws_thresh = float(os.environ.get('KURISU_KWS_THRESHOLD', str(DEFAULT_KWS_THRESHOLD)))
            self.wake_detector = WakeDetector(threshold=kws_thresh, score=1.5)
            print(f'[VoiceListener] 独立声学唤醒检测已就绪：助手 / 红莉栖 / 克里斯 / 克里斯蒂娜 / 牧濑红莉栖；阈值 {kws_thresh:.2f} (score=1.5)')
        except Exception as error:
            print(f'[VoiceListener] 声学唤醒未就绪，关闭自动唤醒，保留网页控制：{error}')

        # 初始化本地 faster-whisper 极速离线 ASR 模型 (base 模型：高精度音节辨别，NVIDIA RTX CUDA 加速)
        self.whisper_model = None
        self.wake_reply_pcm = None
        self.wake_reply_pcms = {}
        self.last_wake_error = None
        self.wake_attempts = 0
        self.last_wake_probe = None
        self._wake_diagnostic_saved = 0
        self.asr_backend = os.environ.get('KURISU_ASR_BACKEND', 'whisper').strip().lower()
        if self.asr_backend == 'sensevoice':
            from local_asr import SenseVoiceASR
            self.whisper_model = SenseVoiceASR(os.environ.get('KURISU_SENSEVOICE_DIR'))
            print('[VoiceListener] 本地SenseVoice中文识别已就绪（CPU；未更换角色声线）')
            return
        if self.asr_backend != 'whisper':
            raise ValueError('KURISU_ASR_BACKEND must be whisper or sensevoice')
        torch_lib = os.path.join(os.path.dirname(torch.__file__), 'lib')
        if os.path.exists(torch_lib):
            if hasattr(os, 'add_dll_directory'):
                try:
                    os.add_dll_directory(torch_lib)
                except Exception:
                    pass
            if 'PATH' in os.environ and torch_lib not in os.environ['PATH']:
                os.environ['PATH'] = torch_lib + os.pathsep + os.environ['PATH']

        asr_device = os.environ.get('KURISU_ASR_DEVICE', 'auto').strip().lower()
        if asr_device not in ('auto', 'cpu'):
            raise ValueError('KURISU_ASR_DEVICE must be auto or cpu')
        try:
            if asr_device != 'cpu' and torch.cuda.is_available():
                from faster_whisper import WhisperModel
                print("[VoiceListener] 正在载入本地 Whisper-Base 离线极速 ASR (NVIDIA RTX CUDA fp16)...")
                cuda_model = WhisperModel("base", device="cuda", compute_type="float16", local_files_only=True)
                # Verify CTranslate2 CUDA runtime (e.g. cublas64_12.dll) eagerly at startup.
                cuda_model.encode(np.zeros((80, 3000), dtype=np.float32))
                self.whisper_model = cuda_model
                print("[VoiceListener] >>> 本地离线 Whisper-Base ASR 已就绪 (GPU CUDA 加速) <<<")
            else:
                raise RuntimeError("CPU explicitly selected" if asr_device == 'cpu' else "CUDA not available")
        except Exception as e:
            print(f"[VoiceListener] Whisper 使用 CPU int8 引擎 ({e})...")
            from faster_whisper import WhisperModel
            try:
                self.whisper_model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)
            except Exception:
                self.whisper_model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=4)
            print("[VoiceListener] >>> 本地离线 Whisper-Base ASR CPU int8 就绪 <<<")

    def _configure_vad(self):
        # Mid AfeAudioProcessor selects VAD_MODE_0. Keep Pro's independent
        # acoustic wake gate and endpoint/preroll safeguards.
        self.vad_mode = int(os.environ.get('KURISU_VAD_MODE', '0'))
        if self.vad_mode not in range(4):
            raise ValueError('KURISU_VAD_MODE must be 0..3')
        self.vad = webrtcvad.Vad(self.vad_mode)

    def _speech_energy_thresholds(self, ambient_energy):
        # Keep the documented ratio baseline while hardware room floors are enforced in _process_loop.
        if self.is_awake:
            return max(300.0, ambient_energy * 1.8), max(200.0, ambient_energy * 1.3)
        return max(240.0, ambient_energy * 1.6), max(160.0, ambient_energy * 1.2)

    def _update_board_led(self, mode: str):
        """板载指示灯状态去重发送 (严格只在状态跳变时发送单条指令，杜绝频繁冲击)"""
        # In listener code, active means waiting for the user's next sentence.
        # Firmware's historical active alias means thinking, so use listening.
        if mode == 'active':
            mode = 'listening'
        elif mode in ('listening', 'hearing') and not self.is_awake:
            mode = 'off'  # Mid Idle: do not flash the VAD light before wake.
        actual = getattr(self.controller, '_last_board_led_mode', self._current_led_mode)
        if self._current_led_mode != mode or actual != mode:
            try:
                if self.controller.set_board_led(mode) is not False:
                    self._current_led_mode = mode
            except Exception:
                pass

    _HONG_LI_QI_PAT = (
        r'(?:[红洪宏鸿虹孔空哄][莉利丽立力历厉礼里理栗粒绿一][栖期漆七7柒欺妻戚凄溪希西昔惜夕析悉基机鸡姬击激迹奇骑旗棋企起气器区曲屈趋躯驱崎琪琦祺麒祈齐喜洗系细戏席袭]?'
        r'|[莉利丽立力][栖期漆七7柒欺妻戚凄溪希西基机鸡区曲崎琪])'
    )
    _MU_LAI_PAT = r'(?:[牧木目沐慕暮穆莫默母姆没未][濑赖籁来莱兰揽懒奈耐乃泪累类在代带塞瑟拉辣]|牧濑)'
    _KE_LI_SI_PAT = r'[克科可喀刻客][里莉丽立力理礼栗][斯丝思司撕私师诗施狮]'
    _DI_NA_PAT = r'[蒂缔第帝地弟递缇提题啼体替踢汀听厅亭停挺丁盯钉顶定][娜那呐拿哪呢呐拉啦男南难楠]'
    _ZHU_SHOU_PAT = r'(?:住手|筑手|祝手|著手|驻守|助守)'

    @classmethod
    def _has_wake_homophone_prefix(cls, text):
        pattern = (
            r'^(?:你好[，, ]*)?(?:'
            + cls._MU_LAI_PAT + cls._HONG_LI_QI_PAT + r'|'
            + cls._HONG_LI_QI_PAT + r'|'
            + r'[红洪宏鸿虹孔空哄][莉利丽立力历厉礼里理栗粒][^，,。.!！?？\s]{0,2}(?=[，,。.!！?？\s]*$)|'
            + cls._KE_LI_SI_PAT + cls._DI_NA_PAT + r'|'
            + cls._KE_LI_SI_PAT + r'[蒂缔第帝地弟递缇提题啼体替踢汀听厅亭停挺丁盯钉顶定][^，,。.!！?？\s]{0,2}(?=[，,。.!！?？\s]*$)|'
            + cls._KE_LI_SI_PAT + r'|'
            + cls._ZHU_SHOU_PAT + r')'
        )
        return bool(re.match(pattern, text or ''))

    @classmethod
    def _normalize_acoustic_name(cls, text, keyword):
        text = text.translate(str.maketrans({'紅':'红', '瀨':'濑', '棲':'栖'}))
        if not keyword:
            return text
        rules = {
            '助手': [(cls._ZHU_SHOU_PAT, '助手')],
            '红莉栖': [
                (cls._MU_LAI_PAT + cls._HONG_LI_QI_PAT, '牧濑红莉栖'),
                (cls._HONG_LI_QI_PAT, '红莉栖'),
                (r'[红洪宏鸿虹孔空哄][莉利丽立力历厉礼里理栗粒][^，,。.!！?？\s]{0,2}(?=[，,。.!！?？\s]*$)', '红莉栖'),
            ],
            '牧濑红莉栖': [
                (r'(?:' + cls._MU_LAI_PAT + r'|[^，,。.!！?？\s]{1,2})' + cls._HONG_LI_QI_PAT, '牧濑红莉栖'),
                (r'[^，,。.!！?？\s]{1,2}[红洪宏鸿虹孔空哄][莉利丽立力历厉礼里理栗粒][^，,。.!！?？\s]{0,2}(?=[，,。.!！?？\s]*$)', '牧濑红莉栖'),
                (cls._HONG_LI_QI_PAT, '牧濑红莉栖'),
            ],
            '克里斯': [
                (cls._KE_LI_SI_PAT + cls._DI_NA_PAT, '克里斯蒂娜'),
                (cls._KE_LI_SI_PAT + r'[蒂缔第帝地弟递缇提题啼体替踢汀听厅亭停挺丁盯钉顶定][^，,。.!！?？\s]{0,2}(?=[，,。.!！?？\s]*$)', '克里斯蒂娜'),
                (cls._KE_LI_SI_PAT, '克里斯'),
            ],
            '克里斯蒂娜': [
                (cls._KE_LI_SI_PAT + cls._DI_NA_PAT, '克里斯蒂娜'),
                (cls._KE_LI_SI_PAT + r'[蒂缔第帝地弟递缇提题啼体替踢汀听厅亭停挺丁盯钉顶定][^，,。.!！?？\s]{0,2}(?=[，,。.!！?？\s]*$)', '克里斯蒂娜'),
                (cls._KE_LI_SI_PAT, '克里斯蒂娜'),
            ],
        }
        for pat, target in rules.get(keyword, ()):
            new_text, count = re.subn(
                r'^(你好[，, ]*)?(?:' + pat + r'(?:[，, ]*' + pat + r')*)',
                lambda m: (m.group(1) or '') + target,
                text,
                count=1,
            )
            if count:
                return new_text
        return text

    def _probe_wake(self, pcm, phase='standby'):
        """Report the acoustic gate even on rejection; recording is opt-in/bounded.

        Rejected speech is never sent to ASR or the agent as a wake fallback.
        At most five local diagnostic utterances can be retained per process.
        """
        started = time.monotonic()
        error = None
        try:
            keyword = self.wake_detector.detect(pcm)
        except Exception as exc:
            keyword = ''
            error = f'{type(exc).__name__}: {exc}'
            self.last_wake_error = f'声学检测失败: {error}'
        samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
        self.wake_attempts = getattr(self, 'wake_attempts', 0) + 1
        probe = dict(attempt=self.wake_attempts, phase=phase, keyword=keyword,
                     duration_seconds=round(len(pcm)/32000, 3),
                     rms=round(float(np.sqrt(np.mean(samples**2))), 1) if samples.size else 0,
                     clipped_fraction=round(float(np.mean(np.abs(samples)>=32767)), 6) if samples.size else 0,
                     detection_ms=round((time.monotonic()-started)*1000, 1))
        if error:probe['error'] = error
        self.last_wake_probe = probe
        if phase == 'standby' or keyword:
            print('[声学唤醒检测] ' + json.dumps(probe, ensure_ascii=False))
        try:
            limit = max(0, min(5, int(os.environ.get('KURISU_WAKE_DIAGNOSTIC_SAMPLES', '0'))))
            arm_file = os.environ.get('KURISU_WAKE_DIAGNOSTIC_ARM_FILE')
            if arm_file:
                from pathlib import Path
                if not Path(arm_file).is_file():limit = 0
            saved = getattr(self, '_wake_diagnostic_saved', 0)
            if phase == 'standby' and saved < limit and 0 < len(pcm) <= 160000:
                from pro_paths import cache_dir
                from pathlib import Path
                diagnostic_root = os.environ.get('KURISU_WAKE_DIAGNOSTIC_DIR')
                folder = ((Path(diagnostic_root) if diagnostic_root else cache_dir() / 'voice-diagnostics')
                          / f'wake-probe-{os.getpid()}')
                folder.mkdir(parents=True, exist_ok=True)
                name = f'attempt-{saved+1:02d}'
                with wave.open(str(folder / (name+'.wav')), 'wb') as recording:
                    recording.setnchannels(1);recording.setsampwidth(2);recording.setframerate(16000)
                    recording.writeframes(pcm)
                (folder / (name+'.json')).write_text(json.dumps(probe,ensure_ascii=False),encoding='utf-8')
                self._wake_diagnostic_saved = saved + 1
                print(f'[本地唤醒诊断] 已保存{saved+1}/{limit}段: {folder/name}；不上传、不作为唤醒证据')
        except (OSError, ValueError) as exc:
            print(f'[唤醒诊断保存失败] {exc}')
        return keyword

    def _check_wake_word(self, text: str) -> Tuple[bool, str]:
        # Exact configured names at the beginning; never substrings or homophones.
        match = re.match(r'^(?:你好[，, ]*)?(牧濑红莉栖|克里斯蒂娜|红莉栖|克里斯|助手)(?:[，,。！!？?\s]*\1)*(?:[，,。！!？?\s]*)', text.strip())
        if not match:
            return False, ''
        # A trailing question mark distinguishes e.g. 下一首？ from a skip request.
        remaining = text.strip()[match.end():].rstrip('，,。！! ')
        # Words discussing an assistant are not direct address.
        if remaining.startswith(('是什么', '的', '这个词', '这两个字', '不是', '怎么写', '什么意思')):
            return False, ''
        return True, remaining

    def _acknowledge_wake(self, keyword=None):
        """Short chime and a prepared character greeting, then resume capture."""
        self._wake_ack_active = True
        self.pause()
        self.last_wake_error = None
        try:
            prepared = getattr(self, 'wake_reply_pcms', {})
            pcm = prepared.get(keyword) or getattr(self, 'wake_reply_pcm', None)
            limit = 261760 if keyword in prepared else 128000  # 4s + .18s + 4s
            if pcm and (len(pcm) % 2 or len(pcm) > limit):
                raise ValueError('唤醒应答必须为16kHz PCM16；单语不超过4秒，双语不超过8.18秒')
            self._update_board_led('speaking')
            chime = getattr(self.controller, '_chime_pcm', None)
            if pcm and chime and hasattr(self.controller, 'play_audio_stream'):
                # One utterance avoids two independent counter checks and the
                # extra end-of-playback pause between chime and greeting.
                if self.controller.play_audio_stream(iter([chime, bytes(2560), pcm])) is False:
                    raise RuntimeError(f'唤醒提示与短应答未完整播放: {getattr(self.controller,"last_audio_error",None)}')
            elif pcm:
                if self.controller.play_beep() is False:
                    raise RuntimeError('唤醒提示音未获播放确认')
                if self.controller.play_audio_pcm(pcm) is False:
                    raise RuntimeError('唤醒短应答未获播放确认')
            else:
                if self.controller.play_beep() is False:
                    raise RuntimeError('唤醒提示音未获播放确认')
                self.last_wake_error = '角色唤醒短应答尚未准备；仅播放提示音'
        except Exception as exc:
            self.last_wake_error = str(exc)
            print(f'[唤醒应答异常]: {exc}')
        finally:
            self.resume()
            self._barge_audio.clear()
            self._barge_last = time.monotonic()
            self._wake_ack_active = False
            self.last_awake_time = time.time()
            self._update_board_led('active')
            print('[语音状态] listening: 唤醒应答结束，等待下一句话')

    def _capture_identity(self):
        audio = getattr(self.controller, "_network_audio", None)
        return self._session_generation, getattr(audio, "closed", None)

    def _enable_capture(self):
        # Track the acknowledgement only. Leave retry and capture policy to callers.
        identity = self._capture_identity()
        self._confirmed_capture = None
        confirmed = self.controller.enable_mic(True)
        if confirmed is True and identity == self._capture_identity():
            self._confirmed_capture = identity
        return confirmed

    def wake_available(self):
        """A wake detector being loaded does not imply live microphone capture."""
        player = getattr(self.controller, "_music_player", None)
        if getattr(player, "running", False):
            return self.music_wake_active()
        return bool(self.is_listening and not self.is_paused and not self._stop_event.is_set()
                    and not getattr(self, "_starting_capture", False)
                    and self.wake_detector is not None and self.whisper_model is not None
                    and getattr(self.controller, "_voice_listener", None) is self
                    and getattr(self, "_confirmed_capture", None) == self._capture_identity()
                    and self.controller._mic_enabled and self.controller.audio_connected
                    and self.is_healthy())

    def music_wake_active(self):
        """Only the capture session and connection that acknowledged this attempt."""
        owner = getattr(self, "_music_capture", None)
        if not owner or not self._music_monitor or not self.is_listening or self._stop_event.is_set():
            return False
        player, attempt, generation, connection = owner
        audio = getattr(self.controller, "_network_audio", None)
        return (self.controller._voice_listener is self
                and self.controller._music_player is player and player.running
                and player.cancel is attempt and not attempt.is_set()
                and self._session_generation == generation
                and self.controller._mic_enabled and self.controller.audio_connected
                and getattr(audio, "closed", None) is connection)

    def _interrupt_enabled(self):
        # General speech interruption must never override the music opt-out.
        music = getattr(self.controller, '_music_player', None)
        if getattr(music, 'running', False) or getattr(self, '_music_suspended', False):
            if getattr(self, "_music_capture", None):
                return self.music_wake_active()
            return self._music_monitor
        return self.duplex or self._music_monitor

    def _on_board_pcm(self, pcm_bytes: bytes):
        """来自 ESP32-S3 板载 INMP441 麦克风的原始 16kHz PCM 帧回调"""
        if not self.is_listening or getattr(self, '_starting_capture', False):
            # Startup can confirm a real incoming PCM frame without exposing
            # ready-sound echo or pre-ready speech to wake/command processing.
            event = getattr(self, '_startup_pcm_event', None)
            if getattr(self, '_starting_capture', False) and event is not None and pcm_bytes and len(pcm_bytes) % 2 == 0:
                self.has_board_audio = True
                self._last_board_frame_time = time.time()
                event.set()
            return
        audio = getattr(self.controller, '_network_audio', None)
        # Never make standby/ordinary listening depend on experimental AEC.
        # It is needed only while the physical speaker is actually playing.
        if ((self.duplex or getattr(self, '_music_monitor', False))
                and getattr(audio, 'playback_active', False)):
            pcm_bytes=self.controller.echo_canceller.process(pcm_bytes)
        if self.is_paused:
            if self._interrupt_enabled() and not getattr(self, '_wake_ack_active', False):
                self._barge_audio.extend(pcm_bytes)
                self._barge_audio=self._barge_audio[-64000:]
                if len(self._barge_audio)>=16000 and time.monotonic()-self._barge_last>.3 and not(self._barge_thread and self._barge_thread.is_alive()):
                    self._barge_last=time.monotonic()
                    self._barge_thread=threading.Thread(target=self._check_barge,args=(bytes(self._barge_audio),),daemon=True)
                    self._barge_thread.start()
            return
        self.has_board_audio = True
        self._last_board_frame_time = time.time()
        self.last_capture_error = None
        try:
            self._pcm_queue.put_nowait(pcm_bytes)
        except queue.Full:
            pass

    def pause(self, timeout: Optional[float] = None, drain_only: bool = False):
        """暂停收音并排空队列 (受代次校验与硬件收尾管理保护)"""
        self.is_paused = True
        self._speech_active = False

        # 1. 清空所有待处理音频缓冲与队列 (内存操作，极快且绝不阻塞)
        while not self._pcm_queue.empty():
            try:
                self._pcm_queue.get_nowait()
            except queue.Empty:
                break
        while not self._utterance_queue.empty():
            try:
                self._utterance_queue.get_nowait()
            except queue.Empty:
                break

        if drain_only:
            return

        # 2. 硬件级关闭麦克风：受当前会话代次保护，杜绝无归属守护线程
        cur_gen = self._session_generation
        if not self.duplex and hasattr(self.controller, 'enable_mic'):
            try:
                if cur_gen == self._session_generation:
                    self.controller.enable_mic(False)
            except Exception:
                pass

    def resume(self):
        """恢复收音 (播报完毕后重新开启麦克风监听)"""
        if not self.is_listening:
            return
        resume_turn = self._active_turn_id
        generation = self._session_generation
        player = getattr(self.controller, '_music_player', None)
        if not (player and player.running):
            time.sleep(0.25)  # Let room echo decay without blocking music startup.
        player = getattr(self.controller, '_music_player', None)
        with getattr(player, 'capture_lock', nullcontext()):
            if (not self.is_listening or self._stop_event.is_set() or generation != self._session_generation
                    or resume_turn != self._active_turn_id):
                return
            if player and player.running:
                self._music_suspended = True
                self.is_paused = True
                self.is_awake = False
                attempt = getattr(player, "cancel", None)
                self._music_monitor = self.controller._music_wake_active = False
                self._music_capture = None
                audio = getattr(self.controller, "_network_audio", None)
                connection = getattr(audio, "closed", None)
                try:
                    confirmed = self.controller.enable_mic(self.music_wake_ready)
                except (OSError, RuntimeError):
                    return
                if (not self.music_wake_ready or confirmed is False
                        or generation != self._session_generation or resume_turn != self._active_turn_id
                        or not self.is_listening or self._stop_event.is_set()
                        or player is not getattr(self.controller, "_music_player", None)
                        or not player.running or attempt is not getattr(player, "cancel", None)):
                    return
                # Older capture adapters have no attempt or acknowledgement.
                # Their local monitor flag must never advertise device readiness.
                if attempt is None:
                    self._music_monitor = True
                    return
                if (confirmed is not True or attempt.is_set()
                        or getattr(self.controller, "_voice_listener", None) is not self
                        or audio is not getattr(self.controller, "_network_audio", None)
                        or connection is not getattr(audio, "closed", None)):
                    return
                self._music_capture = (player, attempt, generation, connection)
                self._music_monitor = True
                self.controller._music_wake_active = self.music_wake_active()
                return
            self._resume_capture()

    def _resume_capture(self):
        echo = getattr(self.controller, 'echo_canceller', None)
        if echo is not None and hasattr(echo, 'reset'):
            echo.reset()
        while not self._pcm_queue.empty():
            try:
                self._pcm_queue.get_nowait()
            except queue.Empty:
                break
        while not self._utterance_queue.empty():
            try:
                self._utterance_queue.get_nowait()
            except queue.Empty:
                break
        self._resume_warmup_frames = 18 # 恢复后前 18 帧 (540ms) 仅用于校准底噪，防止扬声器残留尾音拖高门限或误触发
        try:
            self._enable_capture()
        except Exception:
            pass
        self.is_paused = False

    def prepare_music(self):
        self.music_wake_ready = (os.environ.get('KURISU_MUSIC_WAKE', '1') != '0'
            and self.controller.audio_transport == 'wifi'
            and self.wake_detector is not None and self.whisper_model is not None)
        self._music_capture = None
        self._music_monitor = self.controller._music_wake_active = False
        self._barge_audio.clear()
        if self.music_wake_ready:
            from echo_cancellation import EchoCanceller
            self.controller.echo_canceller = EchoCanceller(
                delay_samples=int(os.environ.get('KURISU_ECHO_DELAY_MS', '120')) * 16)

    def finish_music(self):
        lock = getattr(self, '_work_lock', None)
        if lock is not None:
            with lock:
                return self._finish_music_locked()
        return self._finish_music_locked()

    def _finish_music_locked(self):
        self._music_capture = None
        self._music_monitor = self._music_suspended = False
        woke, pending = self._barge_woke, self._barge_pending
        keyword = getattr(self, '_barge_keyword', None)
        self._barge_woke = False
        self._barge_pending = None
        self._barge_keyword = None
        self._barge_audio.clear()
        self.is_awake = woke
        self.last_awake_time = time.time()
        if woke and not pending:
            self._acknowledge_wake(keyword)
            return
        self.resume()
        if pending:
            try:self._utterance_queue.put_nowait(pending)
            except queue.Full:pass
        self._update_board_led('active' if woke else 'listening')

    def _worker_loop(self):
        """专属单任务 ASR 消费线程：保证先进先出且不堆积，杜绝延迟积压"""
        # The owner opens this gate on success, rollback or cancellation.
        self._ready_event.wait()
        if self._stop_event.is_set() or not self.is_listening:
            return
        while self.is_listening and not self._stop_event.is_set():
            try:
                pcm_bytes = self._utterance_queue.get(timeout=0.2)
            except queue.Empty:
                if self._stop_event.is_set():
                    break
                continue

            if self.is_paused:
                continue

            self._is_processing = True
            try:
                self._process_utterance(pcm_bytes)
            finally:
                self._is_processing = False

    def _asr_prompt(self):
        # In standby, provide wake-word spelling hints after acoustic KWS hit;
        # once awake, provide Simplified Chinese game/song vocabulary without wake words or "结束对话"
        # so Whisper outputs Simplified Chinese and accurate song/game names without wake hallucinations.
        if not getattr(self, 'is_awake', False):
            prompt = "助手，红莉栖，牧濑红莉栖，克里斯，克里斯蒂娜。"
        else:
            prompt = "简体中文：贪吃蛇，俄罗斯方块，超级马里奥，打砖块，吃豆人，微光纪元，米津玄师，Lemon，周杰伦，发如雪，青花瓷，七里香。"
        controller = getattr(self, 'controller', None)
        player = getattr(controller, '_music_player', None)
        music_active = bool(getattr(player, 'running', False) or
                            getattr(self, '_music_monitor', False))
        library = getattr(self, 'controller', None) and getattr(controller, '_music_library', None)
        if music_active and library and getattr(library, 'speech_hints', None):
            hints = library.speech_hints()
            if hints:
                prompt += "常见歌手与歌曲：" + hints[:120] + "。"
        return prompt

    def _process_utterance(self, pcm_bytes: bytes):
        """同步且单线程处理一段完整用户语音，严格遵循唤醒词与指令状态机"""
        with self._work_lock:
            try:
                acoustic_keyword = ''
                if not self.is_awake:
                    detector = getattr(self, 'wake_detector', None)
                    if detector is None:
                        self._update_board_led('listening')
                        return
                    acoustic_keyword = self._probe_wake(pcm_bytes)
                    if not acoustic_keyword:
                        self._update_board_led('listening')
                        return
                    print(f'[声学唤醒候选]: {acoustic_keyword}')
                text = ""
                if self.whisper_model is not None:
                    try:
                        raw_float = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                        raw_rms = float(np.sqrt(np.mean(raw_float ** 2))) if len(raw_float) else 0.0
                        if len(raw_float) >= 480:
                            n_f = len(raw_float) // 480
                            frame_rms_arr = np.sqrt(np.mean(raw_float[:n_f * 480].reshape(n_f, 480) ** 2, axis=1))
                            p90_rms = float(np.percentile(frame_rms_arr, 90))
                        else:
                            p90_rms = raw_rms
                        audio_np = raw_float.copy()
                        peak = float(np.max(np.abs(audio_np))) if len(audio_np) else 0
                        if peak > 1e-5:
                            audio_np *= min(8.0, .75 / peak)

                        t_asr_start = time.perf_counter()
                        # 注入唤醒词先验（仅待命期）或音乐词条先验，避免已唤醒期幻觉出唤醒词或固定指令
                        prompt = self._asr_prompt() or None
                        segments, info = self.whisper_model.transcribe(
                            audio_np,
                            language="zh",
                            beam_size=5,
                            temperature=0.0,
                            # This runs only after an independent acoustic wake
                            # hit (or in an already awake session). Proper-name
                            # hints help Whisper spell the character's name.
                            initial_prompt=prompt,
                            hotwords=(
                                '米津玄师 Lemon 周杰伦 发如雪 青花瓷 七里香 贪吃蛇 超级马里奥 俄罗斯方块 微光纪元'
                                if self.is_awake else None
                            ),
                            without_timestamps=True,
                            condition_on_previous_text=False,
                            vad_filter=False, # 关键：由外部 WebRTC VAD 精准切分，严禁内部二次截断破坏音节！
                        )

                        # 如果非语音概率极高 (>0.85)，才判定为环境底噪并静默丢弃
                        if hasattr(info, 'no_speech_prob') and info.no_speech_prob > 0.85:
                            if not self.is_awake:
                                self._update_board_led("listening")
                            return

                        parts = []
                        scores = []
                        no_speech_probs = []
                        for s in segments:
                            nsp = float(getattr(s, 'no_speech_prob', 0.0) or 0.0)
                            if nsp > 0.85:
                                continue
                            parts.append(s.text.strip())
                            no_speech_probs.append(nsp)
                            if hasattr(s, 'avg_logprob'):
                                scores.append(float(s.avg_logprob))

                        text = "".join(parts).replace('\ufffd', '').strip()
                        dt_asr = (time.perf_counter() - t_asr_start) * 1000.0
                        avg_lp = (sum(scores) / len(scores)) if scores else None
                        max_nsp = max(no_speech_probs) if no_speech_probs else 0.0
                        compact_txt = re.sub(r'[，,。.!！?？、…~\s]', '', text)
                        # A short wake name can have poor ASR confidence (e.g.
                        # 助手 -> 住手). Check independent acoustic evidence before
                        # rejecting it, but never rescue an attached low-confidence
                        # command or ordinary chatter through this exception.
                        if self.is_awake and not acoustic_keyword and (
                            self._has_wake_homophone_prefix(text) or self._check_wake_word(text)[0]
                        ):
                            detector = getattr(self, 'wake_detector', None)
                            candidate = detector.detect(pcm_bytes) if detector else ''
                            normalized_name = self._normalize_acoustic_name(text, candidate)
                            confirmed_name, remainder = self._check_wake_word(normalized_name)
                            if candidate and confirmed_name and not remainder.strip('，,。！？!? '):
                                acoustic_keyword = candidate
                                text = normalized_name
                        if avg_lp is not None and not acoustic_keyword:
                            # Reject far-field roommate chatter and noise hallucinations regardless of raw_rms,
                            # including fullwidth digit artifacts (e.g. '４') that Whisper emits on unintelligible noise.
                            has_fullwidth_digit = bool(re.search(r'[０-９]', text))
                            low_conf = (
                                has_fullwidth_digit
                                or avg_lp < -0.78
                                or max_nsp > 0.42
                                or (avg_lp < -0.64 and (max_nsp > 0.22 or len(compact_txt) <= 4))
                            )
                            if low_conf:
                                print(f"[语音过滤] 丢弃低置信噪声识别: text={text!r} avg_logprob={avg_lp:.3f} no_speech={max_nsp:.2f} raw_rms={raw_rms:.4f} p90_rms={p90_rms:.4f}")
                                self._update_board_led("active" if self.is_awake else "listening")
                                return
                        if scores or getattr(self, 'asr_backend', '') == 'sensevoice':
                            # Keep only the most recent command for local ASR diagnosis.
                            try:
                                from pro_paths import cache_dir
                                diagnostic_dir = str(cache_dir() / 'voice-diagnostics')
                                os.makedirs(diagnostic_dir, exist_ok=True)
                                stem = 'last_command' if self.is_awake else 'last_wake'
                                with wave.open(os.path.join(diagnostic_dir, stem + '.wav'), 'wb') as recording:
                                    recording.setnchannels(1)
                                    recording.setsampwidth(2)
                                    recording.setframerate(16000)
                                    recording.writeframes(pcm_bytes)
                                stats = {'text': text, 'asr_backend': getattr(self, 'asr_backend', 'whisper'),
                                         'acoustic_keyword': acoustic_keyword, 'avg_logprob': sum(scores) / len(scores) if scores else None,
                                         'duration': len(audio_np) / 16000,
                                         'rms': float(np.sqrt(np.mean(audio_np ** 2))),
                                         'clipped_fraction': float(np.mean(np.abs(audio_np) >= .999))}
                                with open(os.path.join(diagnostic_dir, stem + '.json'), 'w', encoding='utf-8') as diagnostic:
                                    json.dump(stats, diagnostic, ensure_ascii=False)
                                print(f'[指令音频诊断]: {stats}')
                            except OSError as diagnostic_error:
                                print(f'[诊断录音保存失败]: {diagnostic_error}')
                    except Exception as wex:
                        print(f"[Whisper ASR 异常]: {wex}")
                        text = ""
                        dt_asr = 0.0

                # Repeated calls of the acoustically confirmed name are a
                # single wake, not a repeated-character hallucination. Do not
                # rescue arbitrary text or commands from the noise filter.
                if not self.is_awake and acoustic_keyword:
                    compact = re.sub(r'[，,。.!！?？、…~\s]', '', text)
                    if re.fullmatch(r'(?:' + re.escape(acoustic_keyword) + r'){2,}', compact):
                        text = acoustic_keyword
                        print('[唤醒归一化]: 连续呼唤同一称呼，合并为一次唤醒')

                # 过滤 ASR 常见重复字符/短语幻觉（去标点后检测 2~10 字循环超过 2 次）
                compact_rep = re.sub(r'[，,。.!！?？、…~\s]', '', text)
                if re.search(r'(.)\1{4,}', compact_rep) or re.search(r'(.{2,10}?)\1{2,}', compact_rep):
                    print(f"[待命监听]: 过滤到 ASR 重复字符噪声: \"{text[:30]}...\"，静默丢弃。")
                    text = ""

                if not text or not re.sub(r'[，,。.!！?？、…~\s]', '', text):
                    self._update_board_led("active" if self.is_awake else "listening")
                    return

                print(f"\n[ESP32 麦克风识别文本]: \"{text}\" (ASR 耗时: {dt_asr:.1f}ms)")

                # =========================================================
                # 状态 A: 当前处于休眠待命状态 (未唤醒，严格等待唤醒词)
                # =========================================================
                if not self.is_awake:
                    text = self._normalize_acoustic_name(text, acoustic_keyword)
                    is_wake, stripped_cmd = self._check_wake_word(text)
                    if not is_wake or acoustic_keyword not in text:
                        # 【铁律】：未检测到唤醒词，绝对不作任何语音应答！指示灯严格保持微光暗红
                        print(f"[待命监听]: 未检测到唤醒词 (仅听到: '{text}')，静默丢弃，指示灯保持暗红。")
                        self._update_board_led("listening")
                        return

                    # 命中唤醒词！
                    print(f"\n★★★★★ [专属唤醒成功] 听到唤醒词！进入交互模式 ★★★★★")
                    self._pending_prefix = ""
                    self.is_awake = True
                    self.last_awake_time = time.time()
                    match = re.search(r'牧濑红莉栖|克里斯蒂娜|红莉栖|克里斯|助手', text)
                    self._acknowledge_wake(match.group() if match else acoustic_keyword)

                    # 情况 1: 一句话指令 (例如: "克里斯，把灯调成烈焰模式" / "克里斯蒂娜，开灯")
                    if len(stripped_cmd) >= 2:
                        prefix = stripped_cmd.rstrip("，。！？、…~ ")
                        if prefix in self.INCOMPLETE_PREFIXES:
                            self._pending_prefix = prefix
                            self._update_board_led("active")
                            return
                        print(f"[即时指令]: 提取到伴随指令 -> \"{stripped_cmd}\"")
                        self._update_board_led("thinking")
                        self._start_command_turn(stripped_cmd)
                        return

                    # 情况 2: 仅呼唤了名字 (例如: "克里斯" / "牧濑红莉栖")
                    print(f"[等待指令]: 红莉栖已就绪，等待对话（空闲 {self.awake_timeout:g} 秒后待机）...")
                    return

                # =========================================================
                # 状态 B: 当前已处于唤醒等待指令状态 (is_awake == True)
                # =========================================================
                else:
                    # A name can be misspelled during continuous listening too.
                    # Correct only with fresh acoustic evidence, never from text alone.
                    if not acoustic_keyword and self._has_wake_homophone_prefix(text):
                        detector = getattr(self, 'wake_detector', None)
                        acoustic_keyword = detector.detect(pcm_bytes) if detector else ''
                        text = self._normalize_acoustic_name(text, acoustic_keyword)
                    is_wake, stripped_cmd = self._check_wake_word(text)
                    if is_wake and isinstance(pcm_bytes, _AcknowledgedWake):
                        if not stripped_cmd.strip('，,。！？!? '):
                            return
                    elif is_wake:
                        if not stripped_cmd.strip('，,。！？!? '):
                            detector = getattr(self, 'wake_detector', None)
                            if not acoustic_keyword and detector is not None:
                                acoustic_keyword = detector.detect(pcm_bytes)
                            if not acoustic_keyword:
                                self._update_board_led("active")
                                return
                            match = re.search(r'牧濑红莉栖|克里斯蒂娜|红莉栖|克里斯|助手', text)
                            self._acknowledge_wake(match.group() if match else acoustic_keyword)
                            return
                        match = re.search(r'牧濑红莉栖|克里斯蒂娜|红莉栖|克里斯|助手', text)
                        self._acknowledge_wake(match.group() if match else None)
                    cmd_to_exec = stripped_cmd if (is_wake and len(stripped_cmd) >= 2) else text

                    # Normalize high-frequency ASR homophones of "结束对话" while awake without negations.
                    sleep_clean = re.sub(r'[，,。.!！?？、…~\s]', '', cmd_to_exec)
                    if (not ConversationSession.keep_open(cmd_to_exec)
                            and re.fullmatch(r'(?:结束|接触)(?:对话|的|队|对)|(?:结束了?|就到这里)', sleep_clean)):
                        cmd_to_exec = "结束对话"

                    # 提取纯汉字与字母数字有效字符
                    clean_words = re.sub(r'[，。！？、…~\s\da-zA-Z]', '', cmd_to_exec).strip()
                    hesitation_words = {
                        "我", "看", "说", "我说", "那个", "这个", "在", "喂", "啊", "嗯", "哦", "好的", "对", "呢", "吧",
                        "诶", "哎", "唉", "哈", "咦", "红莉", "牧濑", "克里", "蒂娜",
                    }
                    if len(clean_words) < 2 or clean_words in hesitation_words:
                        print(f"[等待指令]: 捕获到过渡字词/停顿 (仅听到: '{cmd_to_exec}')，保持唤醒状态，静候完整有效指令...")
                        self._update_board_led("active")
                        return

                    # Retain text across utterances; never recurse while holding
                    # _work_lock or block the ASR worker waiting for its own queue.
                    if self._pending_prefix:
                        cmd_to_exec = self._pending_prefix + cmd_to_exec
                        self._pending_prefix = ""
                        clean_words = re.sub(r'[，。！？、…~\s]', '', cmd_to_exec)
                    if clean_words in self.INCOMPLETE_PREFIXES:
                        self._pending_prefix = cmd_to_exec.rstrip("，。！？、…~ ")
                        self._update_board_led("active")
                        return

                    print(f"[执行指令]: \"{cmd_to_exec}\"")
                    self.last_awake_time = time.time()
                    self._update_board_led("thinking")
                    self._start_command_turn(cmd_to_exec)

            except Exception as e:
                print(f"[VoiceListener 处理异常]: {e}")
                self._update_board_led("listening")

    def _start_command_turn(self, text):
        """A command attached to a wake word has the same lifetime as a follow-up."""
        if not getattr(self.callback, 'is_async_turn', False):
            turn = self._active_turn_id
            self.pause()
            try:
                self._dispatch_command(text)
            finally:
                # An interrupt can reopen capture while the callback is blocked.
                if turn == self._active_turn_id:
                    self._finish_turn(text)
            return
        # A Web turn can arrive while the hardware pause is still in progress.
        self._active_turn_id += 1
        self._turn_in_flight = True
        try:
            self.pause()
            self._dispatch_command(text, turn_id=self._active_turn_id)
        except Exception:
            self._turn_in_flight = False
            self._finish_turn(text)
            raise

    def _dispatch_command(self, text, turn_id=None):
        # Recognition owns _work_lock, but inference/playback must not hold it:
        # the independent wake worker needs the same recognizer to interrupt.
        self.turn_cancelled = threading.Event()
        print(f'[语音状态] thinking: 新一轮开始 (turn={turn_id or self._active_turn_id})')
        had_lock = self._work_lock.locked()
        if had_lock:
            self._work_lock.release()
        try:
            if self.callback:
                try:
                    self.callback(text, turn_id=turn_id)
                except TypeError:
                    self.callback(text)
        finally:
            if had_lock:
                self._work_lock.acquire()

    def _check_barge(self, pcm):
        # The experimental duplex path keeps the same two-stage wake gate.
        if (not self.is_listening or self._stop_event.is_set() or not self.is_paused
                or getattr(self, '_wake_ack_active', False)
                or not self._interrupt_enabled()
                or self.wake_detector is None):return
        if not self._work_lock.acquire(blocking=False):return
        try:
            self._check_barge_locked(pcm)
        finally:
            self._work_lock.release()

    def _check_barge_locked(self, pcm):
        music = getattr(self.controller, '_music_player', None)
        attempt = getattr(music, 'cancel', None)
        started = time.monotonic()
        web_interrupt = self._web_interrupt
        keyword = self._probe_wake(pcm, phase='interrupt')
        if keyword and self.whisper_model is not None:
            audio_np=np.frombuffer(pcm,dtype=np.int16).astype(np.float32)/32768
            peak = float(np.max(np.abs(audio_np))) if len(audio_np) else 0
            if peak > 1e-5:
                audio_np *= min(8.0, .75 / peak)
            try:
                segments,_=self.whisper_model.transcribe(audio_np,language='zh',beam_size=1,temperature=0.0,
                    initial_prompt=None,condition_on_previous_text=False,without_timestamps=True)
                text=''.join(s.text for s in segments).strip()
                print(f'[打断识别] 声学={keyword} ASR={text!r} 耗时={(time.monotonic()-started)*1000:.0f}ms')
                text = self._normalize_acoustic_name(text, keyword)
                confirmed,command=self._check_wake_word(text)
            except Exception:return
            if (not confirmed or keyword not in text or not self.is_paused
                    or not self.is_listening or self._stop_event.is_set()):return
            if (not self._interrupt_enabled() or web_interrupt is not self._web_interrupt
                    or music is not getattr(self.controller, '_music_player', None)
                    or attempt is not getattr(music, 'cancel', None)):
                return
            was_music = bool(getattr(self, '_music_monitor', False)
                             or getattr(self, '_music_suspended', False)
                             or (music and getattr(music, 'running', False)))
            # finish_music() waits on _work_lock, so it cannot acknowledge
            # this wake until the interrupted stream has been drained.
            if was_music and music:
                try:
                    if not music.interrupt_for_wake(attempt):
                        return
                except (ConnectionError, RuntimeError) as exc:
                    self._barge_failed(str(exc))
                    return
            match = re.search(r'牧濑红莉栖|克里斯蒂娜|红莉栖|克里斯|助手', text)
            matched_keyword = match.group() if match else keyword
            pending = pcm if len(command) >= 2 else None
            # Only the music worker defers acknowledgement until stream drain.
            if was_music:
                self._barge_keyword = matched_keyword
                self._barge_woke = True
                self._barge_pending = pending
            if web_interrupt is not None and not was_music and not web_interrupt():
                return
            self._active_turn_id += 1
            self._turn_in_flight = False
            cancel = getattr(self, 'turn_cancelled', None)
            if cancel is not None:cancel.set()
            if not (was_music and music):
                audio = getattr(self.controller, '_network_audio', None)
                if audio:
                    audio.cancelled.set()
                self.controller.playback_cancel.set()
                if audio and hasattr(audio, 'abort'):
                    if not audio.abort():
                        self._barge_failed(audio.last_error)
                        return
                else:
                    self.controller.send_json({'cmd': 'audio_abort'})
            if hasattr(self, '_barge_audio'):self._barge_audio.clear()
            print(f'[语音状态] interrupted: 声学与识别均确认 {matched_keyword}；取消旧轮次')
            if not self.is_listening or self._stop_event.is_set():return
            if self.duplex and not was_music:
                self.is_awake = True
                self._acknowledge_wake(matched_keyword)
                if pending and self.is_listening and not self.is_paused:
                    try:self._utterance_queue.put_nowait(_AcknowledgedWake(pending))
                    except queue.Full:pass

    def _barge_failed(self, reason):
        self.last_wake_error = f'旧播放停止未确认: {reason}'
        print(f'[打断失败] {self.last_wake_error}')
        self._barge_woke = False
        self._barge_keyword = self._barge_pending = None
        self.is_awake = False
        self.resume()
        self._update_board_led('listening')

    def finish_web_farewell(self, owner, generation, voice_turn, cancelled):
        """Close only the continuous session that received this Web turn."""
        with self._work_lock:
            if (self._web_interrupt is not owner or cancelled.is_set()
                    or generation != self._session_generation
                    or voice_turn != self._active_turn_id):
                return
            if self.controller is not None:
                self.controller._last_turn_should_end = False
            self.is_awake = False
            self._pending_prefix = ''
            if self.controller is not None and self.is_listening and not self._stop_event.is_set():
                self._update_board_led('listening')

    def _finish_turn(self, text, *, resume_capture=True):
        ctrl_ended = (getattr(self.controller, '_last_turn_should_end', False) is True)
        if hasattr(self.controller, '_last_turn_should_end'):
            try:
                self.controller._last_turn_should_end = False
            except Exception:
                pass
        self.is_awake = self.session.after_reply() and not self.session.should_end(text) and not ctrl_ended
        self.last_awake_time = time.time()
        self._pending_prefix = ''
        if not resume_capture:
            # The shared coordinator releases the microphone after the final owner.
            return
        self.resume()
        self._update_board_led('active' if self.is_awake else 'listening')
        print('[语音状态] ' + ('listening: 回答结束，继续收音' if self.is_awake else 'standby: 会话结束，等待唤醒'))

    def finish_turn(self, turn_id: Optional[int] = None, text: str = "", *, resume_capture=True, preempted=False):
        """从异步链路（思考完成或打断清理）收尾本轮会话"""
        with self._work_lock:
            if turn_id is not None and turn_id != self._active_turn_id:
                print(f"[语音状态] discarded: 丢弃过时或已取消轮次回执 (turn_id={turn_id}, active={self._active_turn_id})")
                return
            if turn_id is not None and not self._turn_in_flight:
                return
            self._turn_in_flight = False
            if preempted:
                # A newer Web reply owns the controller's end-of-turn flag.
                # Retire this command without consuming that reply or flushing audio.
                return
            self._finish_turn(text, resume_capture=resume_capture)

    def _watchdog_loop(self):
        """后台看门狗：空闲超时检测，以及核心工作线程存活监测与受控自愈"""
        # The owner opens this gate on success, rollback or cancellation.
        self._ready_event.wait()
        if self._stop_event.is_set() or not self.is_listening:
            return
        while self.is_listening and not self._stop_event.is_set():
            if self._stop_event.wait(1.0):
                break
            self._expire_idle_wake()
            self._check_and_heal_threads()

    def _check_and_heal_threads(self):
        """受控自愈：若监听中但核心线程意外退出，执行重试上限、指数退避、暂停保护与失败熔断"""
        # 1. 停止与挂起保护：停止期间不重建
        if not self.is_listening or self._stop_event.is_set() or self.stop_pending:
            return

        # 2. 暂停保护：暂停期间不擅自重建
        if self.is_paused:
            return

        # 3. 熔断保护：达到重试上限后彻底熔断，拒绝盲目高频重建
        if self._heal_circuit_broken:
            return

        now = time.monotonic()
        st = self.get_thread_status()
        if st["process"] and st["worker"]:
            # 核心线程均健康：必须持续健康一段时间 (_heal_stable_duration) 方可复位计数，防止快速反复震荡绕过上限熔断
            if self._healthy_since == 0.0:
                self._healthy_since = now
            elif (now - self._healthy_since) >= self._heal_stable_duration:
                if self._heal_attempts > 0:
                    self._heal_attempts = 0
                    self._heal_backoff = 1.0
                    self.heal_status = "ok"
            return
        else:
            self._healthy_since = 0.0

        # 4. 指数退避检查：未到退避周期前跳过
        now = time.monotonic()
        if now - self._last_heal_time < self._heal_backoff:
            return

        with self._lifecycle_lock:
            # 二次检查停止、暂停与熔断状态
            if not self.is_listening or self._stop_event.is_set() or self.is_paused or self.stop_pending:
                return
            if self._heal_circuit_broken:
                return

            # 5. 重试上限与熔断触发
            if self._heal_attempts >= self._max_heal_retries:
                self._heal_circuit_broken = True
                self.heal_status = "circuit_broken"
                print(f"[VoiceListener 看门狗] 核心线程自愈重试已达上限 ({self._max_heal_retries} 次)，触发失败熔断，停止重建并上报故障！")
                return

            self._heal_attempts += 1
            self._last_heal_time = time.monotonic()
            self.heal_status = "healing"
            print(f"[VoiceListener 看门狗] 核心工作线程异常退出，执行受控自愈 ({self._heal_attempts}/{self._max_heal_retries})，退避 {self._heal_backoff:.1f}s...")
            self._heal_backoff = min(self._heal_backoff * 2.0, 30.0)

            if not (self._process_thread and self._process_thread.is_alive()):
                self._process_thread = threading.Thread(target=self._process_loop, daemon=True)
                self._process_thread.start()
            if not (self._worker_thread and self._worker_thread.is_alive()):
                self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
                self._worker_thread.start()

    def _expire_idle_wake(self):
        # Keep the current wake window while capture/recognition is in flight.
        if (not self.is_awake or self.is_paused or self._speech_active or
                self._is_processing or not self._utterance_queue.empty()):
            return False
        if time.time() - self.last_awake_time <= self.awake_timeout:
            return False
        print(f"\n[待命超时]: 空闲等待超过 {self.awake_timeout:g} 秒，退回暗红待命状态。")
        self.is_awake = False
        self._pending_prefix = ""
        self._update_board_led("listening")
        return True

    def _recover_board_capture(self):
        """Bounded reconnect in the existing capture worker; never fake freshness."""
        if not self.is_listening or self.is_paused or self._stop_event.is_set():return False
        if self.controller.audio_connected and time.time()-self._last_board_frame_time <= 6:return False
        now=time.monotonic()
        if now-getattr(self, '_last_pcm_recovery', 0) < 5:return False
        audio=getattr(self.controller, '_network_audio', None)
        if getattr(audio, 'playback_active', False):return False
        generation=self._session_generation
        self._last_pcm_recovery=now
        self.pcm_recoveries=getattr(self, 'pcm_recoveries', 0)+1
        self.last_capture_error='板载音频停流，正在重新连接PCM'
        print('[收音恢复] '+self.last_capture_error)
        ready_callback = getattr(self, 'ready_callback', None)
        try:
            if ready_callback is not None:
                # Reboot/reconnect follows the same readiness ceremony as Mid's
                # activation-complete path. Gate wake processing during its sound.
                self._startup_pcm_event = threading.Event()
                self._starting_capture = True
            if audio is not None:audio.close()
            if not self.controller.connect_audio():raise RuntimeError('PCM重连失败')
            boot_id = getattr(getattr(self.controller, '_network_audio', None), 'boot_id', None)
            announce = ready_callback is not None and (not boot_id or boot_id != getattr(self, '_capture_boot_id', None))
            if not announce:self._starting_capture = False
            if (not self.is_listening or self.is_paused or self._stop_event.is_set()
                    or generation!=self._session_generation):return False
            if self._enable_capture() is False:raise RuntimeError('麦克风开启未获确认')
            if announce:
                if not self._startup_pcm_event.wait(1.5):
                    raise RuntimeError('重连后未收到真实板载PCM，不播放成功音')
                if (not self.is_listening or self.is_paused or self._stop_event.is_set()
                        or generation != self._session_generation):return False
                self._capture_boot_id = boot_id
                self.is_awake = False
                self._pending_prefix = ''
                cancel = getattr(self, 'turn_cancelled', None)
                if cancel is not None:cancel.set()
                while not self._utterance_queue.empty():
                    try:self._utterance_queue.get_nowait()
                    except queue.Empty:break
                if ready_callback() is False:
                    raise RuntimeError('重连就绪提示未完整播放')
                self._resume_warmup_frames = 10
                self.last_capture_error = None  # Real PCM and confirmed sound above.
                print('[语音状态] standby: 重新联网及就绪提示完成，等待唤醒词')
            elif ready_callback is not None:
                print('[收音恢复] 同一次设备启动，只恢复收音，不重播成功提示音')
            # Only real PCM advances freshness. Without a readiness ceremony,
            # only the normal PCM callback clears this capture error.
            return True
        except Exception as exc:
            self.last_capture_error=str(exc)
            if ready_callback is not None and audio is not None:audio.close()
            print('[收音恢复失败] '+self.last_capture_error)
            return False
        finally:
            if ready_callback is not None:self._starting_capture = False

    def _process_loop(self):
        """
        板载麦克风实时音频流处理与工业级 VAD 端点检测中枢
        严格对齐 Intelligent-Lighting-Control-System-Mid (中阶) 的 AFE VAD 核心机制:
        - 帧长: 30ms (480 采样点 @ 16kHz 16-bit Mono, 960 字节)
        - 去直流: 减去帧内均值偏置，彻底滤除 INMP441 的硬件 DC 漂移 (将 3500+ RMS 虚假底噪彻底压至 < 100)
        - WebRTC VAD Mode 2: 基于高斯混合模型 (GMM) 进行语音频段能量及共振峰特征鉴别
        - 起始防抖门限 (afe_config->vad_min_noise_ms = 100): 连续 3 帧 (90ms) 检出语音才确认为说话起始
        - 静音悬挂结束门限 (kListeningModeAutoStop):
          * 待命唤醒期: 连续 10 帧 (~300ms) 静音即切断端点
          * 交互指令期: 连续 16 帧 (~480ms) 静音即切断端点，交付大模型响应
        - 指示灯联动:
          * 用户说话中 -> hearing (鲜亮红光，对齐中阶 HIGH_BRIGHTNESS)
          * 用户停顿/静音 -> listening (微弱暗红，对齐中阶 LOW_BRIGHTNESS)
        - Silero VAD 二次神经验证: 交付前验证是否存在真实人类音素，彻底阻断风扇/环境白噪音虚警
        """
        print("[VoiceListener] 正在接管 ESP32-S3 板载麦克风硬件音频流 (已对齐中阶工业级 WebRTC VAD 端点检测)...")

        FRAME_SAMPLES = 480       # 30ms 帧 (480 个采样)
        FRAME_BYTES = FRAME_SAMPLES * 2  # 960 字节

        raw_stream_buffer = bytearray()
        preroll_frames = collections.deque(maxlen=20) # 预留 600ms 预滚动帧，完整保留起始辅音音素
        speech_frames = []
        is_speaking = False
        silent_count = 0
        speech_trigger_count = 0
        continue_streak = 0
        ambient_energy = 1000.0  # 动态环境声能基线
        warmup_frames = 20  # 启动前 600ms 用于麦克风硬件稳定与 DC 校准

        # The owner opens this gate on success, rollback or cancellation.
        self._ready_event.wait()
        if self._stop_event.is_set() or not self.is_listening:
            return

        while self.is_listening and not self._stop_event.is_set():
            try:
                pcm_chunk = self._pcm_queue.get(timeout=0.2)
            except queue.Empty:
                if self._stop_event.is_set():
                    break
                if self.is_listening and not self.is_paused and (
                        not self.controller.audio_connected or time.time() - self._last_board_frame_time > 6.0):
                    self._speech_active = False
                    is_speaking = False
                    speech_frames.clear()
                    preroll_frames.clear()
                    raw_stream_buffer.clear()
                    self._recover_board_capture()
                continue

            if self.is_paused:
                raw_stream_buffer.clear()
                speech_frames.clear()
                preroll_frames.clear()
                is_speaking = False
                silent_count = 0
                speech_trigger_count = 0
                continue

            raw_stream_buffer.extend(pcm_chunk)

            # 按 30ms (960 字节) 严格对齐切帧处理
            while len(raw_stream_buffer) >= FRAME_BYTES:
                frame_bytes = bytes(raw_stream_buffer[:FRAME_BYTES])
                del raw_stream_buffer[:FRAME_BYTES]

                # 1. 消除 INMP441 硬件直流偏置 (DC offset)
                frame_np = np.frombuffer(frame_bytes, dtype=np.int16)
                mean_offset = np.mean(frame_np)
                ac_frame = np.clip(frame_np - mean_offset, -32768, 32767).astype(np.int16)
                ac_bytes = ac_frame.tobytes()

                # 2. 测量 AC 真实交流声能 (RMS)
                ac_rms = float(np.sqrt(np.mean(ac_frame.astype(np.float32)**2)))

                # 丢弃启动期瞬态突刺
                if warmup_frames > 0:
                    warmup_frames -= 1
                    preroll_frames.clear()
                    ambient_energy = min(900.0, 0.9 * ambient_energy + 0.1 * ac_rms)
                    continue

                # 丢弃扬声器播报后的混响尾音（绝不用大音量语音/回声污染 ambient_energy）
                if self._resume_warmup_frames > 0:
                    self._resume_warmup_frames -= 1
                    preroll_frames.clear()
                    continue

                # 3. 先执行 WebRTC VAD 判决，严防人声/尾音拖高环境底噪基线
                frame_vad_speech = False
                try:
                    frame_vad_speech = self.vad.is_speech(ac_bytes, 16000)
                except Exception:
                    frame_vad_speech = False

                # 4. 仅在非说话且非 VAD 语音的安静底噪帧更新环境基线
                if not is_speaking and not frame_vad_speech and ac_rms < 1500.0:
                    ambient_energy = max(300.0, min(950.0, 0.98 * ambient_energy + 0.02 * ac_rms))

                # 嘈杂/多人现场抗噪门限（可用环境变量现场微调）：
                # 待命期高起振拦截旁人交谈误唤醒；唤醒后近场人声触发后保持稳定亮红（绝不随音节间隙闪烁），
                # 停声满 0.66s 后稳定转为暗红，暗红再持续约 2.1s（共约 2.76s 停顿冗余）确认说完话才进入思考。
                start_threshold, continue_threshold = self._speech_energy_thresholds(ambient_energy)
                if self.is_awake:
                    awake_start_floor = float(os.environ.get('KURISU_AWAKE_START_RMS', '1900'))
                    awake_cont_floor = float(os.environ.get('KURISU_AWAKE_CONT_RMS', '720'))
                    start_threshold = max(awake_start_floor, min(max(start_threshold, ambient_energy * 3.0), 3000.0))
                    continue_threshold = max(awake_cont_floor, min(max(continue_threshold, ambient_energy * 1.35), 1100.0))
                else:
                    standby_start_floor = float(os.environ.get('KURISU_STANDBY_START_RMS', '1400'))
                    standby_cont_floor = float(os.environ.get('KURISU_STANDBY_CONT_RMS', '800'))
                    start_threshold = max(standby_start_floor, min(max(start_threshold, ambient_energy * 2.4), 2500.0))
                    continue_threshold = max(standby_cont_floor, min(max(continue_threshold, ambient_energy * 1.6), 1450.0))

                # 5. 状态机：端点检测 (起始检测 vs 结束判定)
                if not is_speaking:
                    preroll_frames.append(ac_bytes)
                    if frame_vad_speech and ac_rms >= start_threshold:
                        speech_trigger_count += 1
                        # 连续 3 帧 (90ms) 近场有效人声才确认起始，过滤拍桌/远场突刺
                        if speech_trigger_count >= 3:
                            is_speaking = True
                            self._speech_active = True
                            silent_count = 0
                            speech_trigger_count = 0
                            continue_streak = 0
                            speaker_ema_rms = float(ac_rms)
                            speech_frames = list(preroll_frames)
                            # 对齐中阶 single_led.cc: 说话时稳定点亮鲜红 hearing (HIGH_BRIGHTNESS)
                            self._update_board_led("hearing")
                            tag = "【等待指令中】" if self.is_awake else "【待命·等待唤醒词】"
                            print(f"\n[ESP32 麦克风: {tag} 检测到语音输入 (VAD 触发, RMS: {ac_rms:.0f}, 门槛: {start_threshold:.0f}, 底噪: {ambient_energy:.0f})...]", end="", flush=True)
                    else:
                        speech_trigger_count = 0
                else:
                    speech_frames.append(ac_bytes)

                    # 说话时长按是否说完话动态判定，不设 2s/6s 固定硬截断（唤醒期仅保留 30s 内存安全上限）
                    max_frames = int(os.environ.get('KURISU_AWAKE_MAX_FRAMES', '1000')) if self.is_awake else 120
                    dim_frames = int(os.environ.get('KURISU_AWAKE_DIM_FRAMES', '22')) if self.is_awake else 8
                    silent_limit = int(os.environ.get('KURISU_AWAKE_SILENT_FRAMES', '92')) if self.is_awake else 15

                    if len(speech_frames) >= max_frames:
                        silent_count = 999 # 达到 30s 安全上限才强制交付
                    elif silent_count < dim_frames:
                        # 阶段 1（亮红保持期，0 ~ 0.66s）：说话过程中轻声虚词/音节间隙保持亮红绝不闪烁
                        if frame_vad_speech and ac_rms >= continue_threshold:
                            speaker_ema_rms = 0.85 * locals().get('speaker_ema_rms', float(ac_rms)) + 0.15 * min(float(ac_rms), 12000.0)
                            silent_count = 0
                            continue_streak = 0
                        else:
                            silent_count += 1
                            continue_streak = 0
                            # 连续停顿满 dim_frames (0.66s) 后，指示灯一次性平稳转为暗红（开始约 2.1s 完句观察倒数）
                            if self.is_awake and silent_count == dim_frames:
                                self._update_board_led("active")
                    else:
                        # 阶段 2（暗红完句观察期，0.66s ~ 2.76s）：
                        # 说话人若尚未说完、继续开口（连续 3 帧近场人声），立即恢复稳定亮红继续录制同一句话；
                        # 远场较低杂音不会打断暗红倒数，倒数满即进入青蓝灯思考状态。
                        resume_rms = max(start_threshold * 0.82, min(locals().get('speaker_ema_rms', start_threshold) * 0.45, 2600.0))
                        if frame_vad_speech and ac_rms >= resume_rms:
                            continue_streak += 1
                            if continue_streak >= 3:
                                silent_count = 0
                                continue_streak = 0
                                self._update_board_led("hearing")
                            else:
                                silent_count += 1
                        else:
                            continue_streak = 0
                            silent_count += 1

                    if silent_count >= silent_limit:
                        # 裁剪掉暗红完句等待期末尾多余的 ~2.2s 环境空白帧，仅保留语音本体 + 0.48s 自然尾音送交 ASR
                        if silent_count < 900 and silent_count > 16 and len(speech_frames) > (silent_count - 12):
                            speech_frames = speech_frames[:-(silent_count - 16)]
                        is_speaking = False
                        self._speech_active = False
                        silent_count = 0
                        speech_trigger_count = 0
                        continue_streak = 0

                        total_samples = len(speech_frames) * FRAME_SAMPLES
                        # 要求有效发音时长至少 0.35 秒 (12 帧以上)
                        if total_samples >= 16000 * 0.35:
                            full_pcm = b"".join(speech_frames)
                            has_real_speech = True

                            # Neural Silero VAD check: filter empty clicks (<0.8s) and pure long-window noise (>=1.5s)
                            if total_samples < 16000 * 0.8 or total_samples >= 16000 * 1.5:
                                try:
                                    audio_float = np.frombuffer(full_pcm, dtype=np.int16).astype(np.float32) / 32768.0
                                    timestamps = get_speech_timestamps(audio_float)
                                    voiced_samples = sum((t.get('end', 0) - t.get('start', 0)) for t in timestamps)
                                    has_real_speech = (voiced_samples > 0) if total_samples < 16000 * 0.8 else (voiced_samples >= 16000 * 0.18)
                                    # Trim leading/trailing dead fan hum on long clips so Whisper receives crisp speech.
                                    if has_real_speech and timestamps and total_samples >= 16000 * 1.5:
                                        s_idx = max(0, int(timestamps[0]['start']) - 3840)
                                        e_idx = min(len(audio_float), int(timestamps[-1]['end']) + 3840)
                                        if e_idx - s_idx >= 16000 * 0.45:
                                            full_pcm = np.clip(audio_float[s_idx:e_idx] * 32768.0, -32768, 32767).astype(np.int16).tobytes()
                                            total_samples = (e_idx - s_idx)
                                except Exception:
                                    has_real_speech = True

                            if has_real_speech:
                                # Do NOT refresh last_awake_time or switch to thinking cyan on mere VAD;
                                # keep dark red (listening) until ASR confirms a real non-noise command.
                                state_led = "active" if self.is_awake else "listening"
                                self._update_board_led(state_led)
                                print(f" [VAD 端点检测完成: 拾取语音 {(total_samples/16000.0):.2f}s]")
                                if not self.is_paused:
                                    try:
                                        self._utterance_queue.put_nowait(full_pcm)
                                    except queue.Full:
                                        try:
                                            self._utterance_queue.get_nowait()
                                        except queue.Empty:
                                            pass
                                        try:
                                            self._utterance_queue.put_nowait(full_pcm)
                                        except queue.Full:
                                            pass
                            else:
                                state_led = "active" if self.is_awake else "listening"
                                self._update_board_led(state_led)
                        else:
                            state_led = "active" if self.is_awake else "listening"
                            self._update_board_led(state_led)

                        speech_frames.clear()
                        self._speech_active = False

    def check_stopped(self) -> bool:
        """检查工作线程与硬件收尾存活状态；全部退出后自动清除挂起状态与线程句柄"""
        threads = [
            ('process', self._process_thread),
            ('worker', self._worker_thread),
            ('watchdog', self._watchdog_thread),
            ('teardown', self._teardown_thread),
            ('barge', getattr(self, '_barge_thread', None)),
        ]
        alive = [name for name, th in threads if th and th.is_alive()]
        if not alive:
            self.stop_pending = False
            self.stop_pending_threads = []
            self._process_thread = None
            self._worker_thread = None
            self._watchdog_thread = None
            self._teardown_thread = None
            return True
        else:
            self.stop_pending = True
            self.stop_pending_threads = alive
            return False

    def get_thread_status(self) -> dict:
        """分别报告核心工作线程与硬件收尾的存活状态"""
        return {
            'process': bool(self._process_thread and self._process_thread.is_alive()),
            'worker': bool(self._worker_thread and self._worker_thread.is_alive()),
            'watchdog': bool(self._watchdog_thread and self._watchdog_thread.is_alive()),
            'teardown': bool(self._teardown_thread and self._teardown_thread.is_alive()),
        }

    def is_healthy(self) -> bool:
        """
        完整健康运行条件：
        - 最近一次启动失败且尚未重新成功启动时，不报告健康；
        - 若未处于监听中：只要不处于停止挂起 (stop_pending) 状态且无活跃硬件收尾即为健康；
        - 若处于监听中：必须核心线程均存活，未熔断，无活跃硬件收尾，且未在 stop_pending 挂起状态。
        """
        if self.stop_pending or self._heal_circuit_broken or getattr(self, 'last_start_error', None):
            return False
        st = self.get_thread_status()
        if st['teardown']:
            return False
        if not self.is_listening:
            return True
        return st['process'] and st['worker'] and st['watchdog']

    def is_alive(self) -> bool:
        """判断是否具有完整健康运行的核心工作线程（监听中时必须 process 与 worker 存活，杜绝仅剩 watchdog 虚假汇报存活）"""
        if not self.is_listening or self._heal_circuit_broken:
            return False
        st = self.get_thread_status()
        return st['process'] and st['worker']

    def has_live_threads(self) -> bool:
        """判断是否有任一底层线程（含硬件收尾）仍在运行（供资源清理与回收等待使用）"""
        return any(th and th.is_alive() for th in (self._process_thread, self._worker_thread, self._watchdog_thread, self._teardown_thread, getattr(self, '_barge_thread', None)))

    def start(self, ready_callback=None) -> bool:
        with self._lifecycle_lock:
            if self.is_listening:
                if self.is_healthy():
                    return True
                # Do not overlap a partially live group or a pending teardown.
                if self.has_live_threads():
                    return False
                self.is_listening = False
            if not self.check_stopped():
                print(f"[VoiceListener] 拒绝重复启动：上一组线程或硬件收尾仍在退出中 ({self.stop_pending_threads})")
                return False

            if ready_callback is not None:
                self.ready_callback = ready_callback
            ready_callback = getattr(self, 'ready_callback', None)

            self.stop_pending = False
            self.stop_pending_threads = []
            self.last_start_error = None
            self._stop_event.clear()
            self._ready_event.clear()
            self._start_cancel = threading.Event()
            self.is_listening = False
            self.controller._voice_listener = self
            self.is_paused = False
            self.is_awake = False
            self._pending_prefix = ""
            self._is_processing = False
            self.turn_cancelled = None
            self._turn_in_flight = False
            self._barge_woke = False
            self._barge_pending = None
            if hasattr(self, '_barge_audio'):self._barge_audio.clear()

            # 新会话代次递增
            self._session_generation += 1

            # 重置自愈控制状态
            self._heal_attempts = 0
            self._heal_backoff = 1.0
            self._last_heal_time = 0.0
            self._healthy_since = 0.0
            self._heal_circuit_broken = False
            self.heal_status = "ok"

            started_threads = []
            try:
                if self.wake_detector is None or self.whisper_model is None:
                    raise RuntimeError('唤醒检测或语音识别未就绪，不能进入等待唤醒状态')
                self._startup_pcm_event = threading.Event()
                self._starting_capture = True
                self._last_board_frame_time = time.time()
                self.controller.on_mic_data = self._on_board_pcm
                if not self.controller.connect_audio():
                    raise RuntimeError("Audio transport connection failed")
                self._capture_boot_id = getattr(getattr(self.controller, '_network_audio', None), 'boot_id', None)
                if self._enable_capture() is False:
                    raise RuntimeError("Board did not acknowledge microphone enable")
                self._update_board_led("listening")

                self._process_thread = threading.Thread(target=self._process_loop, daemon=True, name="voicelistener_process")
                self._process_thread.start()
                started_threads.append(self._process_thread)

                self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="voicelistener_worker")
                self._worker_thread.start()
                started_threads.append(self._worker_thread)

                self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True, name="voicelistener_watchdog")
                self._watchdog_thread.start()
                started_threads.append(self._watchdog_thread)

                # Like Mid's activation-complete path: announce readiness only
                # after prerequisites succeed. Workers remain behind the gate
                # throughout the sound, so it cannot wake the recognizer itself.
                if ready_callback is not None:
                    if not self._startup_pcm_event.wait(1.5):
                        raise RuntimeError('未收到板载麦克风PCM，不播放就绪提示音')
                    if self._start_cancel.is_set():
                        raise RuntimeError('语音启动已取消')
                    if ready_callback() is False:
                        raise RuntimeError('语音就绪提示未完成，监听未放行')
                if self._start_cancel.is_set() or not all(th.is_alive() for th in started_threads):
                    raise RuntimeError('语音启动已取消或工作线程提前退出')
                while not self._pcm_queue.empty():
                    try:self._pcm_queue.get_nowait()
                    except queue.Empty:break
                # 只有全部组件和线程均已成功启动，才最终置位 is_listening = True 并触发启动屏障放行工作线程
                self.is_listening = True
                self._starting_capture = False
                self._ready_event.set()
                if self._start_cancel.is_set() or not self.is_healthy():
                    raise RuntimeError('语音监听未能进入就绪状态')
                print('[语音状态] standby: 初始化完成，等待唤醒词；唤醒后才接收问题')
                return True
            except Exception as start_ex:
                self._starting_capture = False
                # 出现任何异常（连接失败、线程启动失败等），执行完整原子级回滚
                print(f"[VoiceListener] 启动过程异常，执行完整失败回滚: {start_ex}")
                self.last_start_error = str(start_ex)
                self._stop_event.set()
                self.is_listening = False
                self._ready_event.set()
                for th in started_threads:
                    if th and th.is_alive():
                        th.join(timeout=0.15)

                unresponsive = [th for th in started_threads if th and th.is_alive()]
                if unresponsive:
                    self.stop_pending = True
                    self.stop_pending_threads = [th.name for th in unresponsive]
                else:
                    self._process_thread = None
                    self._worker_thread = None
                    self._watchdog_thread = None
                    self.stop_pending = False
                    self.stop_pending_threads = []

                try:
                    self.controller.enable_mic(False)
                except Exception:
                    pass
                self.controller.on_mic_data = None
                if not self.stop_pending and getattr(self.controller, '_voice_listener', None) is self:
                    self.controller._voice_listener = None
                return False
            finally:
                self._start_cancel = None

    def cancel_start(self):
        """Signal the owner before stop waits for an in-flight hardware call."""
        cancel = getattr(self, '_start_cancel', None)
        if cancel is not None:
            cancel.set()
            self._stop_event.set()
            self._ready_event.set()
            first_pcm = getattr(self, '_startup_pcm_event', None)
            if first_pcm is not None:
                first_pcm.set()

    def stop(self, timeout: float = 2.0) -> bool:
        self.cancel_start()
        start_time = time.monotonic()
        budget = max(0.0, float(timeout))
        deadline = start_time + budget

        # 1. 尝试获取生命周期锁，等待时间严格受总预算约束
        lock_budget = max(0.0, deadline - time.monotonic())
        acquired = self._lifecycle_lock.acquire(timeout=lock_budget)
        if not acquired:
            self.stop_pending = True
            if "lock" not in self.stop_pending_threads:
                self.stop_pending_threads.append("lock")
            print(f"[VoiceListener] 停止超时：生命周期锁获取等待超时 ({lock_budget:.3f}s)")
            return False

        try:
            if not self.is_listening and not self.stop_pending and self.check_stopped():
                return True

            self.is_listening = False
            self._stop_event.set()
            cancel = getattr(self, 'turn_cancelled', None)
            if cancel is not None:cancel.set()
            self._ready_event.set()

            # 2. 暂停与排空音频缓冲 (纯内存排空，杜绝阻塞主控线程)
            self.pause(drain_only=True)

            # 3. 硬件收尾统一登记管理：代次校验 + 线程化受控等待
            gen_to_teardown = self._session_generation

            def _managed_hw_teardown():
                if gen_to_teardown != self._session_generation:
                    return
                if getattr(self.controller, 'audio_connected', False):
                    try:
                        if hasattr(self.controller, 'enable_mic'):
                            self.controller.enable_mic(False)
                        if gen_to_teardown == self._session_generation:
                            self._update_board_led("off")
                    except Exception as ex:
                        print(f"[VoiceListener] 硬件收尾异常: {ex}")

            if not (self._teardown_thread and self._teardown_thread.is_alive()):
                self._teardown_thread = threading.Thread(
                    target=_managed_hw_teardown, daemon=True, name=f"hw_teardown_gen_{gen_to_teardown}"
                )
                self._teardown_thread.start()

            # 4. 全链路等待：按剩余总预算分配 join 时间（涵盖 process, worker, watchdog 以及 teardown）
            current = threading.current_thread()
            threads = [
                ('process', self._process_thread),
                ('worker', self._worker_thread),
                ('watchdog', self._watchdog_thread),
                ('teardown', self._teardown_thread),
                ('barge', getattr(self, '_barge_thread', None)),
            ]
            pending = []
            for name, th in threads:
                if th and th.is_alive():
                    if th == current:
                        # 当前线程自身发起 stop，不能 join 自身，必须记录为存活挂起
                        pending.append(name)
                    else:
                        remaining = max(0.0, deadline - time.monotonic())
                        if remaining > 0.0:
                            th.join(timeout=remaining)
                        if th.is_alive():
                            pending.append(name)

            if pending:
                self.stop_pending = True
                self.stop_pending_threads = pending
                print(f"[VoiceListener] 停止超时：部分工作/收尾仍在执行 ({pending})，标记为挂起状态")
                return False
            else:
                self.stop_pending = False
                self.stop_pending_threads = []
                self._process_thread = None
                self._worker_thread = None
                self._watchdog_thread = None
                self._teardown_thread = None
                return True
        finally:
            self._lifecycle_lock.release()

_voice_listener_instance: Optional[VoiceListener] = None

def get_voice_listener(callback: Optional[Callable[[str], None]] = None) -> VoiceListener:
    global _voice_listener_instance
    if _voice_listener_instance is not None and _voice_listener_instance.controller is not get_light_controller():
        if _voice_listener_instance.has_live_threads():
            raise RuntimeError("Previous voice listener is still active")
        _voice_listener_instance = None
    if _voice_listener_instance is None:
        _voice_listener_instance = VoiceListener(callback)
    elif callback is not None:
        _voice_listener_instance.callback = callback
    return _voice_listener_instance
