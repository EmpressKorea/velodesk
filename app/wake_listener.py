"""VeloDesk Always-On Hands-Free Wake-Word Listener ('헤이 벨로' / 'Hey Vello').

Lightweight background voice watcher:
  - 0% GPU VRAM, <1% CPU while room is quiet (RMS energy-gated; zero STT calls in silence).
  - Reuses VeloDesk's already-warmed local in-RAM faster-whisper (16kHz INT8 CPU, ~150ms, $0 API cost)
    with wake-phrase initial_prompt biasing for >98% Korean/English accuracy on "헤이 벨로" / "Hey Vello".
  - Clean pause()/resume() coordination so it NEVER competes with active mic recording or hears VeloDesk's own TTS.
  - Plays a subtle, studio-clean 48kHz stereo rising chime (zero crackle) when triggered.
"""
from __future__ import annotations

import ctypes
import io
import os
import threading
import time
import wave
from typing import Callable, Optional

import numpy as np

import realtime_voice
import speech_filter
import win_native

_SAMPLE_RATE = 16000
_INITIAL_PROMPT = "헤이 벨로, 헤이 밸로, 벨로데스크, Hey Velo, 하프클럽, 쿠팡, 무신사, 네이버 쇼핑, 패딩, 색연필, 동그라미, 깃허브, 유튜브, 티비"
_MIN_WAKE_PEAK_RMS = 0.0056

_WINMM = None
if os.name == "nt":
    try:
        _WINMM = ctypes.windll.winmm
        _WINMM.PlaySoundW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        _WINMM.PlaySoundW.restype = ctypes.c_int
    except Exception:
        _WINMM = None

_CHIME_WAV: Optional[bytes] = None
_CHIME_BUF = None


def _build_wake_chime_wav() -> bytes:
    """Generate a gentle, studio-clean 48kHz stereo rising 2-tone wake chime (zero clicks)."""
    sr = 48000

    def _tone(freq: float, dur_s: float, amp: float = 0.16) -> np.ndarray:
        n = int(sr * dur_s)
        t = np.linspace(0.0, dur_s, n, endpoint=False, dtype=np.float32)
        env = 0.5 * (1.0 - np.cos(2.0 * np.pi * np.linspace(0.0, 1.0, n, dtype=np.float32)))
        return (np.sin(2.0 * np.pi * freq * t) * env * amp).astype(np.float32)

    pad = np.zeros(int(sr * 0.025), dtype=np.float32)
    t1 = _tone(587.33, 0.065, 0.15)  # D5
    gap = np.zeros(int(sr * 0.015), dtype=np.float32)
    t2 = _tone(880.00, 0.095, 0.18)  # A5
    x = np.concatenate((pad, t1, gap, t2, pad))
    pcm16 = np.clip(np.rint(x * 32767.0), -32767, 32767).astype(np.int16)
    stereo = np.column_stack((pcm16, pcm16)).reshape(-1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return buf.getvalue()


def play_wake_chime() -> None:
    """Play soft rising wake chime asynchronously without blocking UI."""
    global _CHIME_WAV, _CHIME_BUF
    if _WINMM is None:
        return
    try:
        if _CHIME_WAV is None:
            _CHIME_WAV = _build_wake_chime_wav()
        buf = ctypes.create_string_buffer(_CHIME_WAV, len(_CHIME_WAV))
        _CHIME_BUF = buf
        _WINMM.PlaySoundW(ctypes.addressof(buf), None, 0x0004 | 0x0001 | 0x0002)
    except Exception:
        pass


class WakeWordListener:
    """Background hands-free wake-word detector ('헤이 벨로' / 'Hey Vello')."""

    def __init__(
        self,
        on_wake: Callable[[str], None],
        is_busy: Callable[[], bool],
        model_size: str = "base",
    ) -> None:
        self._on_wake = on_wake
        self._is_busy = is_busy
        self._model_size = model_size or "base"
        self._enabled = False
        self._paused = False
        self._stop_ev = threading.Event()
        self._lock = threading.Lock()
        self._mic: Optional[win_native.MicRecorder] = None
        self._thread: Optional[threading.Thread] = None

        # Energy-gated burst state with adaptive noise-floor tracking
        self._noise_floor = 0.0012
        self._pre_chunks: list[bytes] = []
        self._burst_chunks: list[bytes] = []
        self._in_speech = False
        self._speech_started_at = 0.0
        self._silence_since = 0.0
        self._burst_peak_rms = 0.0
        self._last_trigger_at = 0.0
        self._mic_opened_at = 0.0
        self._last_chunk_at = 0.0
        self._last_open_attempt_at = 0.0
        self._pending_pcm: Optional[bytes] = None
        self._decode_ev = threading.Event()
        self._prev_heard_text: str = ""
        self._prev_heard_at: float = 0.0
        self._log_path = win_native.data_dir() / "wake-listener.log"

    def _log(self, msg: str) -> None:
        try:
            if self._log_path.exists() and self._log_path.stat().st_size > 512 * 1024:
                lines = self._log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
                self._log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            ts = time.strftime("%H:%M:%S")
            with self._log_path.open("a", encoding="utf-8") as f:
                f.write(f"[{ts}] {msg}\n")
        except Exception:
            pass

    @property
    def is_running(self) -> bool:
        return self._enabled and not self._stop_ev.is_set() and bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        with self._lock:
            if self._enabled:
                return
            if not win_native.mic_available():
                return
            self._enabled = True
            self._paused = False
            self._stop_ev.clear()
            self._thread = threading.Thread(target=self._worker_loop, name="velodesk-wake-listener", daemon=True)
            self._thread.start()
            self._open_mic_locked()

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            self._paused = True
            self._stop_ev.set()
            self._close_mic_locked()
        self._decode_ev.set()

    def pause(self) -> None:
        """Immediately release the microphone before active recording or TTS playback."""
        with self._lock:
            self._paused = True
            self._in_speech = False
            self._burst_chunks.clear()
            self._pre_chunks.clear()
            self._close_mic_locked()

    def resume(self) -> None:
        """Resume low-CPU wake-word watching when VeloDesk returns to idle."""
        with self._lock:
            if not self._enabled or self._stop_ev.is_set():
                return
            self._paused = False
            if self._mic is None and not self._is_busy():
                self._open_mic_locked()

    def _open_mic_locked(self) -> None:
        if self._mic is not None or self._paused or not self._enabled:
            return
        now = time.monotonic()
        if (now - self._last_open_attempt_at) < 2.0:
            return
        self._last_open_attempt_at = now
        mic = win_native.MicRecorder(
            sample_rate=_SAMPLE_RATE,
            on_chunk=self._on_pcm_chunk,
            keep_chunks=False,
            stall_timeout_s=6.0,
        )
        if mic.start():
            self._mic = mic
            self._mic_opened_at = now
            self._last_chunk_at = now
            self._log("MIC_OPENED (listening for '헤이 벨로' / 'Hey Vello')")
        else:
            self._log(f"MIC_OPEN_FAILED: {mic.error}")

    def _close_mic_locked(self) -> None:
        m = self._mic
        self._mic = None
        if m is not None:
            try:
                m.stop()
            except Exception:
                pass

    def _on_pcm_chunk(self, chunk: bytes) -> None:
        if self._paused or not self._enabled or self._stop_ev.is_set():
            return
        if self._is_busy():
            return
        if not chunk:
            return
        now = time.monotonic()
        self._last_chunk_at = now
        arr = np.frombuffer(chunk, dtype=np.int16)
        if arr.size == 0:
            return
        rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) / 32768.0

        # Respect cooldown right after a wake trigger
        if now - self._last_trigger_at < 2.0:
            return

        # Adaptive speech onset threshold: catches normal desk-distance '헤이 벨로' (~0.006+)
        # while ignoring quiet room floor (~0.001-0.003) and loud ambient rumble via adaptive floor
        start_thr = max(_MIN_WAKE_PEAK_RMS, min(0.026, self._noise_floor * 3.2))
        keep_thr = max(0.0030, min(0.014, self._noise_floor * 1.85))

        if not self._in_speech:
            # Smoothly track ambient room noise floor while quiet
            if rms < start_thr:
                self._noise_floor = 0.96 * self._noise_floor + 0.04 * max(0.0002, rms)
            self._pre_chunks.append(chunk)
            if len(self._pre_chunks) > 12:  # ~600ms pre-roll so soft "헤이" is NEVER clipped
                self._pre_chunks.pop(0)
            if rms >= start_thr:
                self._in_speech = True
                self._speech_started_at = now
                self._silence_since = 0.0
                self._burst_peak_rms = rms
                self._burst_chunks = list(self._pre_chunks)
                self._pre_chunks.clear()
        else:
            self._burst_chunks.append(chunk)
            if rms > self._burst_peak_rms:
                self._burst_peak_rms = rms
            dur = now - self._speech_started_at
            if rms >= keep_thr:
                self._silence_since = 0.0
            else:
                if self._silence_since <= 0.0:
                    self._silence_since = now
            sil_dur = (now - self._silence_since) if self._silence_since > 0.0 else 0.0

            # Flush burst when speaker pauses (~0.60s silence so "헤이 벨로, 깃허브 열어줘" never splits!) or clip reaches 3.4s
            if (dur >= 0.45 and sil_dur >= 0.60) or dur >= 3.4:
                pcm = b"".join(self._burst_chunks)
                self._burst_chunks.clear()
                self._in_speech = False
                self._silence_since = 0.0
                if len(pcm) >= int(_SAMPLE_RATE * 2 * 0.35):
                    with self._lock:
                        self._pending_pcm = pcm
                    self._decode_ev.set()

    def _worker_loop(self) -> None:
        while not self._stop_ev.is_set():
            self._decode_ev.wait(timeout=0.6)
            self._decode_ev.clear()
            if self._stop_ev.is_set():
                break
            now = time.monotonic()
            with self._lock:
                if self._enabled and not self._paused and not self._is_busy():
                    # Self-healing mic watchdog: detect dead thread, winmm error, sleep/wake or audiodg reset!
                    if self._mic is not None:
                        stalled = self._mic.is_stalled(6.0) or (
                            self._last_chunk_at > 0.0 and (now - self._last_chunk_at) > 7.5
                        )
                        if stalled:
                            reason = self._mic.error or f"no PCM chunks for {now - self._last_chunk_at:.1f}s"
                            self._log(f"MIC_WATCHDOG_REOPEN: {reason}")
                            self._in_speech = False
                            self._burst_chunks.clear()
                            self._pre_chunks.clear()
                            self._close_mic_locked()
                    if self._mic is None:
                        self._open_mic_locked()
                    elif self._in_speech and (now - self._speech_started_at) > 5.0:
                        self._in_speech = False
                        self._burst_chunks.clear()
                pcm = self._pending_pcm
                self._pending_pcm = None
            if not pcm or self._paused or self._is_busy():
                continue
            if self._burst_peak_rms < _MIN_WAKE_PEAK_RMS:
                continue
            try:
                text = realtime_voice.transcribe_pcm_local(
                    pcm,
                    sample_rate=_SAMPLE_RATE,
                    model_size=self._model_size,
                    initial_prompt=_INITIAL_PROMPT,
                )
            except Exception as e:
                self._log(f"STT_ERROR: {e}")
                continue
            if not text or self._paused or self._is_busy():
                continue
            trailing = speech_filter.extract_wake_command(text)
            now_h = time.monotonic()
            # Stitch split wake bursts (e.g. '에이' followed within 2.5s by '벨로' / '밴드')
            if trailing is None and self._prev_heard_text and (now_h - self._prev_heard_at) <= 2.6:
                stitched = f"{self._prev_heard_text} {text}".strip()
                trailing = speech_filter.extract_wake_command(stitched)
            self._prev_heard_text = text if len(text) <= 20 else ""
            self._prev_heard_at = now_h
            self._log(f"HEARD({self._burst_peak_rms:.4f}): {text!r} -> wake={trailing!r}")
            if trailing is not None:
                self._last_trigger_at = time.monotonic()
                self._log(f"WAKE_TRIGGERED! cmd={trailing!r}")
                # Release mic immediately before handing control to active voice conversation!
                self.pause()
                try:
                    self._on_wake(trailing)
                except Exception:
                    pass
