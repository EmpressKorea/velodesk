"""Win32 native helpers for VeloDesk: capture exclusion, global hotkeys, single-instance lock,
microphone PCM recording via winmm (zero external audio deps), and Windows shortcut creation."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import math
import os
import struct
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Optional

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
winmm = ctypes.windll.winmm
psapi = ctypes.windll.psapi

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

VK_SPACE = 0x20
VK_V = 0x56
VK_X = 0x58
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02

WM_HOTKEY = 0x0312
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def is_mouse_button_down() -> bool:
    """True when left or right mouse button is currently pressed anywhere on Windows."""
    try:
        return bool(
            (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
            or (user32.GetAsyncKeyState(VK_RBUTTON) & 0x8000)
        )
    except Exception:
        return False


def get_cursor_pos() -> tuple[int, int]:
    pt = wt.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def _process_name_for_pid(pid: int) -> str:
    if not pid:
        return ""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        sz = wt.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
            return Path(buf.value).name
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(h)
    return ""


def list_windows_fast(max_windows: int = 10) -> list[dict]:
    """Ultra-fast (~2 ms) Win32 window enumeration without spawning opensky.exe subprocess."""
    fg = user32.GetForegroundWindow()
    out: list[dict] = []

    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd: int, _lp: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title == "VeloDesk" or title == "Program Manager":
            return True
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if ex & WS_EX_TOOLWINDOW:
            return True
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        out.append({
            "hwnd": hwnd,
            "title": title[:120],
            "process": _process_name_for_pid(int(pid.value)),
            "foreground": (hwnd == fg),
            "minimized": bool(user32.IsIconic(hwnd)),
        })
        return len(out) < max_windows + 4

    try:
        user32.EnumWindows(EnumProc(_cb), 0)
    except Exception:
        return []
    return out[:max_windows]


def data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    p = base / "VeloDesk"
    p.mkdir(parents=True, exist_ok=True)
    return p


def set_exclude_from_capture(hwnd: int, exclude: bool = True) -> bool:
    """Prevent OpenSky's own screenshots from capturing the floating UI or edge aura."""
    if not hwnd:
        return False
    flag = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
    try:
        return bool(user32.SetWindowDisplayAffinity(wt.HWND(hwnd), wt.DWORD(flag)))
    except Exception:
        return False


def make_click_through_noactivate(hwnd: int) -> None:
    """Ensure an overlay window never steals focus and lets all mouse clicks pass through."""
    if not hwnd:
        return
    try:
        style = user32.GetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE)
        style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        user32.SetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE, style)
    except Exception:
        pass


def force_foreground(hwnd: int) -> None:
    """Reliably bring the floating pill to foreground when summoned by global hotkey."""
    if not hwnd:
        return
    try:
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        user32.ShowWindow(wt.HWND(hwnd), 5)  # SW_SHOW
        user32.SetForegroundWindow(wt.HWND(hwnd))
        user32.BringWindowToTop(wt.HWND(hwnd))
        if attached:
            user32.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception:
        pass


def register_hotkey(hwnd: int, hotkey_id: int, modifiers: int, vk: int) -> bool:
    try:
        return bool(user32.RegisterHotKey(wt.HWND(hwnd), hotkey_id, modifiers | MOD_NOREPEAT, vk))
    except Exception:
        return False


def unregister_hotkey(hwnd: int, hotkey_id: int) -> None:
    try:
        user32.UnregisterHotKey(wt.HWND(hwnd), hotkey_id)
    except Exception:
        pass


class DoubleEscWatcher:
    """Watches for Skydive's exact emergency stop: pressing Esc twice within 0.85 s anywhere on Windows."""

    def __init__(self, on_trigger: Callable[[], None]):
        self._on_trigger = on_trigger
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        VK_ESCAPE = 0x1B
        was_down = False
        last_press = 0.0
        while not self._stop.is_set():
            down = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
            if down and not was_down:
                now = time.monotonic()
                if now - last_press <= 0.85:
                    last_press = 0.0
                    try:
                        self._on_trigger()
                    except Exception:
                        pass
                else:
                    last_press = now
            was_down = down
            time.sleep(0.025)


class SingleInstance:
    """Win32 named mutex so launching `opensky ui` focuses the existing Desk window."""

    def __init__(self, name: str = "Local\\VeloDesk.AppUI"):
        self.name = name
        self.handle = kernel32.CreateMutexW(None, False, name)
        self.already_running = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS

    def close(self) -> None:
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


# ---- WinMM 16 kHz Mono PCM Audio Recorder (zero external audio dependencies) ----

class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wt.WORD),
        ("nChannels", wt.WORD),
        ("nSamplesPerSec", wt.DWORD),
        ("nAvgBytesPerSec", wt.DWORD),
        ("nBlockAlign", wt.WORD),
        ("wBitsPerSample", wt.WORD),
        ("cbSize", wt.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p),
        ("dwBufferLength", wt.DWORD),
        ("dwBytesRecorded", wt.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wt.DWORD),
        ("dwLoops", wt.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
WHDR_DONE = 0x00000001


def mic_available() -> bool:
    try:
        return int(winmm.waveInGetNumDevs()) > 0
    except Exception:
        return False


class MicRecorder:
    """Captures 16 kHz/24 kHz 16-bit mono PCM audio via Win32 winmm with live RMS amplitude callback.

    When keep_chunks=False (streaming / always-on wake listener), raw PCM is NOT accumulated in RAM,
    preventing multi-hour memory growth. Includes a stall watchdog so audio driver resets/sleep-wake
    exit cleanly and trigger immediate caller reconnect.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        on_level: Optional[Callable[[float], None]] = None,
        on_chunk: Optional[Callable[[bytes], None]] = None,
        keep_chunks: bool = True,
        max_keep_seconds: float = 120.0,
        stall_timeout_s: float = 6.0,
    ):
        self.sample_rate = sample_rate
        self.on_level = on_level
        self.on_chunk = on_chunk
        self.keep_chunks = bool(keep_chunks)
        self._max_keep_bytes = max(0, int(sample_rate * 2 * max(5.0, float(max_keep_seconds))))
        self._kept_bytes = 0
        self._stall_timeout_s = max(2.0, float(stall_timeout_s))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._chunks: list[bytes] = []
        self._error: Optional[str] = None
        self._started_at = 0.0
        self._last_chunk_at = 0.0

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def is_alive(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self._stop.is_set())

    def is_stalled(self, max_idle_s: Optional[float] = None) -> bool:
        if not self.is_alive:
            return True
        limit = self._stall_timeout_s if max_idle_s is None else max(1.0, float(max_idle_s))
        ref = self._last_chunk_at if self._last_chunk_at > 0.0 else self._started_at
        return ref > 0.0 and (time.monotonic() - ref) > limit

    def start(self) -> bool:
        if not mic_available():
            self._error = "연결된 마이크를 찾을 수 없습니다."
            return False
        self._chunks = []
        self._kept_bytes = 0
        self._error = None
        now = time.monotonic()
        self._started_at = now
        self._last_chunk_at = now
        self._stop.clear()
        self._thread = threading.Thread(target=self._record_loop, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> bytes:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.5)
            self._thread = None
        pcm = b"".join(self._chunks)
        self._chunks = []
        self._kept_bytes = 0
        if not pcm:
            return b""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(pcm)
        return buf.getvalue()

    def _record_loop(self) -> None:
        fmt = WAVEFORMATEX()
        fmt.wFormatTag = WAVE_FORMAT_PCM
        fmt.nChannels = 1
        fmt.nSamplesPerSec = self.sample_rate
        fmt.wBitsPerSample = 16
        fmt.nBlockAlign = 2
        fmt.nAvgBytesPerSec = self.sample_rate * 2
        fmt.cbSize = 0

        hwi = ctypes.c_void_p()
        res = winmm.waveInOpen(ctypes.byref(hwi), WAVE_MAPPER, ctypes.byref(fmt), 0, 0, 0)
        if res != 0:
            self._error = f"마이크 열기 실패 (winmm code {res})"
            return

        buf_ms = 50
        buf_bytes = int(self.sample_rate * 2 * buf_ms / 1000)
        num_bufs = 6
        raw_bufs = [ctypes.create_string_buffer(buf_bytes) for _ in range(num_bufs)]
        hdrs = [WAVEHDR() for _ in range(num_bufs)]
        self._last_chunk_at = time.monotonic()

        try:
            for i in range(num_bufs):
                hdrs[i].lpData = ctypes.cast(raw_bufs[i], ctypes.c_char_p)
                hdrs[i].dwBufferLength = buf_bytes
                winmm.waveInPrepareHeader(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(WAVEHDR))
                winmm.waveInAddBuffer(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(WAVEHDR))

            start_rc = winmm.waveInStart(hwi)
            if start_rc != 0:
                self._error = f"마이크 시작 실패 (winmm code {start_rc})"
                return
            while not self._stop.is_set():
                any_done = False
                for i in range(num_bufs):
                    if hdrs[i].dwFlags & WHDR_DONE:
                        any_done = True
                        self._last_chunk_at = time.monotonic()
                        n = hdrs[i].dwBytesRecorded
                        if n > 0:
                            chunk = raw_bufs[i].raw[:n]
                            if self.keep_chunks:
                                self._chunks.append(chunk)
                                self._kept_bytes += len(chunk)
                                while self._kept_bytes > self._max_keep_bytes and len(self._chunks) > 1:
                                    dropped = self._chunks.pop(0)
                                    self._kept_bytes -= len(dropped)
                            if self.on_chunk:
                                try:
                                    self.on_chunk(chunk)
                                except Exception:
                                    pass
                            if self.on_level:
                                samples = struct.unpack(f"<{n // 2}h", chunk)
                                rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples))) / 32768.0
                                level = min(1.0, rms * 6.5)
                                self.on_level(level)
                        hdrs[i].dwBytesRecorded = 0
                        hdrs[i].dwFlags &= ~WHDR_DONE
                        add_rc = winmm.waveInAddBuffer(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(WAVEHDR))
                        if add_rc != 0:
                            self._error = f"마이크 버퍼 재등록 실패 (winmm code {add_rc})"
                            return
                if not any_done:
                    if (time.monotonic() - self._last_chunk_at) > self._stall_timeout_s:
                        self._error = f"마이크 스트림 {self._stall_timeout_s:.0f}초 무응답 (오디오 장치 리셋/슬립 감지)"
                        return
                    time.sleep(0.015)
        finally:
            try:
                winmm.waveInReset(hwi)
            except Exception:
                pass
            for i in range(num_bufs):
                try:
                    winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(WAVEHDR))
                except Exception:
                    pass
            try:
                winmm.waveInClose(hwi)
            except Exception:
                pass
