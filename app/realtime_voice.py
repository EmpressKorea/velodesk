"""Skydive-grade low-latency streaming voice recognition for VeloDesk.

Architecture (mirrors OpenAI Skydive / Realtime voice pipeline):
  1. Primary: OpenAI GA Realtime Transcription WebSocket
     - Endpoint: wss://api.openai.com/v1/realtime?intent=transcription
     - Model: gpt-4o-transcribe (fallback: gpt-4o-mini-transcribe) with Korean+English domain prompt
     - Turn detection: server-side semantic_vad (eagerness='auto') + far_field desk-mic noise reduction
     - Smooth noise-gated soft-AGC lifts quiet desk-distance speech while keeping silence quiet
     - Streams 24 kHz PCM16 50 ms mic chunks live as you speak -> live partial subtitles
       in the command bar + automatic hands-free completion after last word.
  2. Instant Offline Fallback: Pre-warmed in-RAM faster-whisper (base int8, local_files_only=True,
     zero disk WAV I/O) if network or OpenAI key is unavailable.
"""
from __future__ import annotations

import asyncio
import base64
from collections import deque
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
REALTIME_SAMPLE_RATE = 24000
LOCAL_SAMPLE_RATE = 16000
PRIMARY_REALTIME_MODEL = "gpt-4o-transcribe"
FALLBACK_REALTIME_MODEL = "gpt-4o-mini-transcribe"

_BASE_STT_VOCAB = (
    "깃허브, GitHub, 벨로데스크, VeloDesk, 헤이 벨로, Hey Velo, "
    "유튜브, YouTube, 크롬, Chrome, 티비, TV, 구글 티비, 넷플릭스, "
    "하프클럽, 쿠팡, 무신사, 네이버 쇼핑, 올리브영, SSG, 색연필, 동그라미, 장바구니, 패딩, "
    "메모장, 계산기, 탐색기, 네이버, 구글, 지메일, 챗지피티, 클로드, 제미나이"
)
_STT_PROMPT_CACHE: str = ""
_STT_PROMPT_TS: float = 0.0
_STT_VOCAB_TOKENS: set[str] = set()

_LOCAL_MODEL = None
_LOCAL_MODEL_SIZE = ""
_LOCAL_LOCK = threading.Lock()


def build_stt_prompt() -> str:
    """Concise Korean+English domain vocabulary prompt for OpenAI Realtime gpt-4o-transcribe."""
    global _STT_PROMPT_CACHE, _STT_PROMPT_TS, _STT_VOCAB_TOKENS
    now = time.monotonic()
    if _STT_PROMPT_CACHE and (now - _STT_PROMPT_TS) < 300.0:
        return _STT_PROMPT_CACHE
    extras: list[str] = []
    try:
        import workspace_memory
        idx = workspace_memory.refresh_index(force=False)
        for s in (idx.get("sites") or [])[:6]:
            nm = str(s.get("name") or "").strip()
            if nm and nm not in _BASE_STT_VOCAB:
                extras.append(nm)
        for k in list((idx.get("aliases") or {}).keys())[:10]:
            ks = str(k).strip()
            if ks and ks not in _BASE_STT_VOCAB:
                extras.append(ks)
    except Exception:
        pass
    vocab = _BASE_STT_VOCAB + ((", " + ", ".join(extras[:10])) if extras else "")
    prompt = f"한국어 또는 영어 데스크톱 음성 명령. 주요 단어: {vocab}."
    _STT_PROMPT_CACHE = prompt
    _STT_PROMPT_TS = now
    _STT_VOCAB_TOKENS = {
        tok.strip().lower()
        for tok in re.split(r"[,.:·\s]+", vocab)
        if len(tok.strip()) >= 2
    }
    return prompt


def is_prompt_echo_hallucination(text: str) -> bool:
    """Detect if STT echoed its own vocabulary prompt during silence/noise."""
    raw = (text or "").strip()
    if not raw:
        return False
    if "주요 단어:" in raw or "데스크톱 음성 명령" in raw:
        return True
    if raw.count(",") >= 4:
        parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
        if len(parts) >= 5:
            if not _STT_VOCAB_TOKENS:
                build_stt_prompt()
            hits = sum(1 for p in parts if any(t in p for t in _STT_VOCAB_TOKENS))
            if hits / float(len(parts)) >= 0.6:
                return True
    return False


def load_openai_api_key() -> Optional[str]:
    env_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if env_key:
        return env_key
    for path in (
        Path.home() / ".codex-api" / "auth.json",
        Path.home() / ".config" / "ek" / "openai-api-key.txt",
    ):
        if not path.exists():
            continue
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if path.suffix == ".json":
                data = json.loads(raw)
                k = str(data.get("OPENAI_API_KEY") or data.get("api_key") or "").strip()
                if k:
                    return k
            elif raw:
                return raw.splitlines()[0].strip()
        except Exception:
            pass
    return None


def _get_local_whisper(model_size: str = "base"):
    global _LOCAL_MODEL, _LOCAL_MODEL_SIZE
    from faster_whisper import WhisperModel

    with _LOCAL_LOCK:
        if _LOCAL_MODEL is None or _LOCAL_MODEL_SIZE != model_size:
            try:
                _LOCAL_MODEL = WhisperModel(
                    model_size,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=max(4, min(8, (os.cpu_count() or 4))),
                    local_files_only=True,
                )
            except Exception:
                _LOCAL_MODEL = WhisperModel(
                    model_size,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=max(4, min(8, (os.cpu_count() or 4))),
                )
            _LOCAL_MODEL_SIZE = model_size
        return _LOCAL_MODEL


def warmup_local_whisper_async(model_size: str = "base") -> None:
    """Pre-load local Whisper in background at app startup so fallback has 0 ms cold start."""
    def _run() -> None:
        try:
            m = _get_local_whisper(model_size)
            # Run a tiny 0.25 s silent warm-up pass to JIT CTranslate2 kernels
            segs, _ = m.transcribe(np.zeros(4000, dtype=np.float32), language="ko", beam_size=1, vad_filter=False)
            list(segs)
        except Exception:
            pass

    threading.Thread(target=_run, name="opensky-stt-warmup", daemon=True).start()


def _resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> np.ndarray:
    """Convert raw PCM16 mono bytes to normalized float32 array at dst_rate in RAM (0 disk I/O)."""
    arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if src_rate == dst_rate or arr.size == 0:
        return arr
    new_len = max(1, int(round(arr.size * (dst_rate / float(src_rate)))))
    x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def transcribe_pcm_local(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    model_size: str = "base",
    initial_prompt: str = "",
) -> str:
    """Fast in-RAM local faster-whisper decode (~180-250 ms, zero temp files)."""
    if not pcm_bytes or len(pcm_bytes) < 1600:
        return ""
    audio = _resample_pcm_local(pcm_bytes, sample_rate) if False else _resample_pcm16(pcm_bytes, sample_rate, LOCAL_SAMPLE_RATE)
    # Trim leading/trailing near-silence cheaply in numpy instead of heavy ONNX Silero VAD
    amp = np.abs(audio)
    peak = float(amp.max()) if amp.size else 0.0
    if peak < 0.002:
        return ""
    # Auto-gain normalize quiet desk-distance speech so faster-whisper hears it clearly
    if peak < 0.55:
        gain = min(14.0, 0.72 / peak)
        audio = np.clip(audio * gain, -1.0, 1.0).astype(np.float32)
        amp = np.abs(audio)
        peak = float(amp.max())
    nz = np.where(amp > max(0.008, peak * 0.08))[0]
    if nz.size:
        pad = int(0.15 * LOCAL_SAMPLE_RATE)
        lo = max(0, int(nz[0]) - pad)
        hi = min(audio.size, int(nz[-1]) + pad)
        audio = audio[lo:hi]
    model = _get_local_whisper(model_size)
    kwargs = {
        "language": "ko",
        "beam_size": 1,
        "best_of": 1,
        "vad_filter": False,
        "condition_on_previous_text": False,
        "without_timestamps": True,
    }
    if initial_prompt:
        kwargs["initial_prompt"] = initial_prompt
    segments, _ = model.transcribe(audio, **kwargs)
    return " ".join(s.text.strip() for s in segments if s.text.strip()).strip()


def transcribe_wav_local(wav_bytes: bytes, model_size: str = "base") -> str:
    """Decode WAV bytes directly in RAM without temp files."""
    import io, wave

    if not wav_bytes or len(wav_bytes) < 1200:
        return ""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sr = wf.getframerate()
            pcm = wf.readframes(wf.getnframes())
        return transcribe_pcm_local(pcm, sample_rate=sr, model_size=model_size)
    except Exception:
        return ""


class RealtimeVoiceSession:
    """Streams live 24 kHz PCM16 audio to OpenAI Realtime Transcription (gpt-4o-transcribe
    + semantic_vad + far_field noise reduction + noise-gated desk soft-AGC), emitting live
    partial text and auto-completing when the speaker finishes.
    Falls back cleanly to pre-warmed local faster-whisper if the WebSocket cannot connect.
    """

    def __init__(
        self,
        on_partial: Callable[[str], None],
        on_final: Callable[[str, str], None],
        on_status: Optional[Callable[[str], None]] = None,
        language: str = "auto",
        fallback_model: str = "base",
        idle_timeout_s: float = 180.0,
    ):
        self._on_partial = on_partial
        self._on_final = on_final
        self._on_status = on_status
        self._language = language
        self._fallback_model = fallback_model
        self._idle_timeout_s = max(8.0, float(idle_timeout_s))

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue] = None
        self._thread: Optional[threading.Thread] = None
        # Bounded ring buffer (max 18s @ 24 kHz PCM16 ~= 864 KB) so long idle sessions NEVER leak RAM
        # or lock CPU for 20+ minutes decoding hours of silence on disconnect!
        self._all_pcm: deque[bytes] = deque()
        self._pcm_bytes = 0
        self._max_pcm_bytes = REALTIME_SAMPLE_RATE * 2 * 18
        self._lock = threading.Lock()
        self._closed = False
        self._final_emitted = False
        self._committed = False
        self._connected = False
        self._speech_started = False
        self._started_at = 0.0
        self._partial_buf = ""
        # Smooth noise-gated soft-AGC state for desk-distance microphones
        self._agc_noise_floor = 0.0014
        self._agc_gain = 1.0

    def _apply_desk_agc(self, chunk: bytes) -> bytes:
        """Gently boost quiet desk-distance speech while keeping room silence un-amplified
        and close-mic speech completely undistorted (soft tanh limiter, zero clipping)."""
        arr = np.frombuffer(chunk, dtype=np.int16)
        if arr.size == 0:
            return chunk
        x = arr.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(x * x)))
        speech_gate = max(0.0040, self._agc_noise_floor * 2.4)
        if rms < speech_gate:
            self._agc_noise_floor = 0.96 * self._agc_noise_floor + 0.04 * max(0.0003, rms)
            target_gain = 1.0
            alpha = 0.08
        else:
            target_gain = min(4.5, max(1.0, 0.090 / max(rms, 1e-4)))
            alpha = 0.35 if target_gain > self._agc_gain else 0.45
        self._agc_gain = (1.0 - alpha) * self._agc_gain + alpha * target_gain
        if self._agc_gain <= 1.03:
            return chunk
        y = x * self._agc_gain
        peak = float(np.max(np.abs(y)))
        if peak > 0.72:
            y = np.tanh(y * 1.15) / np.tanh(1.15) * 0.85
        return np.clip(np.rint(y * 32767.0), -32767, 32767).astype(np.int16).tobytes()

    @property
    def is_alive(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self._closed)

    @property
    def speech_started(self) -> bool:
        return bool(self._speech_started)

    def start(self) -> bool:
        key = load_openai_api_key()
        if not key:
            return False
        self._closed = False
        self._final_emitted = False
        self._committed = False
        self._connected = False
        self._speech_started = False
        self._started_at = time.monotonic()
        self._partial_buf = ""
        self._all_pcm = deque()
        self._pcm_bytes = 0
        self._agc_noise_floor = 0.0014
        self._agc_gain = 1.0
        self._thread = threading.Thread(
            target=self._run_thread, args=(key,), name="opensky-realtime-stt", daemon=True
        )
        self._thread.start()
        return True

    def feed_pcm(self, chunk: bytes) -> None:
        if self._closed or not chunk:
            return
        chunk = self._apply_desk_agc(chunk)
        with self._lock:
            self._all_pcm.append(chunk)
            self._pcm_bytes += len(chunk)
            while self._pcm_bytes > self._max_pcm_bytes and len(self._all_pcm) > 1:
                self._pcm_bytes -= len(self._all_pcm.popleft())
        if self._loop and self._queue and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, ("audio", chunk))
            except Exception:
                pass

    def finish(self) -> None:
        """User manually clicked Stop -> commit buffered audio immediately for final transcript."""
        if self._closed or self._committed:
            return
        self._committed = True
        if self._loop and self._queue and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, ("commit", None))
            except Exception:
                pass

    def cancel(self) -> None:
        """Abort without emitting a final transcript."""
        self._closed = True
        self._final_emitted = True
        if self._loop and self._queue and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, ("cancel", None))
            except Exception:
                pass

    def _emit_final_once(self, text: str, err: str = "") -> None:
        if self._final_emitted:
            return
        self._final_emitted = True
        self._closed = True
        try:
            self._on_final(text.strip(), err)
        except Exception:
            pass

    def _fallback_local_decode(self) -> None:
        if self._final_emitted:
            return
        # If the WebSocket closed while sitting completely idle (zero speech detected & not committed),
        # never waste CPU decoding ambient silence — return immediately so caller can recover/sleep cleanly!
        if self._connected and not self._speech_started and not self._committed:
            self._emit_final_once("", "idle_disconnect")
            return
        with self._lock:
            pcm = b"".join(self._all_pcm)
        if not pcm:
            self._emit_final_once("", "")
            return
        if self._on_status:
            try:
                self._on_status("로컬 고속 인식 중...")
            except Exception:
                pass
        try:
            text = transcribe_pcm_local(pcm, sample_rate=REALTIME_SAMPLE_RATE, model_size=self._fallback_model)
            self._emit_final_once(text, "")
        except Exception as e:
            self._emit_final_once("", str(e))

    def _run_thread(self, api_key: str) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._queue = asyncio.Queue()
        try:
            loop.run_until_complete(self._async_session(api_key))
        except Exception:
            if not self._final_emitted and not self._closed:
                self._fallback_local_decode()
        finally:
            try:
                loop.close()
            except Exception:
                pass

    async def _async_session(self, api_key: str) -> None:
        import websockets

        headers = {"Authorization": f"Bearer {api_key}"}
        try:
            async with websockets.connect(
                REALTIME_URL,
                additional_headers=headers,
                open_timeout=5,
                ping_interval=15,
                max_size=2**22,
            ) as ws:
                # Wait for session.created
                await asyncio.wait_for(ws.recv(), timeout=5)
                stt_prompt = build_stt_prompt()
                upd = None
                for stt_model in (PRIMARY_REALTIME_MODEL, FALLBACK_REALTIME_MODEL):
                    tx_cfg: dict = {"model": stt_model, "prompt": stt_prompt}
                    if self._language and self._language != "auto":
                        tx_cfg["language"] = self._language
                    cfg = {
                        "type": "session.update",
                        "session": {
                            "type": "transcription",
                            "audio": {
                                "input": {
                                    "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
                                    "noise_reduction": {"type": "far_field"},
                                    "transcription": tx_cfg,
                                    "turn_detection": {
                                        "type": "semantic_vad",
                                        "eagerness": "auto",
                                    },
                                }
                            },
                        },
                    }
                    await ws.send(json.dumps(cfg))
                    upd = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                    if upd.get("type") != "error":
                        break
                if upd is None or upd.get("type") == "error":
                    raise RuntimeError(str((upd or {}).get("error")))

                self._connected = True
                # Flush any pre-connect audio chunks so opening syllables are never dropped!
                with self._lock:
                    backlog = list(self._all_pcm)
                # Drain duplicates already queued while connecting
                assert self._queue is not None
                pending_commit = False
                while not self._queue.empty():
                    kind, _val = self._queue.get_nowait()
                    if kind == "cancel":
                        return
                    if kind == "commit":
                        pending_commit = True

                for bchunk in backlog:
                    await ws.send(json.dumps({
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(bchunk).decode("ascii"),
                    }))
                if pending_commit:
                    await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))

                stop_sender = asyncio.Event()

                async def sender() -> None:
                    assert self._queue is not None
                    while not stop_sender.is_set() and not self._closed:
                        try:
                            kind, payload = await asyncio.wait_for(self._queue.get(), timeout=0.25)
                        except asyncio.TimeoutError:
                            continue
                        if kind == "cancel":
                            stop_sender.set()
                            return
                        if kind == "audio" and payload:
                            await ws.send(json.dumps({
                                "type": "input_audio_buffer.append",
                                "audio": base64.b64encode(payload).decode("ascii"),
                            }))
                        elif kind == "commit":
                            await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                            return

                async def receiver() -> None:
                    commit_deadline: Optional[float] = None
                    last_activity = time.monotonic()
                    while not self._closed:
                        timeout = 0.4
                        now = time.monotonic()
                        if self._committed and commit_deadline is None:
                            commit_deadline = now + 4.0
                        if commit_deadline is not None and now > commit_deadline:
                            break
                        if not self._speech_started and not self._committed and (now - last_activity) >= self._idle_timeout_s:
                            stop_sender.set()
                            self._emit_final_once("", "idle_timeout")
                            return
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        except asyncio.TimeoutError:
                            continue
                        ev = json.loads(raw)
                        etype = ev.get("type", "")
                        if etype == "input_audio_buffer.speech_started":
                            self._speech_started = True
                            last_activity = time.monotonic()
                            if self._on_status:
                                self._on_status("Skydive 실시간 인식 중 · 말씀하세요")
                        elif etype == "input_audio_buffer.speech_stopped":
                            if self._on_status:
                                self._on_status("문장 끝 감지 · 마무리 중...")
                        elif etype == "conversation.item.input_audio_transcription.delta":
                            delta = str(ev.get("delta") or "")
                            if delta:
                                self._partial_buf += delta
                                try:
                                    self._on_partial(self._partial_buf.strip())
                                except Exception:
                                    pass
                        elif etype == "conversation.item.input_audio_transcription.completed":
                            transcript = str(ev.get("transcript") or self._partial_buf).strip()
                            if is_prompt_echo_hallucination(transcript):
                                transcript = ""
                            stop_sender.set()
                            self._emit_final_once(transcript, "")
                            return
                        elif etype == "conversation.item.input_audio_transcription.failed":
                            stop_sender.set()
                            raise RuntimeError(str(ev.get("error") or "transcription failed"))
                        elif etype == "error":
                            err_code = str((ev.get("error") or {}).get("code") or "")
                            if "input_audio_buffer_commit_empty" in err_code:
                                stop_sender.set()
                                self._emit_final_once(self._partial_buf.strip(), "")
                                return
                            stop_sender.set()
                            raise RuntimeError(str(ev.get("error")))

                    # If manual commit timed out, emit partial or fallback
                    stop_sender.set()
                    if self._partial_buf.strip():
                        self._emit_final_once(self._partial_buf.strip(), "")
                    else:
                        self._fallback_local_decode()

                send_task = asyncio.create_task(sender())
                recv_task = asyncio.create_task(receiver())
                done, pending = await asyncio.wait({send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
                if recv_task in pending and not self._final_emitted:
                    await recv_task
                for p in pending:
                    p.cancel()
        except Exception:
            if not self._final_emitted and not self._closed:
                self._fallback_local_decode()
