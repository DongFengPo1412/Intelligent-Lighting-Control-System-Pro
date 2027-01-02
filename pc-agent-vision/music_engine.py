"""PCM music playback plus MIR features. No audio devices opened on import."""

import io
import math
import os
import threading
import time
import uuid
from pathlib import Path
from collections import deque
from urllib.parse import urlsplit
from urllib.request import urlopen
import numpy as np

from turn_scope import CommandCancelled, check_command, command_cancelled


class MusicFeatures:
    def __init__(self, sample_rate=16000, size=1024):
        self.sample_rate = sample_rate
        self.size = size
        self.frequencies = np.fft.rfftfreq(size, 1 / sample_rate)
        # Snap log edges to disjoint FFT bins. At 16 kHz / 1024 the
        # nominal 20–29 Hz interval contains no bin. Reserve one per band.
        edges = np.searchsorted(self.frequencies, np.geomspace(20, sample_rate / 2, 17))
        if edges[-1] - edges[0] < 16:
            raise ValueError("Not enough FFT bins for 16 bands")
        for i in range(1, 16):
            edges[i] = min(max(edges[i], edges[i - 1] + 1), edges[-1] - (16 - i))
        self.band_edges = edges
        self.previous = np.zeros(size // 2 + 1)
        self.flux_history = deque(maxlen=43)
        self.onsets = deque(maxlen=12)
        self.last_onset = -10.0

    def analyze(self, samples, now):
        data = np.asarray(samples, dtype=np.float64)
        if data.shape != (self.size,) or not np.isfinite(data).all():
            raise ValueError("Invalid analysis frame")
        spectrum = np.abs(np.fft.rfft(data * np.hanning(self.size)))
        norm = spectrum / (np.linalg.norm(spectrum) + 1e-12)
        flux = float(np.maximum(0, norm - self.previous).sum())
        self.previous = norm
        rms = float(np.sqrt(np.mean(data * data)))
        baseline = float(np.median(self.flux_history)) if self.flux_history else 0
        onset = (
            rms > 0.01
            and flux > max(0.2, baseline * 1.5)
            and now - self.last_onset > 0.15
        )
        self.flux_history.append(flux)
        if onset:
            self.last_onset = now
            self.onsets.append(now)
        intervals = np.diff(self.onsets)
        valid = intervals[(intervals >= 0.25) & (intervals <= 2)]
        tempo = float(np.clip(60 / np.median(valid), 30, 240)) if len(valid) else 120.0
        bands = np.array([
            spectrum[lo:hi].mean() for lo, hi in zip(self.band_edges, self.band_edges[1:])
        ])
        peak = max(1e-8, float(bands.max()))
        levels = np.rint(np.log1p(9 * bands / peak) / np.log(10) * 15).astype(int)
        return dict(
            energy=float(np.clip(rms * 4, 0, 1)),
            flux=float(np.clip(flux / 5, 0, 1)),
            onset=bool(onset),
            tempo=tempo,
            beat_phase=float(((now - self.last_onset) * tempo / 60) % 1),
            centroid=float(np.sum(self.frequencies * spectrum) / max(1e-8, spectrum.sum())),
            bands=levels.tolist(),
        )


# Owner's Lemon listening comparison: M2 at hardware volume 100%.
DEFAULT_MUSIC_GAIN = 0.20
DEFAULT_MUSIC_HIGHPASS_HZ = 155.0
DEFAULT_MUSIC_DIGITAL_CEILING = 0.82


class SpeakerAudioProcessor:
    """Explicit, continuous digital speaker pre-processing chain.

    Maintains separate responsibility from ESP32 hardware output volume (0..100%).
    All gains follow the same linear filter + gain + digital-ceiling chain without
    gain-specific filter bypasses or automatic loudness maximization.
    """

    def __init__(
        self,
        gain=DEFAULT_MUSIC_GAIN,
        highpass_hz=DEFAULT_MUSIC_HIGHPASS_HZ,
        max_ceiling=DEFAULT_MUSIC_DIGITAL_CEILING,
        sample_rate=16000,
    ):
        self.gain = float(gain)
        if not math.isfinite(self.gain) or not 0 < self.gain <= 5.0:
            raise ValueError("Music digital gain must be in (0, 5.0]")
        self.highpass_hz = float(highpass_hz) if highpass_hz else 0.0
        self.max_ceiling = float(max_ceiling)
        if not math.isfinite(self.max_ceiling) or not 0 < self.max_ceiling <= 0.99:
            raise ValueError("max_ceiling must be in (0, 0.99]")
        self.sample_rate = int(sample_rate)
        self._zi = None
        if self.highpass_hz > 0:
            import scipy.signal

            self._b_hp, self._a_hp = scipy.signal.butter(
                2, self.highpass_hz / (self.sample_rate / 2.0), btype="high"
            )
            self._zi = np.zeros(max(len(self._a_hp), len(self._b_hp)) - 1, dtype=np.float64)
        else:
            self._b_hp, self._a_hp = None, None

    def reset(self):
        if self._zi is not None:
            self._zi[:] = 0.0

    def process_chunk(self, pcm_bytes, reference_peak=None):
        if not pcm_bytes:
            return b""
        s = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float64) / 32768.0
        in_peak = float(np.max(np.abs(s))) if s.size else 0.0
        if self._b_hp is not None:
            import scipy.signal
            hp, self._zi = scipy.signal.lfilter(self._b_hp, self._a_hp, s, zi=self._zi)
        else:
            hp = s

        peak = float(np.max(np.abs(hp))) if hp.size else 0.0
        ref_peak = float(reference_peak) if reference_peak is not None else peak
        if ref_peak <= 0.0:
            return np.zeros(len(hp), dtype="<i2").tobytes()
        if reference_peak is not None:
            scale = min(self.gain, self.max_ceiling / ref_peak)
        else:
            # Cap transient HPF step overshoot so output peak stays <= min(max_ceiling, in_peak * gain).
            allowed_peak = min(self.max_ceiling, max(in_peak * self.gain, 1e-12)) if in_peak > 0 else self.max_ceiling
            scale = min(self.gain, allowed_peak / ref_peak)
        out = hp * scale
        return (np.clip(out, -self.max_ceiling, self.max_ceiling) * 32767.0).astype("<i2").tobytes()


def process_speaker_audio(
    pcm_bytes,
    gain=DEFAULT_MUSIC_GAIN,
    highpass_hz=DEFAULT_MUSIC_HIGHPASS_HZ,
    max_ceiling=DEFAULT_MUSIC_DIGITAL_CEILING,
):
    """Keep the owner's existing linear music chain as the listening baseline.

    Gain and bass cutoff can be compared independently; do not change the
    processing algorithm without a successful physical listening comparison.
    """
    processor = SpeakerAudioProcessor(
        gain=gain,
        highpass_hz=highpass_hz,
        max_ceiling=max_ceiling,
        sample_rate=16000,
    )
    return processor.process_chunk(pcm_bytes)


def decode_audio(raw):
    import soundfile as sf
    from scipy.signal import resample_poly

    source = str(raw) if isinstance(raw, Path) else io.BytesIO(raw)
    try:
        with sf.SoundFile(source) as audio:
            rate = audio.samplerate
            if not 1 <= audio.frames <= rate * 1800 or not 8000 <= rate <= 192000:
                raise ValueError("Music duration/rate outside limits")
            data = audio.read(dtype="float32", always_2d=True)
    except RuntimeError:
        return decode_av(raw)
    mono = data.mean(axis=1)
    if rate != 16000:
        divisor = math.gcd(rate, 16000)
        mono = resample_poly(mono, 16000 // divisor, rate // divisor)
    return (np.clip(mono, -1, 1) * 32767).astype("<i2").tobytes()


def decode_av(raw):
    """Fallback for AAC/M4A and formats unavailable in installed libsndfile."""
    import av

    source = str(raw) if isinstance(raw, Path) else io.BytesIO(raw)
    chunks, count = [], 0
    try:
        with av.open(source) as container:
            if not container.streams.audio:
                raise ValueError("文件中没有音轨。")
            stream = container.streams.audio[0]
            # A partially written container may list a stream without a decoder.
            if stream.codec_context is None:
                raise ValueError("音频无法解码，请换一首歌或检查文件。")
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(stream):
                for output in resampler.resample(frame):
                    count += output.samples
                    if count > 16000 * 1800:
                        raise ValueError("歌曲不能超过 30 分钟。")
                    chunks.append(output.to_ndarray().astype("<i2").tobytes())
            for output in resampler.resample(None):
                count += output.samples
                chunks.append(output.to_ndarray().astype("<i2").tobytes())
    except (av.error.FFmpegError, OSError, EOFError) as exc:
        # PyAV format errors may include the local file path.
        raise ValueError("音频无法解码，请换一首歌或检查文件。") from exc
    if not 0 < count <= 16000 * 1800:
        raise ValueError("Music duration outside limits")
    return b"".join(chunks)


class _PlaybackAttempt(threading.Event):
    """The existing cancellation token also bounds progress for this attempt only."""

    def __init__(self):
        super().__init__()
        self.sent_bytes = None
        self.request_id = uuid.uuid4().hex
        self.progress = threading.Event()
        self.end_fallback = None  # Installed only if the queue monitor cannot start.

    def record_sent(self, size):
        self.sent_bytes = (self.sent_bytes or 0) + size
        if size and not self.progress.is_set():
            self.progress.set()


class MusicPlayer:
    def __init__(self, controller):
        self.controller = controller
        self.cancel = _PlaybackAttempt()
        self.thread = None
        self.error = None
        self.features = {}
        self.analysis_stats = {}
        self.running = False
        self.visual_fluid = True
        self.gain = float(os.environ.get("KURISU_MUSIC_GAIN", str(DEFAULT_MUSIC_GAIN)))
        self.highpass_hz = float(os.environ.get("KURISU_MUSIC_HIGHPASS_HZ", str(DEFAULT_MUSIC_HIGHPASS_HZ)))
        self.digital_ceiling = DEFAULT_MUSIC_DIGITAL_CEILING
        if not math.isfinite(self.gain) or not 0 < self.gain <= 5.0:
            raise ValueError("KURISU_MUSIC_GAIN must be in (0, 5.0]")
        if not math.isfinite(self.highpass_hz) or not 60 <= self.highpass_hz <= 400:
            raise ValueError("KURISU_MUSIC_HIGHPASS_HZ must be in 60..400 Hz")
        self.duration = 0.0
        self._position = 0.0
        self._start_offset = 0.0
        self._full_pcm = b""
        self.paused = False
        self._explicit_stop = False
        self.stop_pending = False
        self.operations = threading.RLock()
        # Serialize the microphone handoff only. Never hold this across a join
        # or while waiting for the recognizer to finish a turn.
        self.capture_lock = threading.RLock()
        # Keep display writes independent of stop/join and frame telemetry.
        # The simulator already serializes commands under its own reentrant lock.
        hub = getattr(controller, "_vision_hub", None)
        self.display_lock = getattr(hub, "display_lock", None) or getattr(controller, "_sim_lock", None) or threading.RLock()
        self.display_owner = None
        self.controller._music_player = self

    def play(self, raw, fluid=True):
        with self.operations:
            return self._play(raw, fluid)

    def play_file(self, path, fluid=True, *, automatic=False):
        with self.operations:
            return self._play(Path(path), fluid, automatic=automatic)

    @property
    def position(self):
        clock = getattr(self.controller, "playback_started_at", None)
        if not self.running or not clock:
            return self._position
        elapsed = max(0.0, time.monotonic() - clock)
        # The transport clock can keep ticking while a packet is being retried.
        sent = self.cancel.sent_bytes
        if sent is not None:
            elapsed = min(elapsed, sent / 32000)
        return min(self.duration, self._start_offset + elapsed)

    def _play(self, raw, fluid=True, start_offset=0.0, _decoded_pcm=None, *, automatic=False):
        if type(fluid) is not bool:
            raise ValueError("Music visual must be fluid or spectrum")
        check_command()
        pcm = _decoded_pcm if _decoded_pcm is not None else decode_audio(raw)
        # Decode can outlive its web/voice request. Do not stop the current track.
        check_command()
        self._stop(keep_paused=True)
        duration = len(pcm) / 32000
        start_offset = min(duration, max(0.0, float(start_offset)))
        start_sample = min(len(pcm) // 2, max(0, int(round(start_offset * 16000))))
        listener = getattr(self.controller, "_voice_listener", None)
        resume_listener = None
        ready = threading.Event()
        cancel = _PlaybackAttempt()

        committed = False

        def play_when_ready():
            ready.wait()
            if self.cancel is cancel and committed:
                try:
                    self._run(pcm, resume_listener, start_sample)
                finally:
                    with self.display_lock:
                        fallback = cancel.end_fallback
                        cancel.end_fallback = None
                    if fallback is not None and not cancel.is_set() and not self.paused:
                        fallback(cancel)

        # Keep the previous PCM, position, visual and cancelled worker together
        # until a replacement thread actually exists.
        worker = threading.Thread(target=play_when_ready, daemon=True)
        try:
            with self.capture_lock:
                check_command()
                if listener and listener.is_listening:
                    if hasattr(listener, "prepare_music"):
                        listener.prepare_music()
                    if not listener.is_paused:
                        resume_listener = listener
                        listener.pause()
                worker.start()
                # No display change until a worker exists. A rejected command
                # releases the waiting worker without publishing or sending PCM.
                with self.display_lock:
                    check_command()
                    # A queue transition needs no mode write. Another client or a
                    # lost ACK can leave our local ownership token out of date.
                    # Carry it only for the board-checked restore at queue end.
                    if not automatic and not self.controller.set_mode(30 if fluid else 15):
                        raise ConnectionError("Board rejected music mode")
                    check_command()
                    # The worker cannot send PCM until committed. Keep the paused
                    # source by reference across the capture handoff, including
                    # when a replacement track is cancelled before its first send.
                    paused_source = None
                    if self.paused and self._full_pcm:
                        paused_source = (
                            self._full_pcm, self.duration, self._position, self._start_offset,
                            self.visual_fluid, self.features, self.analysis_stats, self.error,
                            self.cancel, self.thread,
                        )
                    owns_display = not automatic or self.display_owner is self.cancel
                    self.display_owner = cancel if owns_display else None
                    self.thread = worker
                    self._full_pcm = pcm
                    self.cancel = cancel
                    self._explicit_stop = self.paused = False
                    self.error = None
                    self.features = {}
                    self.duration = duration
                    self._start_offset = self._position = start_offset
                    self.analysis_stats = dict(frames=0, skipped_frames=0, max_dispatch_lag_ms=0)
                    self.visual_fluid = fluid
                    self.running = True
        except Exception:
            ready.set()
            if worker.is_alive():
                worker.join()
            self.controller._music_wake_active = False
            if resume_listener and resume_listener.is_listening:
                resume_listener.resume()
            raise

        try:
            if hasattr(self.controller, "playback_started_at"):
                self.controller.playback_started_at = None
            if resume_listener and getattr(listener, "music_wake_ready", False):
                listener.resume()
        except Exception as exc:
            # The library must still publish the track this worker will play.
            self.error = str(exc)
        # Resuming capture can block after the board ACK. A superseded
        # request must not release its worker or install a queue watcher.
        if command_cancelled():
            with self.capture_lock, self.display_lock:
                cancel.set()
                if self.display_owner is cancel:
                    self.display_owner = None
                suspended = False
                if self.cancel is cancel:
                    self.running = False
                    if paused_source is not None and not self._explicit_stop:
                        (
                            self._full_pcm, self.duration, self._position, self._start_offset,
                            self.visual_fluid, self.features, self.analysis_stats, self.error,
                            self.cancel, self.thread,
                        ) = paused_source
                        self.paused = True
                    else:
                        self._full_pcm = b""
                        self._position = self.duration = self._start_offset = 0.0
                    self.controller._music_wake_active = False
                    suspended = listener and getattr(listener, "_music_suspended", False)
            ready.set()
            worker.join()
            if suspended:
                listener.finish_music()
            elif resume_listener and resume_listener.is_listening and resume_listener.is_paused:
                resume_listener.resume()
            raise CommandCancelled("Playback request superseded")
        committed = True
        ready.set()

    def pause(self):
        with self.operations:
            # Finish an outstanding stop without turning it into a new pause.
            if self.stop_pending and self._explicit_stop:
                self._stop()
                return None
            if not self.running and (not self.stop_pending or not self._full_pcm):
                if self.paused and self._full_pcm:
                    return self._position
                raise ValueError("当前没有正在播放的音乐。")
            pos = self.position
            attempt = self.cancel
            try:
                self._stop(keep_paused=True)
            except ConnectionError:
                # The local worker has exited. Keep a user's pause even at
                # zero or EOF, but leave the device drain pending for retry.
                if self.cancel is attempt and self.stop_pending and not self._explicit_stop:
                    self._position = pos
                    self.paused = True
                raise
            self._position = pos
            self.paused = True
            return self._position

    def resume(self):
        with self.operations:
            if self.running and not self.stop_pending:
                return self.position
            if not self._full_pcm:
                raise ValueError("当前没有可恢复播放的音乐。")
            offset = (
                self._position
                if (self.paused and 0.0 <= self._position < self.duration)
                else 0.0
            )
            self._play(
                None,
                fluid=self.visual_fluid,
                start_offset=offset,
                _decoded_pcm=self._full_pcm,
            )
            return self._position

    def seek(self, position_seconds):
        with self.operations:
            pos = float(position_seconds)
            if not math.isfinite(pos) or pos < 0:
                raise ValueError("拖动进度无效。")
            if not self._full_pcm or self.duration <= 0:
                raise ValueError("当前没有可定位进度的音乐。")
            target = min(max(0.0, self.duration - 0.05), max(0.0, pos))
            if self.running or not self.paused:
                self._play(
                    None,
                    fluid=self.visual_fluid,
                    start_offset=target,
                    _decoded_pcm=self._full_pcm,
                )
            else:
                if self.stop_pending:
                    self._stop(keep_paused=True)
                self._position = target
                self._start_offset = target
            return self._position

    def play_url(self, url, fluid=True):
        if not isinstance(url, str):
            raise ValueError("Audio URL must be a string")
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Use a direct HTTP(S) audio URL")
        with urlopen(url, timeout=15) as response:
            raw = response.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024:
            raise ValueError("Music file exceeds 20 MiB")
        self.play(raw, fluid)

    def _run(self, pcm, resume_listener, start_sample=0):
        self.running = True
        analysis_stop = threading.Event()
        # A transport call may return after the bounded join. Only this attempt
        # can publish MIR results, and no transport I/O runs under this lock.
        analysis_lock = threading.Lock()
        attempt = self.cancel
        stats = self.analysis_stats
        has_clock = hasattr(self.controller, "playback_started_at")
        if has_clock:
            self.controller.playback_started_at = None

        def transmit(f):
            if self.visual_fluid:
                return self.controller.music_features(
                    f["energy"],
                    f["flux"],
                    f["onset"],
                    f["tempo"],
                    f["beat_phase"],
                    bands=f["bands"],
                )
            return self.controller.send_raw(
                "f," + str(int(f["onset"])) + "," + ",".join(map(str, f["bands"]))
            )

        def analyze():
            try:
                engine = MusicFeatures()
                samples = np.frombuffer(pcm, dtype="<i2").astype(float) / 32768
                start = time.monotonic()
                if has_clock:
                    while self.controller.playback_started_at is None:
                        if attempt.wait(0.005) or analysis_stop.is_set():
                            return
                    start = self.controller.playback_started_at
                base_offset = (start_sample // 512) * 512
                next_offset = base_offset
                while not (attempt.is_set() or analysis_stop.is_set()):
                    wait = start + (next_offset - base_offset) / 16000 - time.monotonic()
                    if wait > 0 and attempt.wait(wait):
                        break
                    # Use the current audio window instead of replaying stale
                    # FFT frames when ACKs or the UI temporarily take longer.
                    offset = max(
                        next_offset,
                        base_offset + int(max(0, time.monotonic() - start) * 16000) // 512 * 512,
                    )
                    if offset + engine.size > len(samples):
                        break
                    stats["skipped_frames"] += (
                        offset - next_offset
                    ) // 512
                    f = engine.analyze(
                        samples[offset : offset + engine.size], offset / 16000
                    )
                    f["audio_time"] = offset / 16000
                    if analysis_stop.is_set() or attempt.is_set():
                        return
                    acknowledged = transmit(f)
                    with analysis_lock:
                        if analysis_stop.is_set() or attempt.is_set():
                            return
                        if not acknowledged:
                            self.error = "Music visual command not acknowledged"
                            break
                        lag = max(0, (time.monotonic() - start - (offset - base_offset) / 16000) * 1000)
                        stats["frames"] += 1
                        stats["max_dispatch_lag_ms"] = max(stats["max_dispatch_lag_ms"], lag)
                        self.features = f
                    next_offset = offset + 512
            except Exception as exc:
                with analysis_lock:
                    if not analysis_stop.is_set() and not attempt.is_set():
                        self.error = str(exc)

        worker = None
        confirmed = False
        remaining_bytes = len(pcm) - start_sample * 2
        try:
            analysis = threading.Thread(target=analyze, daemon=True)
            analysis.start()
            worker = analysis
            # Music masters are much louder than the accepted speech/chime
            # baseline. Keep speaker headroom without weakening MIR features.
            rem_pcm = pcm[start_sample * 2 :] if start_sample > 0 else pcm
            speaker_pcm = process_speaker_audio(
                rem_pcm, gain=self.gain, highpass_hz=self.highpass_hz, max_ceiling=self.digital_ceiling
            ) if rem_pcm else b""
            if speaker_pcm and not self.cancel.is_set():
                confirmed = self.controller.play_audio_pcm(speaker_pcm, cancelled=self.cancel)
                if not confirmed and not self.cancel.is_set():
                    self.error = "PCM playback not confirmed"
            if getattr(self.controller, "port", None) == "SIMULATION":
                self.cancel.wait(len(rem_pcm) / 32000)
        except Exception as exc:
            self.error = str(exc) or "PCM playback failed"
        finally:
            self.cancel.progress.set()
            final_position = self.position
            with analysis_lock:
                analysis_stop.set()
            if worker is not None:
                worker.join(timeout=3)
            quiet = dict(
                energy=0,
                flux=0,
                onset=False,
                tempo=self.features.get("tempo", 120),
                beat_phase=0,
                bands=[0] * 16,
            )
            try:
                if not transmit(quiet) and not self.cancel.is_set():
                    self.error = "Music visual stop not acknowledged"
            except Exception as exc:
                if not self.cancel.is_set():
                    self.error = str(exc)
            sent = self.cancel.sent_bytes or 0
            if self.cancel.is_set():
                self._position = final_position
                self.paused = not self._explicit_stop and 0.0 < final_position < self.duration
            elif not confirmed and sent < remaining_bytes:
                # A partial Wi-Fi send can leave samples queued on the board.
                # Fence and drain them before taking a new playback baseline.
                if sent and getattr(self.controller, "_network_audio", None) is not None:
                    self.stop_pending = True
                # A failed connection leaves the original seek point intact.
                self._position = final_position if sent else self._start_offset
                self.paused = True
            else:
                # After a full send, a missing board ACK remains an error. The
                # queue must not advance or automatically replay those samples.
                self._position = self.duration
                self.paused = False
            quiet["audio_time"] = self._position
            self.features = quiet
            with self.capture_lock:
                self.running = False
                self.controller._music_wake_active = False
                listener = getattr(self.controller, "_voice_listener", None)
                suspended = listener and getattr(listener, "_music_suspended", False)
            if suspended:
                listener.finish_music()
            elif resume_listener and resume_listener.is_listening:
                resume_listener.resume()

    def stop(self, *, forget=False, keep_paused=False):
        with self.operations:
            try:
                self._stop(keep_paused=keep_paused and not forget)
            finally:
                if forget:
                    # A transport failure must not leave the old library resumable.
                    self._full_pcm = b""
                    self.paused = False
                    self.duration = self._position = self._start_offset = 0.0
                    if not self.stop_pending:
                        self.error = None
                    self.features, self.analysis_stats = {}, {}

    def interrupt_for_wake(self, attempt):
        # The listener owns its recognition lock. A manual stop can already be
        # joining a worker that needs that lock in finish_music(). Never wait
        # for operations or join the worker from this callback.
        if not self.operations.acquire(blocking=False):
            return False
        try:
            if attempt is not self.cancel or attempt.is_set() or not self.running:
                return False
            retry = self._cancel_playback(keep_paused=True, active=True)
            self._confirm_stop(retry)
            return True
        finally:
            self.operations.release()

    def _cancel_playback(self, keep_paused, active):
        retry = self.stop_pending
        if active and getattr(self.controller, "port", None) != "SIMULATION":
            self.stop_pending = True
        # A failed drain during resume, seek or replacement must retain the
        # original stop intent until a new attempt actually takes over.
        self._explicit_stop = not keep_paused or (retry and self._explicit_stop)
        if not keep_paused:
            self.paused = False
        self.cancel.set()
        client = getattr(self.controller, "_network_audio", None)
        if active and getattr(client, "cancelled", None):
            client.cancelled.set()
        cancel = getattr(self.controller, "playback_cancel", None)
        if active and cancel:
            cancel.set()
        return retry

    def _stop(self, keep_paused=False):
        retry = self._cancel_playback(keep_paused, self.running)
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=4)
        if self.thread and self.thread.is_alive():
            self.error = "Previous music playback has not stopped"
            raise RuntimeError(self.error)
        self.running = False
        self._confirm_stop(retry)

    def _confirm_stop(self, retry):
        if not self.stop_pending:
            return
        # The worker may have opened Wi-Fi while we were joining it. A failed
        # drain remains outstanding even after the local worker has exited.
        client = getattr(self.controller, "_network_audio", None)
        try:
            if client is not None:
                if retry and getattr(client, "connected", None) is False:
                    client.connect()
                confirmed = client.abort()
            else:
                confirmed = self.controller.send_json({"cmd": "audio_abort"})
        except (OSError, RuntimeError, ValueError) as exc:
            self.error = f"设备未确认音乐停止：{exc}"
            raise ConnectionError(self.error) from exc
        if not confirmed:
            self.error = "设备未确认音乐停止，请检查连接后重试。"
            raise ConnectionError(self.error)
        self.stop_pending = False
        self.error = None
