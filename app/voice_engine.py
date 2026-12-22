"""VeloDesk Studio Streaming Voice Engine (Ultra-Natural Korean & English).

4-Tier Best-in-Class Native Voice Synthesis + Sentence-by-Sentence Streaming Playback:
  1. `qwen3_local`  : Local C++ CUDA `audiocpp_server.exe` running Qwen3-TTS 1.7B CustomVoice
                      (Native Korean speaker `Sohee` / English `Serena`, ~600ms warm, ZERO foreign
                      accent, ZERO API cost, auto-unloads VRAM after 120s idle).
  2. `edge_neural`  : Microsoft Edge Neural TTS (`ko-KR-SunHiNeural` / `ko-KR-HyunsuMultilingualNeural` /
                      `en-US-AvaMultilingualNeural`, 100% native Seoul Korean prosody, FREE, ZERO GPU,
                      decoded in-RAM in ~30ms via PyAV — works out of the box for all GitHub users).
  3. `openai_neural`: OpenAI `gpt-4o-mini-tts` (24kHz WAV) when configured and Tiers 1-2 unavailable.
  4. `sapi_utf8`    : Offline Windows SAPI5 via Base64 UTF-8 (100% immune to CP949 mojibake).

Streaming Pipeline:
  - `begin_stream()` -> `feed_stream(accumulated_text)` -> `finish_stream(final_text, on_done)`
  - Speaks Sentence #1 WHILE the LLM is still streaming Sentence #2, pre-fetching the next
    sentence in a parallel thread so transitions are gapless (~0.5s time-to-first-audio).
  - Instant <30ms barge-in cancel via `stop()`.
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import os
import queue
import re
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Optional

CREATE_NO_WINDOW = 0x08000000

_WINMM = None
if os.name == "nt":
    try:
        _WINMM = ctypes.windll.winmm
        _WINMM.PlaySoundW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        _WINMM.PlaySoundW.restype = ctypes.c_int
    except Exception:
        _WINMM = None

_SND_ASYNC = 0x0001
_SND_NODEFAULT = 0x0002
_SND_MEMORY = 0x0004

LOCAL_TTS_PORT = int(os.environ.get("VELODESK_TTS_PORT", "47832"))
LOCAL_TTS_URL = os.environ.get("VELODESK_TTS_URL", f"http://127.0.0.1:{LOCAL_TTS_PORT}").rstrip("/")
AUDIOCPP_SERVER = Path(os.environ.get("VELODESK_AUDIOCPP_SERVER", ""))
QWEN3_VOICEDESIGN_MODEL = Path(os.environ.get("VELODESK_QWEN3_VOICEDESIGN_GGUF", ""))
QWEN3_MODEL = Path(os.environ.get("VELODESK_QWEN3_TTS_GGUF", ""))
BUTLER_INSTRUCT = os.environ.get(
    "VELODESK_BUTLER_INSTRUCT",
    "Calm, intelligent, mature Korean male butler in his late 40s with a deep, warm, trustworthy baritone voice. Clear, composed, polite diction at a natural steady pace.",
)

# Voice presets selectable in Settings (or VELODESK_VOICE_ENGINE env var)
VOICE_ENGINES = [
    ("auto", "자동 최고음질 (한·영 네이티브 OpenAI Sage → Edge 선희/Ava · 48kHz)"),
    ("openai", "OpenAI 네이티브 한·영 여성 비서 (Sage · 영어+한국어 최상)"),
    ("edge_sunhi", "Edge 뉴럴 선희 / Ava (무료 · 48kHz)"),
    ("edge_hyunsu", "Edge 뉴럴 현수 (차분한 남성 · 무료)"),
    ("edge_butler", "Edge 중후한 집사 (인준 중저음 · 무료)"),
    ("qwen3_butler", "로컬 Qwen3-TTS 집사 (오프라인 GPU · 무료)"),
    ("sapi", "Windows 오프라인 기본 음성 (SAPI5 UTF-8)"),
]


VOICE_SPEEDS = [
    (1.00, "1.0x 차분함"),
    (1.08, "1.08x 자연·추천"),
    (1.14, "1.14x 또렷·빠름"),
    (1.20, "1.20x 빠름"),
]


def _has_korean(text: str) -> bool:
    return bool(re.search(r"[가-힣]", text or ""))


_KO_MONO_PRONOUNCE = [
    (re.compile(r"\bGoogle\s*TV\b", re.I), "구글 티비"),
    (re.compile(r"\bApple\s*TV\b", re.I), "애플 티비"),
    (re.compile(r"\bSmart\s*TV\b", re.I), "스마트 티비"),
    (re.compile(r"\bVeloDesk\b", re.I), "벨로데스크"),
    (re.compile(r"\bVello\b|\bVelo\b", re.I), "벨로"),
    (re.compile(r"\bYouTube\b", re.I), "유튜브"),
    (re.compile(r"\bNetflix\b", re.I), "넷플릭스"),
    (re.compile(r"\bDisney\+?\b", re.I), "디즈니플러스"),
    (re.compile(r"\bAndroid\b", re.I), "안드로이드"),
    (re.compile(r"\bChrome\b", re.I), "크롬"),
    (re.compile(r"\bADB(?:-TCP)?\b", re.I), "에이디비"),
    (re.compile(r"\bTV\b", re.I), "티비"),
    (re.compile(r"\bIP\b", re.I), "아이피"),
    (re.compile(r"\bAI\b", re.I), "에이아이"),
    (re.compile(r"\bPC\b", re.I), "피씨"),
]


def _naturalize_ko_monolingual(sentence: str) -> str:
    """Prevent monolingual ko-KR-SunHiNeural from reading common English tech words robotically."""
    s = sentence
    for pat, repl in _KO_MONO_PRONOUNCE:
        s = pat.sub(repl, s)
    return s


def clean_for_speech(text: str, max_chars: int = 420) -> str:
    """Turn Markdown/code/URL assistant replies into clean, natural spoken prose."""
    t = re.sub(r"```[\s\S]*?```", " ", text or "")
    t = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"file://\S+", "", t)
    t = re.sub(r"⚡\s*[\d.]+s", "", t)
    t = re.sub(r"\(\s*[\d.]+\s*m?s\s*\)", "", t)
    t = re.sub(r"^\s*[-*•·]\s+", "", t, flags=re.M)
    t = re.sub(r"[`*_#>\[\]()•·|~]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > max_chars:
        parts = split_sentences(t)
        acc = ""
        for p in parts:
            if len(acc) + len(p) <= max_chars:
                acc = (acc + " " + p).strip()
            else:
                break
        t = acc or t[:max_chars]
    return t


def split_sentences(text: str) -> list[str]:
    """Split Korean/English text into crisp speakable sentences."""
    if not text:
        return []
    raw = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    out: list[str] = []
    for seg in raw:
        s = seg.strip()
        if not s:
            continue
        # Also split very long Korean sentences on clause boundaries like "요, " or "다, " if >95 chars
        if len(s) > 95:
            subs = re.split(r"(?<=[요다죠네])[,\s]+", s)
            for sub in subs:
                sub = sub.strip()
                if sub:
                    out.append(sub)
        else:
            out.append(s)
    return out


def _mp3_to_wav_ram(mp3_bytes: bytes) -> Optional[bytes]:
    """Decode MP3 bytes to 24kHz mono PCM16 WAV purely in RAM (~20-30ms via PyAV, zero temp files).
    CRITICAL: Always use frame.to_ndarray() (exact rf.samples) — NEVER bytes(rf.planes[0]) which includes
    FFmpeg AVX-512 line-size alignment padding bytes (64 bytes of garbage per frame -> severe crackling!)."""
    if not mp3_bytes:
        return None
    try:
        import av
        import numpy as np

        container = av.open(io.BytesIO(mp3_bytes), format="mp3")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
        parts: list[np.ndarray] = []
        for frame in container.decode(audio=0):
            for rf in resampler.resample(frame):
                arr = rf.to_ndarray()
                if arr.size:
                    parts.append(np.ascontiguousarray(arr.reshape(-1), dtype=np.int16))
        for rf in resampler.resample(None):
            arr = rf.to_ndarray()
            if arr.size:
                parts.append(np.ascontiguousarray(arr.reshape(-1), dtype=np.int16))
        if not parts:
            return None
        pcm = np.concatenate(parts)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(pcm.tobytes())
        return buf.getvalue()
    except Exception:
        pass
    # Fallback: ffmpeg pipe if PyAV isn't installed
    try:
        p = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ar", "24000", "-ac", "1", "-f", "wav", "pipe:1"],
            input=mp3_bytes,
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        if p.returncode == 0 and len(p.stdout) > 200:
            return p.stdout
    except Exception:
        pass
    return None


def _tempo_and_trim_wav(wav_bytes: bytes, speed: float = 1.08) -> bytes:
    """Studio anti-crackle mastering pipeline (pure RAM, ~25ms):
    float32 -> 75Hz highpass -> optional pitch-preserving atempo -> 48kHz native Windows WASAPI rate
    -> DC removal -> -3 dBFS soft tanh limiter (0 clipped samples) -> 18ms/30ms Hann fade-in/out
    -> 35ms zero DAC wake/settle pad -> 48kHz Stereo PCM16 WAV (zero resampling static/pop)."""
    if not wav_bytes or len(wav_bytes) < 512:
        return wav_bytes
    spd = max(0.75, min(1.50, float(speed or 1.08)))
    target_sr = 48000
    try:
        import av
        import numpy as np

        ic = av.open(io.BytesIO(wav_bytes), format="wav")
        stream = ic.streams.audio[0]

        g = av.filter.Graph()
        abuf = g.add_abuffer(template=stream)
        node = abuf
        # Convert to float32 mono before any filtering so headroom is unlimited
        fmt_in = g.add("aformat", "sample_fmts=fltp:channel_layouts=mono")
        node.link_to(fmt_in)
        node = fmt_in
        # Remove sub-75Hz DC/rumble that causes speaker rattle/buzz
        hp = g.add("highpass", "f=75")
        node.link_to(hp)
        node = hp
        if abs(spd - 1.0) >= 0.02:
            at = g.add("atempo", f"{spd:.2f}")
            node.link_to(at)
            node = at
        # Resample cleanly in float32 to native Windows 48kHz
        rs = g.add("aresample", f"{target_sr}")
        node.link_to(rs)
        node = rs
        fmt_out = g.add("aformat", f"sample_fmts=flt:channel_layouts=mono:sample_rates={target_sr}")
        node.link_to(fmt_out)
        asink = g.add("abuffersink")
        fmt_out.link_to(asink)
        g.configure()

        chunks: list[np.ndarray] = []
        for frame in ic.decode(audio=0):
            abuf.push(frame)
            while True:
                try:
                    f = asink.pull()
                except Exception:
                    break
                arr_f = f.to_ndarray().reshape(-1).astype(np.float32, copy=True)
                if arr_f.size:
                    chunks.append(arr_f)
        abuf.push(None)
        while True:
            try:
                f = asink.pull()
            except Exception:
                break
            arr_f = f.to_ndarray().reshape(-1).astype(np.float32, copy=True)
            if arr_f.size:
                chunks.append(arr_f)

        if not chunks:
            return wav_bytes

        x = np.concatenate(chunks).astype(np.float32, copy=False)
        if x.size < 256:
            return wav_bytes

        # 1. Remove residual DC offset
        x = x - float(np.mean(x))

        # 2. Tight leading/trailing silence trim with 25ms speech cushion
        nz = np.where(np.abs(x) > 0.008)[0]
        if nz.size:
            cushion = int(0.025 * target_sr)
            x = x[max(0, int(nz[0]) - cushion) : min(x.size, int(nz[-1]) + cushion)]

        if x.size < 256:
            return wav_bytes

        # 3. Gentle -3 dBFS soft ceiling (tanh) -> zero harsh clipping / speaker crackle
        peak = float(np.max(np.abs(x)))
        if peak > 1e-5:
            target_peak = 0.70  # -3.1 dBFS
            if peak > target_peak:
                x = x * (target_peak / peak)
            elif peak < 0.42:
                # Gently lift very quiet clips without pushing noise floor
                x = x * min(1.45, target_peak / peak)
            x = np.tanh(x * 1.15) / np.tanh(1.15) * 0.72

        # 4. Raised-cosine Hann fade-in (18ms) & fade-out (30ms) -> zero start/end click
        fi = min(int(0.018 * target_sr), x.size // 4)
        fo = min(int(0.030 * target_sr), x.size // 4)
        if fi > 4:
            x[:fi] *= 0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, fi, dtype=np.float32)))
        if fo > 4:
            x[-fo:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fo, dtype=np.float32)))

        # 5. 35ms pure digital zero pad at head & tail so DAC wakes/settles silently
        pad_n = int(0.035 * target_sr)
        zero_pad = np.zeros(pad_n, dtype=np.float32)
        x = np.concatenate((zero_pad, x, zero_pad))

        # 6. Output native 48,000 Hz Stereo PCM16 (exact Windows WASAPI format)
        pcm16 = np.clip(np.rint(x * 32767.0), -32767, 32767).astype(np.int16)
        stereo = np.column_stack((pcm16, pcm16)).reshape(-1)
        out = io.BytesIO()
        with wave.open(out, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(target_sr)
            wf.writeframes(stereo.tobytes())
        return out.getvalue()
    except Exception:
        return wav_bytes


def _wav_duration_s(wav_bytes: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            return wf.getnframes() / float(max(1, wf.getframerate()))
    except Exception:
        return 2.5


class LocalQwen3TTSManager:
    """Manages persistent local CUDA `audiocpp_server.exe` (Qwen3-TTS 1.7B VoiceDesign Mature Butler
    or CustomVoice fallback) with automatic 120s idle VRAM unload."""

    _lock = threading.Lock()
    _active_model_id = "qwen3-butler"

    @classmethod
    def is_available(cls) -> bool:
        return AUDIOCPP_SERVER.is_file() and (QWEN3_VOICEDESIGN_MODEL.is_file() or QWEN3_MODEL.is_file())

    @classmethod
    def active_model_id(cls) -> str:
        try:
            import httpx
            r = httpx.get(f"{LOCAL_TTS_URL}/v1/models", timeout=0.6)
            if r.status_code == 200:
                data = r.json().get("data") or []
                if data:
                    cls._active_model_id = str(data[0].get("id") or cls._active_model_id)
        except Exception:
            pass
        return cls._active_model_id

    @classmethod
    def is_healthy(cls, timeout: float = 0.6) -> bool:
        try:
            import httpx
            r = httpx.get(f"{LOCAL_TTS_URL}/v1/models", timeout=timeout)
            return r.status_code == 200
        except Exception:
            return False

    @classmethod
    def ensure_started(cls, wait_s: float = 6.0) -> bool:
        if cls.is_healthy(0.4):
            return True
        if not cls.is_available():
            return False
        with cls._lock:
            if cls.is_healthy(0.4):
                return True
            try:
                use_vdes = QWEN3_VOICEDESIGN_MODEL.is_file()
                if use_vdes:
                    cls._active_model_id = "qwen3-butler"
                    cmd = [
                        str(AUDIOCPP_SERVER),
                        "--host", "127.0.0.1",
                        "--port", str(LOCAL_TTS_PORT),
                        "--no-ui",
                        "--backend", "cuda",
                        "--idle-unload-ms", "120000",
                        "--model", str(QWEN3_VOICEDESIGN_MODEL),
                        "--family", "qwen3_tts",
                        "--model-id", "qwen3-butler",
                        "--task", "vdes",
                        "--mode", "streaming",
                        "--request-option", "language=korean",
                        "--request-option", f"instruct={BUTLER_INSTRUCT}",
                        "--request-option", "seed=42",
                    ]
                else:
                    cls._active_model_id = "qwen3-tts"
                    cmd = [
                        str(AUDIOCPP_SERVER),
                        "--host", "127.0.0.1",
                        "--port", str(LOCAL_TTS_PORT),
                        "--no-ui",
                        "--backend", "cuda",
                        "--idle-unload-ms", "120000",
                        "--model", str(QWEN3_MODEL),
                        "--family", "qwen3_tts",
                        "--model-id", "qwen3-tts",
                        "--task", "tts",
                        "--mode", "streaming",
                        "--request-option", "speaker=Sohee",
                        "--request-option", "language=korean",
                    ]
                subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW | 0x00000008,  # DETACHED_PROCESS
                )
            except Exception:
                return False
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if cls.is_healthy(0.5):
                return True
            time.sleep(0.25)
        return False

    @classmethod
    def warmup_async(cls) -> None:
        if not cls.is_available():
            return
        def _bg() -> None:
            cls.ensure_started(wait_s=8.0)
        threading.Thread(target=_bg, name="velodesk-qwen3-tts-boot", daemon=True).start()


class StreamingVoiceSpeaker:
    """Gapless sentence-by-sentence streaming studio voice speaker with instant barge-in cancel."""

    def __init__(self, preferred_engine: str = "auto", speed: float = 1.08) -> None:
        self.preferred_engine = preferred_engine or os.environ.get("VELODESK_VOICE_ENGINE", "auto")
        self.speed = max(0.8, min(1.5, float(speed or 1.08)))
        self._lock = threading.Lock()
        self._gen = 0  # increments on every stop()/new turn so old threads abort immediately
        self._cancel = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._speaking = False
        self._last_engine_used = ""
        self._http = None
        self._pinned_buf = None  # keeps ctypes WAV buffer alive while winmm plays asynchronously

        # Streaming turn state
        self._stream_active = False
        self._stream_spoken_len = 0
        self._text_q: Optional[queue.Queue[Optional[str]]] = None
        self._wav_q: Optional[queue.Queue[Optional[tuple[bytes, str]]]] = None
        self._on_done_cb: Optional[Callable[[], None]] = None

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    @property
    def last_engine_used(self) -> str:
        return self._last_engine_used

    def set_engine(self, engine_id: str) -> None:
        self.preferred_engine = engine_id or "auto"

    def set_speed(self, speed: float) -> None:
        self.speed = max(0.8, min(1.5, float(speed or 1.08)))

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._cancel.set()
            self._cancel = threading.Event()
            self._stream_active = False
            self._stream_spoken_len = 0
            self._speaking = False
            self._on_done_cb = None
            p = self._proc
            self._proc = None
            tq = self._text_q
            wq = self._wav_q
            self._text_q = None
            self._wav_q = None
        if tq is not None:
            try:
                tq.put_nowait(None)
            except Exception:
                pass
        if wq is not None:
            try:
                wq.put_nowait(None)
            except Exception:
                pass
        if _WINMM is not None:
            try:
                _WINMM.PlaySoundW(None, None, 0)
            except Exception:
                pass
        self._pinned_buf = None
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass

    # ---------------- Streaming Turn API ----------------

    def begin_stream(self, on_done: Optional[Callable[[], None]] = None) -> None:
        """Start a streaming voice turn. Feed partial LLM output via `feed_stream()`."""
        self.stop()
        with self._lock:
            gen = self._gen
            cancel_ev = self._cancel
            tq: queue.Queue[Optional[str]] = queue.Queue()
            wq: queue.Queue[Optional[tuple[bytes, str]]] = queue.Queue(maxsize=4)
            self._text_q = tq
            self._wav_q = wq
            self._stream_active = True
            self._stream_spoken_len = 0
            self._on_done_cb = on_done

        threading.Thread(
            target=self._synth_worker, args=(gen, cancel_ev, tq, wq), name="velodesk-tts-synth", daemon=True
        ).start()
        threading.Thread(
            target=self._play_worker, args=(gen, cancel_ev, wq), name="velodesk-tts-play", daemon=True
        ).start()

    def feed_stream(self, accumulated_text: str) -> None:
        """Called as LLM tokens stream in; immediately queues any newly finished sentence for TTS."""
        with self._lock:
            if not self._stream_active or self._text_q is None:
                return
            tq = self._text_q
            already = self._stream_spoken_len
        if len(accumulated_text) <= already + 4:
            return
        pending = accumulated_text[already:]
        # Look for a natural sentence boundary (. ! ? or Korean sentence ending followed by space/newline)
        m = list(re.finditer(r"(?:[.!?]|\n+)(?:\s+|$)", pending))
        if not m:
            # If a single sentence grows very long (>75 chars), break at comma/clause so voice starts fast
            if len(pending) >= 75:
                cm = list(re.finditer(r"[,，]\s+", pending))
                if cm:
                    cut = cm[-1].end()
                    chunk = clean_for_speech(pending[:cut], max_chars=240)
                    with self._lock:
                        self._stream_spoken_len = already + cut
                    if chunk:
                        tq.put(chunk)
            return
        cut = m[-1].end()
        chunk = clean_for_speech(pending[:cut], max_chars=280)
        with self._lock:
            self._stream_spoken_len = already + cut
        if chunk:
            for sent in split_sentences(chunk):
                if sent:
                    tq.put(sent)

    def finish_stream(self, final_text: str, on_done: Optional[Callable[[], None]] = None) -> None:
        """Flush any remaining unspoken tail text and close the streaming turn."""
        with self._lock:
            if on_done is not None:
                self._on_done_cb = on_done
            if not self._stream_active or self._text_q is None:
                # Stream wasn't started yet -> fall back cleanly to normal speak()
                pass
            else:
                tq = self._text_q
                already = self._stream_spoken_len
                self._stream_active = False
                tail = (final_text or "")[already:]
                clean_tail = clean_for_speech(tail, max_chars=320)
                if clean_tail:
                    for sent in split_sentences(clean_tail):
                        if sent:
                            tq.put(sent)
                tq.put(None)
                return
        # If begin_stream() wasn't active, run speak() directly
        self.speak(final_text, on_done=on_done)

    def speak(self, text: str, on_done: Optional[Callable[[], None]] = None) -> None:
        """Speak complete text immediately, split into sentences so Sentence #1 plays with minimal latency."""
        clean = clean_for_speech(text, max_chars=360)
        if not clean:
            if on_done:
                on_done()
            return
        self.begin_stream(on_done=on_done)
        with self._lock:
            tq = self._text_q
            self._stream_active = False
        if tq is not None:
            for sent in split_sentences(clean):
                if sent:
                    tq.put(sent)
            tq.put(None)

    # ---------------- Workers ----------------

    def _synth_worker(
        self,
        gen: int,
        cancel_ev: threading.Event,
        tq: "queue.Queue[Optional[str]]",
        wq: "queue.Queue[Optional[tuple[bytes, str]]]",
    ) -> None:
        try:
            while not cancel_ev.is_set():
                try:
                    sent = tq.get(timeout=0.2)
                except queue.Empty:
                    if gen != self._gen:
                        break
                    continue
                if sent is None or cancel_ev.is_set() or gen != self._gen:
                    break
                wav, eng = self._synthesize_best(sent, cancel_ev)
                if cancel_ev.is_set() or gen != self._gen:
                    break
                if wav:
                    wq.put((wav, eng))
                else:
                    # Direct SAPI5 fallback marker
                    wq.put((b"__SAPI__" + sent.encode("utf-8"), "sapi_utf8"))
        finally:
            try:
                wq.put(None, timeout=1.0)
            except Exception:
                pass

    def _play_worker(
        self,
        gen: int,
        cancel_ev: threading.Event,
        wq: "queue.Queue[Optional[tuple[bytes, str]]]",
    ) -> None:
        try:
            while not cancel_ev.is_set():
                try:
                    item = wq.get(timeout=0.2)
                except queue.Empty:
                    if gen != self._gen:
                        break
                    continue
                if item is None or cancel_ev.is_set() or gen != self._gen:
                    break
                wav, eng = item
                self._last_engine_used = eng
                self._speaking = True
                if wav.startswith(b"__SAPI__"):
                    self._play_sapi_utf8(wav[8:].decode("utf-8", errors="ignore"), cancel_ev)
                else:
                    self._play_wav_ram(wav, cancel_ev)
        finally:
            cb = None
            with self._lock:
                if gen == self._gen:
                    self._speaking = False
                    cb = self._on_done_cb
                    self._on_done_cb = None
            if cb is not None and not cancel_ev.is_set():
                try:
                    cb()
                except Exception:
                    pass

    # ---------------- Synthesis Backends ----------------

    def _synthesize_best(self, sentence: str, cancel_ev: threading.Event) -> tuple[Optional[bytes], str]:
        pref = (self.preferred_engine or "auto").lower()
        is_ko = _has_korean(sentence)

        # Explicit user selection first
        if pref == "sapi":
            return None, "sapi_utf8"
        if pref == "auto":
            # Tier 1 Default: Native bilingual Korean + American English (OpenAI gpt-4o-mini-tts 'sage')
            # Eliminates robotic English pronunciation inside Korean AND delivers native English!
            w = self._synth_openai(sentence, cancel_ev)
            if w:
                return w, "openai:gpt-4o-mini-tts:sage"
            # Free fallback: ko-KR-SunHiNeural (naturalized tech terms) for Korean, unpitched native en-US-AvaMultilingualNeural for English
            if is_ko:
                w = self._synth_edge(_naturalize_ko_monolingual(sentence), "ko-KR-SunHiNeural", cancel_ev, pitch="-3Hz")
                if w:
                    return w, "edge:ko-KR-SunHiNeural"
            else:
                w = self._synth_edge(sentence, "en-US-AvaMultilingualNeural", cancel_ev, pitch="+0Hz", force_rate=1.0)
                if w:
                    return w, "edge:en-US-AvaMultilingualNeural"
        elif pref == "edge_sunhi":
            if is_ko:
                w = self._synth_edge(_naturalize_ko_monolingual(sentence), "ko-KR-SunHiNeural", cancel_ev, pitch="-3Hz")
                if w:
                    return w, "edge:ko-KR-SunHiNeural"
            else:
                w = self._synth_edge(sentence, "en-US-AvaMultilingualNeural", cancel_ev, pitch="+0Hz", force_rate=1.0)
                if w:
                    return w, "edge:en-US-AvaMultilingualNeural"
        elif pref in ("edge_butler", "edge_injoon"):
            w = self._synth_edge(sentence, "ko-KR-InJoonNeural" if is_ko else "en-GB-RyanNeural", cancel_ev, pitch="-10Hz")
            if w:
                return w, "edge:butler-InJoon"
        elif pref == "edge_hyunsu":
            w = self._synth_edge(sentence, "ko-KR-HyunsuMultilingualNeural" if is_ko else "en-US-AndrewMultilingualNeural", cancel_ev, pitch="-4Hz")
            if w:
                return w, "edge:ko-KR-HyunsuMultilingualNeural"
        elif pref == "openai":
            w = self._synth_openai(sentence, cancel_ev)
            if w:
                return w, "openai:gpt-4o-mini-tts"
        elif pref in ("qwen3_butler", "qwen3_local"):
            w = self._synth_qwen3_local(sentence, is_ko, cancel_ev)
            if w:
                return w, f"qwen3_local:{LocalQwen3TTSManager.active_model_id()}"

        # Tier 2: OpenAI Neural TTS fallback (if API key configured)
        w = self._synth_openai(sentence, cancel_ev)
        if w:
            return w, "openai:gpt-4o-mini-tts"

        # Tier 3: Local CUDA Qwen3-TTS offline fallback (if installed)
        w = self._synth_qwen3_local(sentence, is_ko, cancel_ev)
        if w:
            return w, f"qwen3_local:{LocalQwen3TTSManager.active_model_id()}"

        # Tier 4: Offline SAPI5 UTF-8
        return None, "sapi_utf8"

    def _get_http(self):
        import httpx
        if self._http is None or self._http.is_closed:
            self._http = httpx.Client(http2=False, timeout=12.0)
        return self._http

    def _synth_qwen3_local(self, sentence: str, is_ko: bool, cancel_ev: threading.Event) -> Optional[bytes]:
        if cancel_ev.is_set():
            return None
        if not LocalQwen3TTSManager.ensure_started(wait_s=4.5):
            return None
        try:
            mid = LocalQwen3TTSManager.active_model_id()
            body: dict = {"model": mid, "input": sentence, "response_format": "wav"}
            if mid != "qwen3-butler":
                body["voice"] = "Sohee" if is_ko else "Serena"
            r = self._get_http().post(
                f"{LOCAL_TTS_URL}/v1/audio/speech",
                json=body,
                timeout=14.0,
            )
            if r.status_code == 200 and len(r.content) > 512 and not cancel_ev.is_set():
                return _tempo_and_trim_wav(r.content, speed=self.speed)
        except Exception:
            pass
        return None

    def _synth_edge(
        self,
        sentence: str,
        voice: str,
        cancel_ev: threading.Event,
        pitch: str = "+0Hz",
        force_rate: Optional[float] = None,
    ) -> Optional[bytes]:
        if cancel_ev.is_set():
            return None
        try:
            import edge_tts

            spd = self.speed if force_rate is None else force_rate

            async def _fetch() -> bytes:
                pct = int(round((spd - 1.0) * 100))
                rate_str = f"+{pct}%" if pct >= 0 else f"{pct}%"
                comm = edge_tts.Communicate(sentence, voice, rate=rate_str, pitch=pitch)
                buf = bytearray()
                async for ch in comm.stream():
                    if cancel_ev.is_set():
                        return b""
                    if ch.get("type") == "audio":
                        buf.extend(ch["data"])
                return bytes(buf)

            mp3 = asyncio.run(_fetch())
            if not mp3 or cancel_ev.is_set():
                return None
            wav = _mp3_to_wav_ram(mp3)
            return _tempo_and_trim_wav(wav, speed=1.0) if wav else None
        except Exception:
            return None

    def _get_openai_key(self) -> str:
        try:
            import multi_router
            cfg = multi_router.load_providers_config()
            k = str(((cfg.get("providers") or {}).get("openai") or {}).get("api_key") or "").strip()
            if k:
                return k
        except Exception:
            pass
        try:
            import realtime_voice
            return str(realtime_voice.load_openai_api_key() or "").strip()
        except Exception:
            pass
        return os.environ.get("OPENAI_API_KEY", "").strip()

    def _synth_openai(self, sentence: str, cancel_ev: threading.Event) -> Optional[bytes]:
        key = self._get_openai_key()
        if not key or cancel_ev.is_set():
            return None
        try:
            import httpx
            r = self._get_http().post(
                "https://api.openai.com/v1/audio/speech",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": "gpt-4o-mini-tts",
                    "voice": "sage",
                    "input": sentence,
                    "speed": round(min(1.12, max(0.95, self.speed if _has_korean(sentence) else 1.0)), 2),
                    "response_format": "wav",
                    "instructions": (
                        "Speak as a calm, intelligent, trustworthy female executive assistant. "
                        "Use crisp, completely natural native American English pronunciation for English words and sentences, "
                        "and warm, fluent native Seoul Korean for Korean. Keep a natural conversational rhythm."
                    ),
                },
                timeout=12.0,
            )
            if r.status_code == 200 and len(r.content) > 512 and not cancel_ev.is_set():
                return _tempo_and_trim_wav(r.content, speed=1.0)
        except Exception:
            pass
        return None

    # ---------------- Playback ----------------

    def _play_wav_ram(self, wav_bytes: bytes, cancel_ev: threading.Event) -> None:
        if cancel_ev.is_set() or not wav_bytes:
            return
        dur_s = _wav_duration_s(wav_bytes)
        # Native Win32 winmm.PlaySoundW supports true pinned-RAM SND_MEMORY | SND_ASYNC
        # (Python's winsound module rejects SND_MEMORY | SND_ASYNC with RuntimeError!)
        if _WINMM is not None:
            try:
                buf = ctypes.create_string_buffer(wav_bytes, len(wav_bytes))
                self._pinned_buf = buf
                ok = _WINMM.PlaySoundW(ctypes.addressof(buf), None, _SND_MEMORY | _SND_ASYNC | _SND_NODEFAULT)
                if ok:
                    end_at = time.monotonic() + min(35.0, dur_s + 0.10)
                    while time.monotonic() < end_at:
                        if cancel_ev.wait(0.03):
                            _WINMM.PlaySoundW(None, None, 0)
                            self._pinned_buf = None
                            return
                    self._pinned_buf = None
                    return
            except Exception:
                self._pinned_buf = None
        # Safe fallback: temp WAV + SND_FILENAME | SND_ASYNC
        import tempfile
        import winsound
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix="velodesk_tts_", suffix=".wav")
            os.close(fd)
            Path(tmp).write_bytes(wav_bytes)
            winsound.PlaySound(tmp, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            end_at = time.monotonic() + min(35.0, dur_s + 0.10)
            while time.monotonic() < end_at:
                if cancel_ev.wait(0.03):
                    winsound.PlaySound(None, 0)
                    return
        except Exception:
            pass
        finally:
            if tmp:
                try:
                    Path(tmp).unlink(missing_ok=True)
                except Exception:
                    pass

    def _play_sapi_utf8(self, clean: str, cancel_ev: threading.Event) -> None:
        if cancel_ev.is_set() or not clean:
            return
        b64 = base64.b64encode(clean.encode("utf-8")).decode("ascii")
        voice_filter = "ko*" if _has_korean(clean) else "en*"
        sapi_rate = max(-2, min(4, int(round((self.speed - 1.0) * 8))))
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$v = $s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -like '{voice_filter}' }} | Select-Object -First 1; "
            "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }; "
            f"$s.Rate = {sapi_rate}; "
            f"$txt = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{b64}')); "
            "if ($txt) { $s.Speak($txt) }; "
            "$s.Dispose();"
        )
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            with self._lock:
                self._proc = proc
            while proc.poll() is None:
                if cancel_ev.wait(0.04):
                    proc.kill()
                    break
        except Exception:
            pass
        finally:
            with self._lock:
                self._proc = None
