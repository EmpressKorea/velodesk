"""VeloDesk — Faithful OpenAI Skydive-style Desktop Command Bar & Local Daemon & Flows UI.
Matches Skydive's ultra-clean ChatGPT monochrome aesthetic (Dark & Light modes), top-center
floating pill bar, animated live waveform button, subtle status subtitle with Esc×2 kill switch,
ChatGPT-style popover chat/activity stream, and full Local Daemon & Flows + EK Auto Login controls."""
from __future__ import annotations

import html as _html
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import aura_overlay
import engine_bridge
import fast_actions
import multi_router
import realtime_voice
import speech_filter
import velodesk_engine
import voice_engine
import wake_listener
import win_native

SLASH_COMMANDS: list[tuple[str, str]] = [
    ("/read", "현재 화면 읽고 핵심 요약"),
    ("/translate", "클립보드 또는 화면 텍스트 즉시 번역"),
    ("/yt ", "PC 유튜브 영상 초고속 검색·재생"),
    ("/tv ", "스마트 TV 자동 탐색·유튜브·넷플릭스·검색·전후좌우 리모컨"),
    ("/device ", "다른 IP 기기 스캔·연결·원격 PC/TV/스마트홈/WOL 제어"),
    ("/bench", "Rust + C++20 AVX2 실시간 속도 벤치마크"),
    ("/snap", "화면 캡처 + 컨트롤 마킹 + OCR"),
    ("/shot", "현재 화면 캡처 (Set-of-Mark)"),
    ("/ocr", "화면 글자 추출 (Windows OCR)"),
    ("/guide ", "클릭 없이 화면 위치 안내 표시"),
    ("/open ", "앱 실행 (메모장, 계산기, 크롬 등)"),
    ("/do ", "VeloDesk 네이티브 스크립트 즉시 실행"),
    ("/clear", "대화 내용 및 기억 초기화"),
    ("/hw", "내 PC 하드웨어 사양 + 실시간 CPU/RAM/GPU/디스크 확인"),
    ("/timer ", "음성 알림 타이머 (예: /timer 10분 라면)"),
    ("/downloads", "최근 다운로드 파일 목록·바로 열기"),
    ("/clearmarks", "크롬 화면 색연필 동그라미 즉시 지우기"),
    ("/briefing", "내 PC·크롬·타이머·클립보드 아침 브리핑"),
    ("/layout ", "창 배치 프리셋 (split / coding / focus / shopping)"),
    ("/clip", "스마트 클립보드 기록 검색·재사용"),
    ("/doctor", "VeloDesk 엔진 자가 진단"),
]

SETTINGS_FILE = win_native.data_dir() / "desk-settings.json"
HISTORY_FILE = win_native.data_dir() / "desk-history.json"
WAKE_FILE = win_native.data_dir() / "ui-wake.signal"

HOTKEY_SUMMON = 101     # Ctrl+Alt+Space
HOTKEY_VOICE = 102      # Ctrl+Alt+V
HOTKEY_STOP = 103       # Ctrl+Shift+X
HOTKEY_LIVE_CHAT = 104  # Alt+V (One-key instant live voice conversation)
HOTKEY_SELECTION = 105  # Ctrl+Alt+Q (선택한 글 즉시 AI 작업 — 번역·요약·설명)

MODES = [
    ("act", "화면 제어", "Skydive처럼 화면을 보고 마우스·키보드로 직접 작업"),
    ("guide", "화면 안내", "클릭 없이 화면에 동그라미·화살표로 위치만 안내"),
    ("mesh", "브라우저 메쉬", "Local Daemon & Flows 격리 세션 + EK 자동 로그인"),
    ("direct", "스크립트 즉시 실행", "LLM 대기 없이 VeloDesk 명령 즉시 실행"),
]

QUICK_FLOWS = [
    ("유튜브에 최신 AI 소식 영어 유명한 영상 하나 틀어줘", "YouTube AI 뉴스"),
    ("/read", "현재 화면 요약"),
    ("/translate", "클립보드 번역"),
    ("/ocr", "화면 글자 OCR"),
    ("/bench", "Rust+C++20 벤치마크"),
    ("/doctor", "엔진 자가진단"),
]

THEMES = {
    "dark": {
        "pill_bg": "rgba(17, 19, 25, 248)",
        "pill_border": "rgba(255, 255, 255, 34)",
        "sub_bg": "rgba(15, 18, 24, 245)",
        "panel_bg": "rgba(16, 19, 26, 250)",
        "card_bg": "rgba(28, 32, 42, 242)",
        "input_bg": "rgba(33, 38, 49, 245)",
        "hover_bg": "rgba(56, 189, 248, 28)",
        "ink": "#E8EDF5",
        "ink_strong": "#FFFFFF",
        "ink_muted": "#94A3B8",
        "primary_bg": "#38BDF8",
        "primary_fg": "#071019",
        "primary_hover": "#7DD3FC",
        "user_bubble": "#252C3B",
        "border": "rgba(255, 255, 255, 22)",
        "wave_idle": "#CBD5E1",
        "wave_active": "#38BDF8",
        "stop_bg": "#EF4444",
        "stop_fg": "#FFFFFF",
    },
    "light": {
        "pill_bg": "rgba(255, 255, 255, 250)",
        "pill_border": "rgba(15, 23, 42, 26)",
        "sub_bg": "rgba(248, 250, 252, 248)",
        "panel_bg": "rgba(255, 255, 255, 252)",
        "card_bg": "rgba(241, 245, 249, 245)",
        "input_bg": "rgba(241, 245, 249, 255)",
        "hover_bg": "rgba(2, 132, 199, 18)",
        "ink": "#0F172A",
        "ink_strong": "#020617",
        "ink_muted": "#64748B",
        "primary_bg": "#0284C7",
        "primary_fg": "#FFFFFF",
        "primary_hover": "#0369A1",
        "user_bubble": "#E0F2FE",
        "border": "rgba(15, 23, 42, 16)",
        "wave_idle": "#334155",
        "wave_active": "#0284C7",
        "stop_bg": "#DC2626",
        "stop_fg": "#FFFFFF",
    },
}


def load_settings() -> dict:
    defaults = {
        "mode": "act",
        "backend": "auto",
        "theme": "dark",
        "exclude_from_capture": True,
        "close_on_outside_click": True,
        "voice_auto_run": True,
        "voice_realtime": True,
        "voice_tts": True,
        "voice_filter_external": True,
        "voice_wake_word_only": False,
        "voice_always_wake": True,
        "live_conversation": False,
        "live_idle_timeout_s": 180,
        "whisper_model": "base",
        "show_aura": True,
    }
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
        except Exception:
            pass
    return defaults


def render_markdown_html(text: str, theme: str = "dark") -> str:
    """Fast, safe lightweight Markdown -> Qt RichText HTML renderer for crisp Skydive chat bubbles."""
    t = THEMES.get(theme, THEMES["dark"])
    code_bg = "rgba(255,255,255,0.08)" if theme == "dark" else "rgba(0,0,0,0.06)"
    link_color = "#38BDF8" if theme == "dark" else "#0284C7"

    raw = (text or "").strip()
    if not raw:
        return ""

    # Protect fenced code blocks first
    code_blocks: list[str] = []

    def _stash_code(m: re.Match) -> str:
        code = _html.escape(m.group(1).strip("\n"))
        idx = len(code_blocks)
        code_blocks.append(
            f"<pre style='background:{code_bg}; padding:7px 10px; border-radius:8px; "
            f"font-family:Consolas,monospace; font-size:11.5px; margin:5px 0; white-space:pre-wrap;'>{code}</pre>"
        )
        return f"@@CODEBLOCK{idx}@@"

    s = re.sub(r"```(?:[a-zA-Z0-9_-]+)?\n?(.*?)```", _stash_code, raw, flags=re.S)
    s = _html.escape(s)

    # Inline code
    s = re.sub(
        r"`([^`\n]+)`",
        lambda m: f"<code style='background:{code_bg}; padding:1px 5px; border-radius:4px; font-family:Consolas,monospace; font-size:12px;'>{m.group(1)}</code>",
        s,
    )
    # Bold & italic
    s = re.sub(r"\*\*([^\*\n]+)\*\*", lambda m: f"<b style='color:{t['ink_strong']};'>{m.group(1)}</b>", s)
    s = re.sub(r"(?<!\*)\*([^\*\n]+)\*(?!\*)", r"<i>\1</i>", s)
    # Markdown links [label](url)
    s = re.sub(
        r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
        lambda m: f"<a href='{m.group(2)}' style='color:{link_color}; text-decoration:none;'>{m.group(1)}</a>",
        s,
    )
    # Bare URLs not already inside href='...'
    s = re.sub(
        r"(?<!href=')(?<!href=\")(https?://[^\s<]+)",
        lambda m: f"<a href='{m.group(1)}' style='color:{link_color}; text-decoration:none;'>{m.group(1)}</a>",
        s,
    )
    # Clean bullet list markers & newlines
    lines = []
    for ln in s.splitlines():
        m_li = re.match(r"^\s*[-*•]\s+(.+)$", ln)
        if m_li:
            lines.append(f"&bull;&nbsp;{m_li.group(1)}")
        else:
            lines.append(ln)
    html_out = "<br>".join(lines)
    for idx, blk in enumerate(code_blocks):
        html_out = html_out.replace(f"@@CODEBLOCK{idx}@@", blk)
    return html_out


def save_settings(cfg: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def load_history() -> list[str]:
    if HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data[-60:] if str(x).strip()]
        except Exception:
            pass
    return []


def save_history(items: list[str]) -> None:
    try:
        HISTORY_FILE.write_text(json.dumps(items[-60:], ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------- Crisp Custom Vector Icons (ChatGPT / Skydive Monochrome Style) ----------------

def _icon_canvas(size: int) -> tuple[QtGui.QPixmap, QtGui.QPainter]:
    pix = QtGui.QPixmap(size, size)
    pix.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    return pix, p


def make_mic_icon(color: str, muted: bool = False, size: int = 18) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    c = QtGui.QColor(color)
    pen = QtGui.QPen(c, 1.65)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    cx = size / 2.0
    p.drawRoundedRect(QtCore.QRectF(cx - 2.4, 2.6, 4.8, 7.6), 2.4, 2.4)
    p.drawArc(QtCore.QRectF(cx - 4.9, 4.6, 9.8, 8.2), 180 * 16, 180 * 16)
    p.drawLine(QtCore.QPointF(cx, 12.8), QtCore.QPointF(cx, 15.6))
    p.drawLine(QtCore.QPointF(cx - 2.8, 15.6), QtCore.QPointF(cx + 2.8, 15.6))
    if muted:
        slash = QtGui.QPen(QtGui.QColor("#EF4444"), 1.8)
        slash.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(slash)
        p.drawLine(QtCore.QPointF(3.2, 14.8), QtCore.QPointF(size - 3.2, 3.2))
    p.end()
    return QtGui.QIcon(pix)


def make_screen_icon(color: str, active_dot: Optional[str] = None, size: int = 18) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    c = QtGui.QColor(color)
    pen = QtGui.QPen(c, 1.55)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QtCore.QRectF(2.2, 3.2, 13.6, 9.2), 2.0, 2.0)
    p.drawLine(QtCore.QPointF(6.2, 15.2), QtCore.QPointF(11.8, 15.2))
    p.drawLine(QtCore.QPointF(9.0, 12.4), QtCore.QPointF(9.0, 15.2))
    if active_dot:
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(active_dot))
        p.drawEllipse(QtCore.QPointF(14.5, 4.2), 2.6, 2.6)
    p.end()
    return QtGui.QIcon(pix)


def make_arrow_up_icon(color: str, size: int = 18) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    pen = QtGui.QPen(QtGui.QColor(color), 2.0)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    cx = size / 2.0
    p.drawLine(QtCore.QPointF(cx, 13.8), QtCore.QPointF(cx, 4.4))
    p.drawLine(QtCore.QPointF(cx - 4.0, 8.2), QtCore.QPointF(cx, 4.2))
    p.drawLine(QtCore.QPointF(cx + 4.0, 8.2), QtCore.QPointF(cx, 4.2))
    p.end()
    return QtGui.QIcon(pix)


def make_stop_icon(color: str, size: int = 18) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(color))
    p.drawRoundedRect(QtCore.QRectF(5.0, 5.0, 8.0, 8.0), 1.8, 1.8)
    p.end()
    return QtGui.QIcon(pix)


def make_wave_icon(color: str, size: int = 18) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(color))
    heights = [5.0, 10.5, 13.5, 9.0, 5.5]
    bw = 1.9
    gap = 1.5
    sx = (size - (5 * bw + 4 * gap)) / 2.0
    cy = size / 2.0
    for i, bh in enumerate(heights):
        p.drawRoundedRect(QtCore.QRectF(sx + i * (bw + gap), cy - bh / 2.0, bw, bh), 0.95, 0.95)
    p.end()
    return QtGui.QIcon(pix)


def make_close_icon(color: str, size: int = 16) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    pen = QtGui.QPen(QtGui.QColor(color), 1.6)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(QtCore.QPointF(4.4, 4.4), QtCore.QPointF(size - 4.4, size - 4.4))
    p.drawLine(QtCore.QPointF(size - 4.4, 4.4), QtCore.QPointF(4.4, size - 4.4))
    p.end()
    return QtGui.QIcon(pix)


def make_keyboard_icon(color: str, size: int = 16) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    pen = QtGui.QPen(QtGui.QColor(color), 1.4)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QtCore.QRectF(1.8, 3.6, size - 3.6, size - 7.2), 2.4, 2.4)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(color))
    for kx in (4.2, 6.8, 9.4, 11.8):
        p.drawEllipse(QtCore.QPointF(kx, 6.6), 0.85, 0.85)
    p.drawRoundedRect(QtCore.QRectF(4.6, 9.2, size - 9.2, 1.5), 0.75, 0.75)
    p.end()
    return QtGui.QIcon(pix)


def make_chevron_icon(color: str, up: bool = False, size: int = 16) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    pen = QtGui.QPen(QtGui.QColor(color), 1.6)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    if up:
        p.drawLine(QtCore.QPointF(4.2, 10.0), QtCore.QPointF(8.0, 6.2))
        p.drawLine(QtCore.QPointF(8.0, 6.2), QtCore.QPointF(11.8, 10.0))
    else:
        p.drawLine(QtCore.QPointF(4.2, 6.4), QtCore.QPointF(8.0, 10.2))
        p.drawLine(QtCore.QPointF(8.0, 10.2), QtCore.QPointF(11.8, 6.4))
    p.end()
    return QtGui.QIcon(pix)


def make_tray_icon(active: bool = False, size: int = 64) -> QtGui.QIcon:
    pix, p = _icon_canvas(size)
    bg = QtGui.QColor("#0EA5E9" if active else "#18181B")
    p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 65), 2.5))
    p.setBrush(bg)
    p.drawEllipse(QtCore.QRectF(4, 4, size - 8, size - 8))
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor("#FFFFFF"))
    heights = [14, 28, 36, 24, 14]
    bw, gap = 4.6, 3.6
    sx = (size - (5 * bw + 4 * gap)) / 2.0
    for i, bh in enumerate(heights):
        p.drawRoundedRect(QtCore.QRectF(sx + i * (bw + gap), (size - bh) / 2.0, bw, bh), 2.3, 2.3)
    p.end()
    return QtGui.QIcon(pix)


# ---------------- Skydive Signature Waveform Pill Widget ----------------

class SkydiveWaveformButton(QtWidgets.QWidget):
    """Skydive's signature animated 5-bar waveform control on the left of the pill.
    - Idle: subtle crisp monochrome waveform bars (click to start live voice Skydive)
    - Listening: fluid real-time audio-reactive white/sky bars inside a luminous pill (click to end voice)
    - Running/Guiding: rhythmic wave ripple indicating active desktop control"""

    clicked = QtCore.Signal()
    doubleClicked = QtCore.Signal()

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setToolTip("클릭: 음성 연결 시작/종료 · 더블클릭: 상단 중앙 정렬")
        self._state = "idle"
        self._theme = "dark"
        self._phase = 0.0
        self._level = 0.0
        self._bars = [0.28, 0.55, 0.78, 0.52, 0.28]

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(26)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, level))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)

    def _tick(self) -> None:
        if self._state == "idle":
            self._phase = (self._phase + 0.035) % math.tau
            rest = [0.24, 0.48, 0.66, 0.44, 0.24]
            for i, base in enumerate(rest):
                target = base + 0.04 * math.sin(self._phase + i * 0.7)
                self._bars[i] += (target - self._bars[i]) * 0.18
        elif self._state == "listening":
            self._phase = (self._phase + 0.18) % math.tau
            weights = [0.52, 0.88, 1.0, 0.85, 0.50]
            for i, w in enumerate(weights):
                target = 0.22 + (0.76 * max(0.22, self._level) * w) + 0.10 * math.sin(self._phase * 1.9 + i * 1.1)
                self._bars[i] += (max(0.18, min(1.0, target)) - self._bars[i]) * 0.45
        else:
            self._phase = (self._phase + 0.15) % math.tau
            for i in range(5):
                target = 0.34 + 0.46 * (0.5 + 0.5 * math.sin(self._phase - i * 0.85))
                self._bars[i] += (target - self._bars[i]) * 0.32
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        t = THEMES[self._theme]
        cx, cy = self.width() / 2.0, self.height() / 2.0

        # Circular pill badge background
        if self._state == "listening":
            bg = QtGui.QColor("#0EA5E9")
            bar_color = QtGui.QColor("#FFFFFF")
        elif self._state == "running":
            bg = QtGui.QColor(t["primary_bg"])
            bar_color = QtGui.QColor(t["primary_fg"])
        elif self._state == "guiding":
            bg = QtGui.QColor("#8B5CF6")
            bar_color = QtGui.QColor("#FFFFFF")
        elif self._state == "paused":
            bg = QtGui.QColor("#F59E0B")
            bar_color = QtGui.QColor("#111111")
        elif self._state == "done":
            bg = QtGui.QColor("#10B981")
            bar_color = QtGui.QColor("#FFFFFF")
        elif self._state == "error":
            bg = QtGui.QColor("#EF4444")
            bar_color = QtGui.QColor("#FFFFFF")
        else:
            bg = QtGui.QColor(255, 255, 255, 16) if self._theme == "dark" else QtGui.QColor(0, 0, 0, 12)
            bar_color = QtGui.QColor(t["wave_idle"])

        if self._state == "idle":
            # Clean minimal Skydive ring / emblem when idle (distinct from the right-side primary waveform button)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawEllipse(QtCore.QPointF(cx, cy), 15.0, 15.0)
            ring = QtGui.QPen(bar_color, 1.8)
            p.setPen(ring)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            r = 6.2 + 0.35 * math.sin(self._phase)
            p.drawEllipse(QtCore.QPointF(cx, cy), r, r)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(bar_color)
            p.drawEllipse(QtCore.QPointF(cx, cy), 2.1, 2.1)
            p.end()
            return

        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawEllipse(QtCore.QPointF(cx, cy), 16.0, 16.0)

        # 5 crisp rounded waveform bars
        p.setBrush(bar_color)
        bw = 2.2
        gap = 2.1
        total_w = 5 * bw + 4 * gap
        sx = cx - total_w / 2.0
        for i, b in enumerate(self._bars):
            bh = 4.0 + b * 12.5
            p.drawRoundedRect(QtCore.QRectF(sx + i * (bw + gap), cy - bh / 2.0, bw, bh), 1.1, 1.1)
        p.end()


class CommandLineEdit(QtWidgets.QLineEdit):
    """Frameless Skydive prompt input with Up/Down history, slash-menu nav & Escape handling."""

    escapePressed = QtCore.Signal()
    navUp = QtCore.Signal()
    navDown = QtCore.Signal()
    tabPressed = QtCore.Signal()

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self._history: list[str] = []
        self._hist_idx: int = -1
        self.slash_menu_active: bool = False

    def push_history(self, cmd: str) -> None:
        c = cmd.strip()
        if c and (not self._history or self._history[-1] != c):
            self._history.append(c)
            if len(self._history) > 60:
                self._history.pop(0)
        self._hist_idx = len(self._history)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.escapePressed.emit()
            return
        if self.slash_menu_active:
            if event.key() == QtCore.Qt.Key.Key_Up:
                self.navUp.emit()
                return
            if event.key() == QtCore.Qt.Key.Key_Down:
                self.navDown.emit()
                return
            if event.key() == QtCore.Qt.Key.Key_Tab:
                self.tabPressed.emit()
                return
        if event.key() == QtCore.Qt.Key.Key_Up and self._history:
            self._hist_idx = max(0, self._hist_idx - 1)
            self.setText(self._history[self._hist_idx])
            return
        if event.key() == QtCore.Qt.Key.Key_Down and self._history:
            self._hist_idx = min(len(self._history), self._hist_idx + 1)
            self.setText(self._history[self._hist_idx] if self._hist_idx < len(self._history) else "")
            return
        super().keyPressEvent(event)


class SignalBridge(QtCore.QObject):
    statusChanged = QtCore.Signal(str, str)
    logAdded = QtCore.Signal(str, str)
    streamUpdated = QtCore.Signal(str)
    screenshotReady = QtCore.Signal(str)
    taskFinished = QtCore.Signal(bool, str)
    meshRefreshed = QtCore.Signal(str, str)
    aiTestDone = QtCore.Signal(str, bool, int, str)
    localDiscoverDone = QtCore.Signal(str)
    audioLevel = QtCore.Signal(float)
    voicePartial = QtCore.Signal(str)
    voiceStatus = QtCore.Signal(str)
    voiceTranscribed = QtCore.Signal(str, str)
    speechFilterDone = QtCore.Signal(bool, str, str)
    wakeWordDetected = QtCore.Signal(str)
    doubleEscPressed = QtCore.Signal()
    relistenRequested = QtCore.Signal()
    hubHealthReady = QtCore.Signal(str)
    selectionGrabbed = QtCore.Signal(str)


class HotkeyEventFilter(QtCore.QAbstractNativeEventFilter):
    def __init__(self, on_hotkey):
        super().__init__()
        self._on_hotkey = on_hotkey

    def nativeEventFilter(self, eventType, message):
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            import ctypes.wintypes as wt

            msg = wt.MSG.from_address(int(message))
            if msg.message == win_native.WM_HOTKEY:
                self._on_hotkey(int(msg.wParam))
                return True, 0
        return False, 0


class VeloDeskDesk(QtWidgets.QWidget):
    """Exact OpenAI Skydive-style top-center floating pill + subtle subtitle + clean ChatGPT popover."""

    ISLAND_IDLE_W = 264
    ISLAND_LIVE_W = 396
    ISLAND_H = 44
    PILL_W = 584
    PILL_H = 52
    TOAST_W = 420
    SUB_H = 30
    PANEL_W = 620
    PANEL_H = 468
    SLASH_H = 168
    PAD = 18

    def __init__(self, exclude_override: Optional[bool] = None, theme_override: Optional[str] = None):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle("VeloDesk")

        self.cfg = load_settings()
        if exclude_override is not None:
            self.cfg["exclude_from_capture"] = exclude_override
        if theme_override is not None:
            self.cfg["theme"] = theme_override

        self.theme = self.cfg.get("theme", "dark")
        if self.theme not in THEMES:
            self.theme = "dark"
        self.mode = self.cfg.get("mode", "act")
        self.backend = self.cfg.get("backend", "auto")
        self._state = "idle"
        self._composer_open = False
        self._panel_open = False
        self._panel_pinned = False
        self._panel_opened_at = 0.0
        self._slash_open = False
        self._sub_visible = False
        self._toast_visible = False
        self._live_caption_text = ""
        self._base_sub_label = ""
        self._drag_offset: Optional[QtCore.QPoint] = None
        self._task_started_at = 0.0
        self._recording = False
        self._mic: Optional[win_native.MicRecorder] = None
        self._rt_voice: Optional[realtime_voice.RealtimeVoiceSession] = None
        self._voice_heard_speech = False
        self._voice_silence_since = 0.0
        self._voice_peak_level = 0.0
        self._last_input_was_voice = False
        self._last_input_was_typed = False
        self._silent_this_turn = False
        self._live_conv = False
        self.speaker = voice_engine.StreamingVoiceSpeaker(
            preferred_engine=str(self.cfg.get("voice_engine", "auto")),
            speed=float(self.cfg.get("voice_speed", 1.08)),
        )
        self._last_wake_mtime = WAKE_FILE.stat().st_mtime if WAKE_FILE.exists() else 0.0
        init_live = engine_bridge.get_status_snapshot().get("live") or {}
        self._last_live_time = str(init_live.get("time", "")) if init_live.get("state") != "running" else ""
        self._external_active = False

        # Structured chat entries & smooth throttled live streaming
        self._chat_entries: list[dict] = []
        self._streaming_text: str = ""
        self._last_ai_text: str = ""
        self._last_shot_path: str = ""
        self._stream_dirty: bool = False
        self._outside_mouse_was_down: bool = False
        self._mesh_refreshing: bool = False
        self._hub_refreshing: bool = False
        self._step_trail: list[str] = []

        self.signals = SignalBridge()
        self.runner = engine_bridge.CommandRunner()
        self.aura = aura_overlay.ScreenEdgeAura(exclude_from_capture=bool(self.cfg["exclude_from_capture"]))
        self.esc_watcher = win_native.DoubleEscWatcher(lambda: self.signals.doubleEscPressed.emit())

        self._build_ui()
        self.input_box._history = load_history()
        self.input_box._hist_idx = len(self.input_box._history)
        self._connect_signals()
        self._apply_theme()
        self._sync_mode_ui()
        self._sync_primary_btn()
        self._resize_window()
        self._snap_top_center()
        self._setup_tray()

        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(300)
        self._poll_timer.timeout.connect(self._poll_telemetry)
        self._poll_timer.start()

        # Live elapsed stopwatch + smooth 30fps stream flush
        self._ui_tick_timer = QtCore.QTimer(self)
        self._ui_tick_timer.setInterval(60)
        self._ui_tick_timer.timeout.connect(self._on_ui_tick)
        self._ui_tick_timer.start()

        # Active ONLY while popover is open (0% CPU when collapsed): detects external clicks even without focus
        self._outside_click_timer = QtCore.QTimer(self)
        self._outside_click_timer.setInterval(65)
        self._outside_click_timer.timeout.connect(self._check_outside_click)

        self._done_reset_timer = QtCore.QTimer(self)
        self._done_reset_timer.setSingleShot(True)
        self._done_reset_timer.timeout.connect(self._reset_after_done)

        self._toast_timer = QtCore.QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)

        # Keyboard shortcuts for fast UX
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+L"), self, self._clear_chat)
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Shift+C"), self, self._copy_last_reply)

        # Pre-warm persistent Gemini 4 Neon (`agy`) + OpenAI Skydive Fast + local Whisper (base) in background
        try:
            import agy_neon_engine
            agy_neon_engine.warmup_async()
        except Exception:
            pass
        velodesk_engine.warmup_connection_async()
        w_model = str(self.cfg.get("whisper_model", "base") or "base")
        if w_model == "tiny":
            w_model = "base"
            self.cfg["whisper_model"] = "base"
            save_settings(self.cfg)
        realtime_voice.warmup_local_whisper_async(w_model)
        try:
            import workspace_memory
            workspace_memory.warmup_async()
        except Exception:
            pass
        try:
            import clipboard_vault
            clipboard_vault.get_vault().start_watcher()
        except Exception:
            pass

        self._last_voice_activity_at = time.monotonic()
        self._consecutive_ignored_speech = 0
        self.wake_listener = wake_listener.WakeWordListener(
            on_wake=lambda cmd: self.signals.wakeWordDetected.emit(cmd),
            is_busy=lambda: bool(self._recording or self.speaker.is_speaking or self._live_conv),
            model_size=w_model,
        )
        if self.cfg.get("voice_always_wake", True):
            self._live_conv = False
            QtCore.QTimer.singleShot(900, self.wake_listener.start)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        hwnd = int(self.winId())
        win_native.set_exclude_from_capture(hwnd, bool(self.cfg["exclude_from_capture"]))
        self._register_hotkeys()
        self.esc_watcher.start()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        hwnd = int(self.winId())
        for hk in (HOTKEY_SUMMON, HOTKEY_VOICE, HOTKEY_STOP, HOTKEY_LIVE_CHAT, HOTKEY_SELECTION):
            win_native.unregister_hotkey(hwnd, hk)
        try:
            import clipboard_vault
            clipboard_vault.get_vault().stop_watcher()
        except Exception:
            pass
        self.esc_watcher.stop()
        if hasattr(self, "wake_listener"):
            self.wake_listener.stop()
        self.speaker.stop()
        self.runner.stop()
        self.aura.close()
        super().closeEvent(event)

    def _register_hotkeys(self) -> None:
        hwnd = int(self.winId())
        win_native.register_hotkey(hwnd, HOTKEY_SUMMON, win_native.MOD_CONTROL | win_native.MOD_ALT, win_native.VK_SPACE)
        win_native.register_hotkey(hwnd, HOTKEY_VOICE, win_native.MOD_CONTROL | win_native.MOD_ALT, win_native.VK_V)
        win_native.register_hotkey(hwnd, HOTKEY_LIVE_CHAT, win_native.MOD_ALT, win_native.VK_V)
        win_native.register_hotkey(hwnd, HOTKEY_STOP, win_native.MOD_CONTROL | win_native.MOD_SHIFT, win_native.VK_X)
        win_native.register_hotkey(hwnd, HOTKEY_SELECTION, win_native.MOD_CONTROL | win_native.MOD_ALT, 0x51)

    def handle_hotkey(self, hk_id: int) -> None:
        if hk_id == HOTKEY_SUMMON:
            self.summon()
        elif hk_id in (HOTKEY_VOICE, HOTKEY_LIVE_CHAT):
            self._hotkey_instant_talk()
        elif hk_id == HOTKEY_SELECTION:
            self._hotkey_selection_copilot()
        elif hk_id == HOTKEY_STOP:
            self._set_live_conv(False)
            self._stop_current()

    def _hotkey_selection_copilot(self) -> None:
        """Ctrl+Alt+Q: Capture currently selected text in ANY app and open VeloDesk ready to act."""
        def _grab() -> None:
            try:
                import clipboard_vault
                txt = clipboard_vault.grab_selected_text()
            except Exception:
                txt = ""
            self.signals.selectionGrabbed.emit(txt)

        threading.Thread(target=_grab, name="velodesk-sel-grab", daemon=True).start()

    def _open_selection_prompt(self, txt: str) -> None:
        self.summon(focus_input=True)
        if txt:
            preview = re.sub(r"\s+", " ", txt)[:120]
            self._append_chat("info", f"📋 선택된 글 감지됨 ({len(txt)}자): \"{preview}{'...' if len(txt) > 120 else ''}\"")
            self.input_box.setText("방금 선택한 글 핵심 요약하고 자연스럽게 번역해줘")
            self.input_box.selectAll()
            self._sync_primary_btn()
        else:
            self._append_chat("info", "선택된 글이 없어 클립보드/화면 기준으로 바로 물어보실 수 있어요.")

    def _hotkey_instant_talk(self) -> None:
        self.summon(focus_input=False)
        if self._recording:
            self._stop_voice(run_transcribe=True)
            return
        if not self._live_conv:
            self._set_live_conv(True)
        self.speaker.stop()
        if self.runner.is_running:
            self.runner.stop(silent=True)
        self._start_voice()

    def summon(self, focus_input: bool = True) -> None:
        if not self.isVisible():
            self.show()
        win_native.force_foreground(int(self.winId()))
        self.raise_()
        self.activateWindow()
        if focus_input:
            self._set_composer_open(True)
            self.input_box.setFocus()
            self.input_box.selectAll()

    def _snap_top_center(self) -> None:
        screen = QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos()) or QtGui.QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + 8
        self.move(x, y)

    # ---------------- Outside-Click Auto-Close (Closes Conversation Popover Smoothly) ----------------

    def _can_auto_close_panel(self) -> bool:
        if (not self._panel_open and not self._composer_open) or self._panel_pinned:
            return False
        if not self.cfg.get("close_on_outside_click", True):
            return False
        if QtWidgets.QApplication.activePopupWidget() is not None:
            return False
        if time.monotonic() - self._panel_opened_at < 0.28:
            return False
        if self._composer_open and self.input_box.text().strip():
            return False
        if self.runner.is_running or self.speaker.is_speaking:
            return False
        return True

    def event(self, event: QtCore.QEvent) -> bool:
        if event.type() == QtCore.QEvent.Type.WindowDeactivate:
            if self._slash_open:
                self._hide_slash_menu()
            if self._can_auto_close_panel() and not self._live_conv:
                QtCore.QTimer.singleShot(35, self._maybe_close_on_deactivate)
        return super().event(event)

    def _maybe_close_on_deactivate(self) -> None:
        if not self.isActiveWindow() and self._can_auto_close_panel() and not self._live_conv:
            self._collapse_to_island()

    def _check_outside_click(self) -> None:
        if not self._panel_open and not self._composer_open:
            self._outside_click_timer.stop()
            self._outside_mouse_was_down = False
            return
        down = win_native.is_mouse_button_down()
        if down and not self._outside_mouse_was_down:
            if self._can_auto_close_panel():
                qpos = QtGui.QCursor.pos()
                rect = self.frameGeometry()
                if not rect.contains(qpos):
                    self._collapse_to_island()
        self._outside_mouse_was_down = down

    def _collapse_to_island(self) -> None:
        if self._slash_open:
            self._hide_slash_menu()
        if self._panel_open:
            self._set_panel_open(False)
        if self._composer_open:
            self._set_composer_open(False)

    def _set_composer_open(self, open_: bool) -> None:
        self._composer_open = bool(open_)
        if self._composer_open:
            self._panel_opened_at = time.monotonic()
            self._outside_mouse_was_down = win_native.is_mouse_button_down()
            if not self._outside_click_timer.isActive():
                self._outside_click_timer.start()
        self._sync_island_chrome()
        if self._composer_open:
            self.input_box.setFocus()

    def _sync_island_chrome(self) -> None:
        expanded = self._composer_open or self._panel_open
        self.island_caption.setVisible(not expanded)
        self.type_btn.setVisible(not expanded)
        self.input_box.setVisible(expanded)
        self.mic_btn.setVisible(expanded)
        self.screen_btn.setVisible(expanded)
        self.primary_btn.setVisible(expanded)
        if not expanded:
            self.sub_pill.hide()
            self._sub_visible = False
        self._update_island_caption()
        self._resize_window()

    def _update_island_caption(self) -> None:
        if self._live_caption_text:
            txt = self._live_caption_text
        elif self._state == "listening":
            txt = "듣는 중..."
        elif self._state == "running":
            txt = self._base_sub_label or "처리 중..."
        elif self._state == "done" and self._base_sub_label:
            txt = self._base_sub_label
        elif self._live_conv:
            txt = "Velo · 듣는 중"
        elif self.cfg.get("voice_always_wake", True):
            txt = "헤이 벨로 대기"
        else:
            txt = "Velo"
        if len(txt) > 38:
            txt = txt[:37] + "…"
        self.island_caption.setText(txt)

    def _show_toast(self, text: str, elapsed: float = 0.0, ms: int = 4200) -> None:
        if self._panel_open:
            return
        clean = re.sub(r"\s+", " ", re.sub(r"[`*_#>\[\]]+", "", (text or "")).strip())
        if not clean:
            return
        if len(clean) > 115:
            clean = clean[:114] + "…"
        suffix = f"  ·  {elapsed:.1f}s" if elapsed and elapsed > 0.05 else ""
        self.toast_label.setText(f"{clean}{suffix}")
        self._toast_visible = True
        self.toast_card.show()
        self._resize_window()
        self._toast_timer.start(max(1600, ms))

    def _hide_toast(self) -> None:
        if self._toast_visible:
            self._toast_visible = False
            self.toast_card.hide()
            self._resize_window()

    # ---------------- UI Construction (Exact Skydive Pill + Subtitle + Popover) ----------------

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(self.PAD, self.PAD, self.PAD, self.PAD)
        outer.setSpacing(6)
        outer.setAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignTop)

        # 1. Morphing Ambient Dynamic Island / On-Demand Composer Capsule
        self.pill = QtWidgets.QFrame()
        self.pill.setObjectName("skydivePill")
        self.pill.setFixedSize(self.ISLAND_IDLE_W, self.ISLAND_H)
        shadow = QtWidgets.QGraphicsDropShadowEffect(self.pill)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QtGui.QColor(0, 0, 0, 125))
        self.pill.setGraphicsEffect(shadow)

        row = QtWidgets.QHBoxLayout(self.pill)
        row.setContentsMargins(6, 4, 8, 4)
        row.setSpacing(5)

        self.wave_btn = SkydiveWaveformButton()
        row.addWidget(self.wave_btn)

        self.island_caption = QtWidgets.QLabel("Velo · 듣는 중")
        self.island_caption.setObjectName("islandCaption")
        self.island_caption.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.island_caption.mousePressEvent = lambda _e: self._set_composer_open(True)
        row.addWidget(self.island_caption, 1)

        self.input_box = CommandLineEdit()
        self.input_box.setObjectName("promptInput")
        self.input_box.setPlaceholderText("무엇이든 말하거나 입력하세요...")
        self.input_box.hide()
        row.addWidget(self.input_box, 1)

        self.type_btn = QtWidgets.QPushButton()
        self.type_btn.setObjectName("toolCircle")
        self.type_btn.setFixedSize(28, 28)
        self.type_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.type_btn)

        self.mic_btn = QtWidgets.QPushButton()
        self.mic_btn.setObjectName("toolCircle")
        self.mic_btn.setFixedSize(30, 30)
        self.mic_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.mic_btn.hide()
        row.addWidget(self.mic_btn)

        self.screen_btn = QtWidgets.QPushButton()
        self.screen_btn.setObjectName("toolCircle")
        self.screen_btn.setFixedSize(30, 30)
        self.screen_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.screen_btn.hide()
        row.addWidget(self.screen_btn)

        self.primary_btn = QtWidgets.QPushButton()
        self.primary_btn.setObjectName("primaryCircle")
        self.primary_btn.setFixedSize(32, 32)
        self.primary_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.primary_btn.hide()
        row.addWidget(self.primary_btn)

        self.expand_btn = QtWidgets.QPushButton()
        self.expand_btn.setObjectName("toolCircle")
        self.expand_btn.setFixedSize(26, 26)
        self.expand_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.expand_btn)

        self.close_btn = QtWidgets.QPushButton()
        self.close_btn.setObjectName("toolCircle")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.close_btn)

        outer.addWidget(self.pill, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        self.toast_card = QtWidgets.QFrame()
        self.toast_card.setObjectName("toastCard")
        self.toast_card.setFixedWidth(self.TOAST_W)
        t_shadow = QtWidgets.QGraphicsDropShadowEffect(self.toast_card)
        t_shadow.setBlurRadius(22)
        t_shadow.setOffset(0, 6)
        t_shadow.setColor(QtGui.QColor(0, 0, 0, 110))
        self.toast_card.setGraphicsEffect(t_shadow)
        t_lay = QtWidgets.QHBoxLayout(self.toast_card)
        t_lay.setContentsMargins(14, 9, 10, 9)
        t_lay.setSpacing(8)
        self.toast_label = QtWidgets.QLabel("")
        self.toast_label.setObjectName("toastLabel")
        self.toast_label.setWordWrap(True)
        t_lay.addWidget(self.toast_label, 1)
        self.toast_more_btn = QtWidgets.QPushButton("기록 ›")
        self.toast_more_btn.setObjectName("ghostSmall")
        self.toast_more_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.toast_more_btn.clicked.connect(lambda: (self._hide_toast(), self._open_panel(tab=0)))
        t_lay.addWidget(self.toast_more_btn, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.toast_card.hide()
        outer.addWidget(self.toast_card, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        # 2. Skydive Signature Subtle Centered Status Pill underneath
        self.sub_pill = QtWidgets.QFrame()
        self.sub_pill.setObjectName("subPill")
        self.sub_pill.setFixedHeight(self.SUB_H)
        sub_lay = QtWidgets.QHBoxLayout(self.sub_pill)
        sub_lay.setContentsMargins(12, 0, 8, 0)
        sub_lay.setSpacing(8)

        self.sub_dot = QtWidgets.QLabel("●")
        self.sub_dot.setObjectName("subDot")
        sub_lay.addWidget(self.sub_dot)

        self.sub_label = QtWidgets.QLabel("")
        self.sub_label.setObjectName("subLabel")
        sub_lay.addWidget(self.sub_label)

        self.sub_hint = QtWidgets.QLabel("Esc ×2 중지")
        self.sub_hint.setObjectName("subHint")
        sub_lay.addWidget(self.sub_hint)

        self.sub_stop = QtWidgets.QPushButton("중지")
        self.sub_stop.setObjectName("subStop")
        self.sub_stop.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.sub_stop.setFixedHeight(20)
        sub_lay.addWidget(self.sub_stop)

        self.sub_pill.hide()
        outer.addWidget(self.sub_pill, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        # 2b. Floating Slash-Command Autocomplete Palette (shown when typing '/')
        self.slash_list = QtWidgets.QListWidget()
        self.slash_list.setObjectName("slashList")
        self.slash_list.setFixedSize(self.PILL_W, self.SLASH_H)
        self.slash_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.slash_list.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.slash_list.hide()
        outer.addWidget(self.slash_list, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        # 3. Clean ChatGPT-style Expandable Popover Panel
        self.panel = QtWidgets.QFrame()
        self.panel.setObjectName("popoverPanel")
        self.panel.setFixedSize(self.PANEL_W, self.PANEL_H)
        p_shadow = QtWidgets.QGraphicsDropShadowEffect(self.panel)
        p_shadow.setBlurRadius(28)
        p_shadow.setOffset(0, 10)
        p_shadow.setColor(QtGui.QColor(0, 0, 0, 115))
        self.panel.setGraphicsEffect(p_shadow)

        p_lay = QtWidgets.QVBoxLayout(self.panel)
        p_lay.setContentsMargins(14, 12, 14, 12)
        p_lay.setSpacing(10)

        # Header row: clean tabs + context badge + copy + pin + light/dark toggle + new chat
        nav = QtWidgets.QHBoxLayout()
        nav.setSpacing(4)
        self.tab_btns: list[QtWidgets.QPushButton] = []
        for idx, title in enumerate(["대화", "도구함", "AI 연결", "메쉬", "설정"]):
            b = QtWidgets.QPushButton(title)
            b.setObjectName("tabBtn")
            b.setCheckable(True)
            b.setChecked(idx == 0)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, i=idx: self._switch_tab(i))
            self.tab_btns.append(b)
            nav.addWidget(b)
        nav.addStretch(1)

        self.context_badge = QtWidgets.QLabel("화면 제어 · Fast")
        self.context_badge.setObjectName("contextBadge")
        nav.addWidget(self.context_badge)

        self.copy_btn = QtWidgets.QPushButton("복사")
        self.copy_btn.setObjectName("ghostSmall")
        self.copy_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setToolTip("마지막 AI 답변 복사 (Ctrl+Shift+C)")
        nav.addWidget(self.copy_btn)

        self.pin_btn = QtWidgets.QPushButton("고정")
        self.pin_btn.setObjectName("ghostSmall")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(False)
        self.pin_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.pin_btn.setToolTip("켜면 바깥 화면을 눌러도 대화창이 닫히지 않습니다")
        nav.addWidget(self.pin_btn)

        self.theme_btn = QtWidgets.QPushButton("☀")
        self.theme_btn.setObjectName("ghostSmall")
        self.theme_btn.setFixedSize(28, 24)
        self.theme_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.theme_btn.setToolTip("다크 / 라이트 테마 전환")
        nav.addWidget(self.theme_btn)

        self.clear_btn = QtWidgets.QPushButton("새 대화")
        self.clear_btn.setObjectName("ghostSmall")
        self.clear_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.clear_btn.setToolTip("대화 초기화 (Ctrl+L)")
        nav.addWidget(self.clear_btn)

        p_lay.addLayout(nav)

        self.pages = QtWidgets.QStackedWidget()
        self.pages.addWidget(self._build_chat_page())
        self.pages.addWidget(self._build_hub_page())
        self.pages.addWidget(self._build_ai_connect_page())
        self.pages.addWidget(self._build_mesh_page())
        self.pages.addWidget(self._build_settings_page())
        p_lay.addWidget(self.pages, 1)

        self.panel.hide()
        outer.addWidget(self.panel, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

    def _build_chat_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # Live Step Timeline Ribbon (transparent real-time agent step observability)
        self.step_timeline = QtWidgets.QLabel("")
        self.step_timeline.setObjectName("stepTimeline")
        self.step_timeline.setWordWrap(True)
        self.step_timeline.hide()
        lay.addWidget(self.step_timeline)

        self.chat_view = QtWidgets.QTextBrowser()
        self.chat_view.setObjectName("chatView")
        self.chat_view.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self.chat_view.setOpenExternalLinks(True)
        lay.addWidget(self.chat_view, 1)

        self.shot_preview = QtWidgets.QLabel()
        self.shot_preview.setObjectName("shotPreview")
        self.shot_preview.setFixedHeight(104)
        self.shot_preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.shot_preview.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.shot_preview.setToolTip("클릭하여 원본 스크린샷 열기")
        self.shot_preview.mousePressEvent = lambda _e: (
            os.startfile(self._last_shot_path) if self._last_shot_path and Path(self._last_shot_path).exists() else None
        )
        self.shot_preview.hide()
        lay.addWidget(self.shot_preview)

        # Subtle bottom suggestion chips (2026 Quick Actions + Live Conversation toggle)
        chips = QtWidgets.QHBoxLayout()
        chips.setSpacing(6)
        for label, cmd in [
            ("브리핑", "/briefing"),
            ("페이지 요약", "현재 크롬 페이지 핵심 요약해줘"),
            ("PC 상태", "/hw"),
            ("연필 지우기", "/clearmarks"),
        ]:
            b = QtWidgets.QPushButton(label)
            b.setObjectName("subtleChip")
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, c=cmd: self._run_quick(c))
            chips.addWidget(b)

        hub_chip = QtWidgets.QPushButton("도구함")
        hub_chip.setObjectName("subtleChip")
        hub_chip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        hub_chip.setToolTip("클립보드 기록 · PC 상태 · 타이머 · 창 프리셋 열기")
        hub_chip.clicked.connect(lambda: self._switch_tab(1))
        chips.addWidget(hub_chip)

        self.live_conv_chip = QtWidgets.QPushButton("대화 모드")
        self.live_conv_chip.setObjectName("subtleChip")
        self.live_conv_chip.setCheckable(True)
        self.live_conv_chip.setChecked(self._live_conv)
        self.live_conv_chip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.live_conv_chip.setToolTip("켜면 음성 답변 후 자동으로 다음 명령을 듣습니다 ('그만'으로 종료)")
        self.live_conv_chip.toggled.connect(self._set_live_conv)
        chips.addWidget(self.live_conv_chip)

        chips.addStretch(1)
        lay.addLayout(chips)
        return page

    def _build_hub_page(self) -> QtWidgets.QWidget:
        """2026 VeloDesk Productivity Hub: Live PC Telemetry, 1-Click Actions, Timers & Smart Clipboard Vault."""
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        health_card = QtWidgets.QFrame()
        health_card.setObjectName("hubCard")
        hc_lay = QtWidgets.QHBoxLayout(health_card)
        hc_lay.setContentsMargins(11, 8, 9, 8)
        hc_lay.setSpacing(8)
        self.hub_health_lbl = QtWidgets.QLabel("PC 상태 불러오는 중...")
        self.hub_health_lbl.setObjectName("hubHealthLbl")
        self.hub_health_lbl.setWordWrap(True)
        hc_lay.addWidget(self.hub_health_lbl, 1)
        ref_btn = QtWidgets.QPushButton("새로고침")
        ref_btn.setObjectName("ghostSmall")
        ref_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        ref_btn.clicked.connect(self._refresh_hub_panel)
        hc_lay.addWidget(ref_btn)
        lay.addWidget(health_card)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6)
        actions = [
            ("☀ 아침 브리핑", "/briefing"),
            ("🖍 연필 지우기", "/clearmarks"),
            ("📄 페이지 요약", "현재 크롬 페이지 핵심 요약해줘"),
            ("🗂 중복 탭 정리", "중복 탭 정리해줘"),
            ("🪟 창 좌우 분할", "/layout split"),
            ("🎯 집중 모드", "/layout focus"),
            ("⏱ 5분 타이머", "/timer 5분"),
            ("📥 최근 다운로드", "/downloads"),
        ]
        for idx, (lbl, cmd) in enumerate(actions):
            btn = QtWidgets.QPushButton(lbl)
            btn.setObjectName("subtleChip")
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c, c=cmd: (self._switch_tab(0), self._run_quick(c)))
            grid.addWidget(btn, idx // 4, idx % 4)
        lay.addLayout(grid)

        clip_hdr = QtWidgets.QHBoxLayout()
        clip_hdr.setSpacing(6)
        lbl_c = QtWidgets.QLabel("스마트 클립보드 기록 (Ctrl+Alt+Q 선택글 즉시 분석)")
        lbl_c.setObjectName("mutedLabel")
        clip_hdr.addWidget(lbl_c)
        clip_hdr.addStretch(1)
        self.hub_clip_search = QtWidgets.QLineEdit()
        self.hub_clip_search.setObjectName("subInput")
        self.hub_clip_search.setPlaceholderText("클립보드 검색...")
        self.hub_clip_search.setFixedWidth(155)
        self.hub_clip_search.textChanged.connect(lambda _t: self._refresh_clip_list())
        clip_hdr.addWidget(self.hub_clip_search)
        lay.addLayout(clip_hdr)

        self.hub_clip_list = QtWidgets.QListWidget()
        self.hub_clip_list.setObjectName("slashList")
        self.hub_clip_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hub_clip_list.itemDoubleClicked.connect(lambda _it: self._hub_clip_action("copy"))
        lay.addWidget(self.hub_clip_list, 1)

        clip_btns = QtWidgets.QHBoxLayout()
        clip_btns.setSpacing(6)
        for lbl, op in [
            ("복사", "copy"),
            ("번역하기", "translate"),
            ("요약하기", "summarize"),
            ("설명해줘", "explain"),
            ("비우기", "clear"),
        ]:
            b = QtWidgets.QPushButton(lbl)
            b.setObjectName("ghostSmall")
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, o=op: self._hub_clip_action(o))
            clip_btns.addWidget(b)
        clip_btns.addStretch(1)
        lay.addLayout(clip_btns)
        return page

    def _refresh_clip_list(self) -> None:
        if not hasattr(self, "hub_clip_list"):
            return
        try:
            import clipboard_vault
            q = self.hub_clip_search.text().strip() if hasattr(self, "hub_clip_search") else ""
            items = clipboard_vault.get_vault().list_items(query=q, limit=18)
        except Exception:
            items = []
        self.hub_clip_list.clear()
        tag_map = {"url": "🔗", "code": "💻", "error": "⚠", "text": "📝"}
        for it in items:
            pin = "📌 " if it.get("pinned") else ""
            ic = tag_map.get(str(it.get("kind") or "text"), "📝")
            txt = f"{pin}{ic} [{it.get('time', '')}] {it.get('preview', '')[:78]}"
            li = QtWidgets.QListWidgetItem(txt)
            li.setData(QtCore.Qt.ItemDataRole.UserRole, it)
            self.hub_clip_list.addItem(li)

    def _hub_clip_action(self, op: str) -> None:
        import clipboard_vault
        if op == "clear":
            clipboard_vault.get_vault().clear_unpinned()
            self._refresh_clip_list()
            return
        cur = self.hub_clip_list.currentItem()
        if not cur and self.hub_clip_list.count() > 0:
            cur = self.hub_clip_list.item(0)
        if not cur:
            return
        it = cur.data(QtCore.Qt.ItemDataRole.UserRole) or {}
        txt = str(it.get("text") or "")
        if not txt:
            return
        clipboard_vault.set_clipboard_text(txt)
        if op == "copy":
            self._show_toast("클립보드에 다시 복사했어요.", ms=2200)
            return
        self._switch_tab(0)
        if op == "translate":
            self._run_quick("/translate")
        elif op == "summarize":
            self._run_quick(f"아래 클립보드 내용을 핵심만 3줄로 요약해줘:\n{txt[:2500]}")
        elif op == "explain":
            self._run_quick(f"아래 내용을 쉽게 설명해줘:\n{txt[:2500]}")

    def _refresh_hub_panel(self) -> None:
        self._refresh_clip_list()
        if self._hub_refreshing:
            return
        self._hub_refreshing = True

        def _worker() -> None:
            summary = "PC 상태 확인 실패"
            try:
                import pc_utilities
                import system_hardware
                lv = system_hardware.inspect_live_usage()
                tms = pc_utilities.list_timers().get("timers") or []
                if lv.get("ok"):
                    ram = lv.get("ram") or {}
                    gpu_s = ""
                    if lv.get("gpu"):
                        g0 = lv["gpu"][0]
                        gpu_s = f"  ·  GPU {g0['temp_c']}°C ({g0['vram_used_gb']}/{g0['vram_total_gb']}GB)"
                    tm_s = f"  ·  ⏱ {tms[0]['remaining']}" if tms else ""
                    summary = f"CPU {lv.get('cpu_pct')}%  ·  RAM {ram.get('used_gb')}/{ram.get('total_gb')}GB ({ram.get('used_pct')}%){gpu_s}{tm_s}"
            except Exception as e:
                summary = f"상태 조회 오류: {e}"
            self.signals.hubHealthReady.emit(summary)

        threading.Thread(target=_worker, name="velodesk-hub-refresh", daemon=True).start()

    def _apply_hub_health(self, text: str) -> None:
        self._hub_refreshing = False
        if hasattr(self, "hub_health_lbl"):
            self.hub_health_lbl.setText(text)

    def _build_ai_connect_page(self) -> QtWidgets.QWidget:
        """Beginner-friendly Zero-Friction AI Connect Studio + Multi-AI Concurrent Router."""
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self._prov_cfg = multi_router.load_providers_config()

        # 1. Multi-AI Concurrent Routing Mode Selector
        route_row = QtWidgets.QHBoxLayout()
        route_row.setSpacing(6)
        lbl_r = QtWidgets.QLabel("멀티 AI 라우팅")
        lbl_r.setObjectName("mutedLabel")
        route_row.addWidget(lbl_r)

        self.route_btns: dict[str, QtWidgets.QPushButton] = {}
        cur_rm = self._prov_cfg.get("route_mode", "auto")
        for rm_id, rm_lbl, rm_tip in [
            ("auto", "⚡ 스마트 자동", "가장 빠른 AI 실행 + 장애 시 연결된 다른 AI로 자동 전환"),
            ("race", "🏁 동시 레이스", "활성화된 여러 AI를 동시 실행 → 가장 먼저 답한 1등 즉시 채택"),
            ("parallel", "🔀 동시 비교", "활성화된 여러 AI의 답변을 실시간으로 한 화면에 비교"),
        ]:
            b = QtWidgets.QPushButton(rm_lbl)
            b.setObjectName("subtleChip")
            b.setCheckable(True)
            b.setChecked(rm_id == cur_rm)
            b.setToolTip(rm_tip)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, m=rm_id: self._set_route_mode(m))
            self.route_btns[rm_id] = b
            route_row.addWidget(b)
        route_row.addStretch(1)
        lay.addLayout(route_row)

        # 2. Split view: Left provider list (status dots) | Right beginner setup card
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(10)

        self.prov_list = QtWidgets.QListWidget()
        self.prov_list.setObjectName("slashList")
        self.prov_list.setFixedWidth(182)
        self.prov_list.currentRowChanged.connect(self._on_provider_selected)
        body.addWidget(self.prov_list)

        form_card = QtWidgets.QFrame()
        form_card.setObjectName("statusCard")
        fl = QtWidgets.QVBoxLayout(form_card)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(6)

        hdr = QtWidgets.QHBoxLayout()
        self.prov_title_lbl = QtWidgets.QLabel("OpenAI")
        self.prov_title_lbl.setObjectName("provTitle")
        hdr.addWidget(self.prov_title_lbl)
        hdr.addStretch(1)
        self.prov_key_link_btn = QtWidgets.QPushButton("키 발급 열기 ↗")
        self.prov_key_link_btn.setObjectName("ghostSmall")
        self.prov_key_link_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.prov_key_link_btn.clicked.connect(self._open_provider_key_url)
        hdr.addWidget(self.prov_key_link_btn)
        fl.addLayout(hdr)

        self.prov_guide_lbl = QtWidgets.QLabel("")
        self.prov_guide_lbl.setObjectName("mutedLabel")
        self.prov_guide_lbl.setWordWrap(True)
        fl.addWidget(self.prov_guide_lbl)

        self.prov_enabled_chk = QtWidgets.QCheckBox("이 AI 활성화 (동시 라우팅·자동 폴백에 포함)")
        fl.addWidget(self.prov_enabled_chk)

        self.prov_key_input = QtWidgets.QLineEdit()
        self.prov_key_input.setObjectName("subInput")
        self.prov_key_input.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.prov_key_input.setPlaceholderText("API 키 붙여넣기 (sk-... / AIza...)")
        fl.addWidget(self.prov_key_input)

        m_row = QtWidgets.QHBoxLayout()
        m_row.setSpacing(6)
        self.prov_model_combo = QtWidgets.QComboBox()
        self.prov_model_combo.setEditable(True)
        self.prov_model_combo.setMinimumHeight(28)
        m_row.addWidget(self.prov_model_combo, 1)
        fl.addLayout(m_row)

        self.prov_url_input = QtWidgets.QLineEdit()
        self.prov_url_input.setObjectName("subInput")
        self.prov_url_input.setPlaceholderText("Base URL (예: https://api.openai.com/v1)")
        fl.addWidget(self.prov_url_input)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(6)
        self.prov_save_btn = QtWidgets.QPushButton("저장")
        self.prov_save_btn.setObjectName("solidSmall")
        self.prov_save_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.prov_save_btn.clicked.connect(self._save_current_provider)
        btn_row.addWidget(self.prov_save_btn)

        self.prov_test_btn = QtWidgets.QPushButton("연결 테스트 ⚡")
        self.prov_test_btn.setObjectName("subtleChip")
        self.prov_test_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.prov_test_btn.clicked.connect(self._test_current_provider)
        btn_row.addWidget(self.prov_test_btn)

        self.prov_status_lbl = QtWidgets.QLabel("")
        self.prov_status_lbl.setObjectName("mutedLabel")
        btn_row.addWidget(self.prov_status_lbl, 1)
        fl.addLayout(btn_row)

        fl.addStretch(1)
        body.addWidget(form_card, 1)
        lay.addLayout(body, 1)

        # 3. Bottom beginner quick tools: Auto-find Local Ollama/LM Studio + 1-click MCP copy
        foot = QtWidgets.QHBoxLayout()
        foot.setSpacing(6)
        b_loc = QtWidgets.QPushButton("로컬 AI 자동 찾기 (Ollama·LM Studio)")
        b_loc.setObjectName("subtleChip")
        b_loc.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        b_loc.clicked.connect(self._discover_local_ais)
        foot.addWidget(b_loc)

        b_mcp = QtWidgets.QPushButton("MCP 설정 복사 (Claude·Cursor·Codex)")
        b_mcp.setObjectName("subtleChip")
        b_mcp.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        b_mcp.clicked.connect(self._copy_mcp_snippet)
        foot.addWidget(b_mcp)
        foot.addStretch(1)
        lay.addLayout(foot)

        self._refresh_provider_list(select_idx=0)
        return page

    def _build_mesh_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        self.mesh_status_lbl = QtWidgets.QLabel("Browser Mesh 확인 중...")
        self.mesh_status_lbl.setObjectName("statusCard")
        top.addWidget(self.mesh_status_lbl, 1)
        ref = QtWidgets.QPushButton("새로고침")
        ref.setObjectName("ghostSmall")
        ref.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        ref.clicked.connect(self._refresh_mesh_panel)
        top.addWidget(ref)
        lay.addLayout(top)

        url_row = QtWidgets.QHBoxLayout()
        url_row.setSpacing(6)
        self.mesh_url_input = QtWidgets.QLineEdit()
        self.mesh_url_input.setObjectName("subInput")
        self.mesh_url_input.setPlaceholderText("https://example.com · 격리 세션으로 열기")
        url_row.addWidget(self.mesh_url_input, 1)

        b_open = QtWidgets.QPushButton("열기")
        b_open.setObjectName("solidSmall")
        b_open.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        b_open.clicked.connect(self._open_mesh_url)
        url_row.addWidget(b_open)

        b_close = QtWidgets.QPushButton("닫기")
        b_close.setObjectName("ghostSmall")
        b_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        b_close.clicked.connect(lambda: self._run_quick("/mesh close desk"))
        url_row.addWidget(b_close)
        lay.addLayout(url_row)

        lbl_s = QtWidgets.QLabel("활성 격리 세션")
        lbl_s.setObjectName("mutedLabel")
        lay.addWidget(lbl_s)

        self.mesh_sessions_box = QtWidgets.QTextBrowser()
        self.mesh_sessions_box.setObjectName("chatView")
        self.mesh_sessions_box.setFixedHeight(108)
        lay.addWidget(self.mesh_sessions_box)

        lbl_l = QtWidgets.QLabel("빠른 워크플로우 & 도구")
        lbl_l.setObjectName("mutedLabel")
        lay.addWidget(lbl_l)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6)
        for i, (cmd_q, title) in enumerate(QUICK_FLOWS):
            b = QtWidgets.QPushButton(title)
            b.setObjectName("subtleChip")
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, s=cmd_q: self._run_quick(s))
            grid.addWidget(b, i // 3, i % 3)
        lay.addLayout(grid)
        lay.addStretch(1)
        return page

    def _build_settings_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        hk = QtWidgets.QLabel(
            "단축키  ·  열기: Ctrl+Alt+Space  ·  음성: Ctrl+Alt+V  ·  즉시 중지: Esc 두 번"
        )
        hk.setObjectName("statusCard")
        lay.addWidget(hk)

        self.chk_exclude = QtWidgets.QCheckBox("VeloDesk 스크린샷에서 이 바·테두리 자동 제외")
        self.chk_exclude.setChecked(bool(self.cfg["exclude_from_capture"]))
        self.chk_exclude.toggled.connect(self._on_exclude_toggled)
        lay.addWidget(self.chk_exclude)

        self.chk_outside_close = QtWidgets.QCheckBox("바깥 화면을 누르면 대화창 자동 닫기 (핀 고정 시 유지)")
        self.chk_outside_close.setChecked(bool(self.cfg.get("close_on_outside_click", True)))
        self.chk_outside_close.toggled.connect(self._on_outside_close_toggled)
        lay.addWidget(self.chk_outside_close)

        self.chk_aura = QtWidgets.QCheckBox("작업 중 모니터 테두리 글로우 표시")
        self.chk_aura.setChecked(bool(self.cfg["show_aura"]))
        self.chk_aura.toggled.connect(self._on_aura_toggled)
        lay.addWidget(self.chk_aura)

        self.chk_voice_auto = QtWidgets.QCheckBox("음성 인식 끝나면 바로 실행")
        self.chk_voice_auto.setChecked(bool(self.cfg["voice_auto_run"]))
        self.chk_voice_auto.toggled.connect(self._on_voice_auto_toggled)
        lay.addWidget(self.chk_voice_auto)

        self.chk_voice_rt = QtWidgets.QCheckBox("Skydive 실시간 스트리밍 음성 (자동 끝맺음 · 초저지연)")
        self.chk_voice_rt.setChecked(bool(self.cfg.get("voice_realtime", True)))
        self.chk_voice_rt.toggled.connect(self._on_voice_rt_toggled)
        lay.addWidget(self.chk_voice_rt)

        self.chk_voice_tts = QtWidgets.QCheckBox("음성 명령 시 답변을 소리로 읽기 (TTS · 말하면 즉시 중단)")
        self.chk_voice_tts.setChecked(bool(self.cfg.get("voice_tts", True)))
        self.chk_voice_tts.toggled.connect(self._on_voice_tts_toggled)
        lay.addWidget(self.chk_voice_tts)

        self.chk_live_conv = QtWidgets.QCheckBox("연속 대화 모드 (답변 후 자동 재청취 · \"그만\"으로 종료)")
        self.chk_live_conv.setChecked(self._live_conv)
        self.chk_live_conv.toggled.connect(self._set_live_conv)
        lay.addWidget(self.chk_live_conv)

        self.chk_voice_filter = QtWidgets.QCheckBox("외부 대화 자동 차단 (TV·전화·옆 사람 대화 무시 · 무료 로컬 AI 판별)")
        self.chk_voice_filter.setChecked(bool(self.cfg.get("voice_filter_external", True)))
        self.chk_voice_filter.toggled.connect(self._on_voice_filter_toggled)
        lay.addWidget(self.chk_voice_filter)

        self.chk_wake_only = QtWidgets.QCheckBox("호출어 전용 모드 ('벨로야' / '비서야'로 부를 때만 반응)")
        self.chk_wake_only.setChecked(bool(self.cfg.get("voice_wake_word_only", False)))
        self.chk_wake_only.toggled.connect(self._on_wake_only_toggled)
        lay.addWidget(self.chk_wake_only)

        self.chk_always_wake = QtWidgets.QCheckBox("항상 대기 호출어 ('헤이 벨로' / 'Hey Vello' 부르면 자동으로 대화 시작)")
        self.chk_always_wake.setChecked(bool(self.cfg.get("voice_always_wake", True)))
        self.chk_always_wake.toggled.connect(self._on_always_wake_toggled)
        lay.addWidget(self.chk_always_wake)

        krow = QtWidgets.QHBoxLayout()
        krow.setSpacing(8)
        klbl = QtWidgets.QLabel("대화 유지 시간")
        klbl.setObjectName("mutedLabel")
        krow.addWidget(klbl)
        self.live_idle_combo = QtWidgets.QComboBox()
        keep_opts = [
            (60, "1분 무응답 후 '헤이 벨로' 대기"),
            (180, "3분 무응답 후 '헤이 벨로' 대기 (추천)"),
            (300, "5분 무응답 후 '헤이 벨로' 대기"),
            (600, "10분 무응답 후 '헤이 벨로' 대기"),
            (0, "계속 유지 ('그만'/Esc×2로 직접 종료)"),
        ]
        cur_keep = int(self.cfg.get("live_idle_timeout_s", 180))
        keep_idx = 1
        for idx, (sec_val, sec_lbl) in enumerate(keep_opts):
            self.live_idle_combo.addItem(sec_lbl, sec_val)
            if sec_val == cur_keep:
                keep_idx = idx
        self.live_idle_combo.setCurrentIndex(keep_idx)
        self.live_idle_combo.currentIndexChanged.connect(self._on_live_idle_changed)
        krow.addWidget(self.live_idle_combo, 1)
        lay.addLayout(krow)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        for label, fn in [
            ("테마 전환 (다크/라이트)", self._toggle_theme),
            ("자가 진단", lambda: self._run_quick("/doctor")),
            ("로그 폴더", lambda: os.startfile(str(win_native.data_dir()))),
        ]:
            b = QtWidgets.QPushButton(label)
            b.setObjectName("subtleChip")
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        info = QtWidgets.QLabel(
            f"엔진: velodesk.exe  ·  마이크: {'연결됨' if win_native.mic_available() else '없음'}"
        )
        info.setObjectName("mutedLabel")
        lay.addWidget(info)
        lay.addStretch(1)
        return page

    def _setup_tray(self) -> None:
        self.tray = QtWidgets.QSystemTrayIcon(make_tray_icon(False, 64), self)
        self.tray.setToolTip("VeloDesk (Ctrl+Alt+Space)")
        menu = QtWidgets.QMenu()
        menu.addAction("VeloDesk 열기 (Ctrl+Alt+Space)").triggered.connect(self.summon)
        menu.addAction("음성 명령 (Ctrl+Alt+V)").triggered.connect(lambda: (self.summon(False), self._toggle_voice()))
        menu.addAction("다크 / 라이트 테마 전환").triggered.connect(self._toggle_theme)
        menu.addSeparator()
        menu.addAction("종료").triggered.connect(QtWidgets.QApplication.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.summon() if r == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger else None
        )
        self.tray.show()

    def _connect_signals(self) -> None:
        self.wave_btn.clicked.connect(self._toggle_voice)
        self.wave_btn.doubleClicked.connect(self._snap_top_center)
        self.input_box.textChanged.connect(self._on_input_changed)
        self.input_box.returnPressed.connect(self._on_return_pressed)
        self.input_box.escapePressed.connect(self._on_escape)
        self.input_box.navUp.connect(lambda: self._move_slash_selection(-1))
        self.input_box.navDown.connect(lambda: self._move_slash_selection(1))
        self.input_box.tabPressed.connect(self._accept_slash_selection)
        self.slash_list.itemClicked.connect(self._on_slash_item_clicked)
        self.type_btn.clicked.connect(lambda: self._set_composer_open(True))
        self.mic_btn.clicked.connect(self._toggle_voice)
        self.screen_btn.clicked.connect(self._show_mode_engine_menu)
        self.primary_btn.clicked.connect(self._on_primary_click)
        self.expand_btn.clicked.connect(self._toggle_panel)
        self.close_btn.clicked.connect(self._dismiss_window)
        self.sub_stop.clicked.connect(self._stop_current)
        self.copy_btn.clicked.connect(self._copy_last_reply)
        self.pin_btn.toggled.connect(self._on_pin_toggled)
        self.theme_btn.clicked.connect(self._toggle_theme)
        self.clear_btn.clicked.connect(self._clear_chat)
        self.mesh_url_input.returnPressed.connect(self._open_mesh_url)

        self.signals.statusChanged.connect(self._set_visual_state)
        self.signals.logAdded.connect(self._append_chat)
        self.signals.streamUpdated.connect(self._on_stream_updated)
        self.signals.screenshotReady.connect(self._show_screenshot)
        self.signals.taskFinished.connect(self._on_task_finished)
        self.signals.meshRefreshed.connect(self._apply_mesh_panel)
        self.signals.aiTestDone.connect(self._on_ai_test_done)
        self.signals.localDiscoverDone.connect(self._on_local_discover_done)
        self.signals.audioLevel.connect(self._on_audio_level)
        self.signals.voicePartial.connect(self._on_voice_partial)
        self.signals.voiceStatus.connect(self._on_voice_status)
        self.signals.voiceTranscribed.connect(self._on_voice_transcribed)
        self.signals.speechFilterDone.connect(self._on_speech_filter_done)
        self.signals.wakeWordDetected.connect(self._on_wake_word_detected)
        self.signals.doubleEscPressed.connect(self._on_double_esc)
        self.signals.relistenRequested.connect(self._on_relisten_requested)
        self.signals.hubHealthReady.connect(self._apply_hub_health)
        self.signals.selectionGrabbed.connect(self._open_selection_prompt)

    # ---------------- Dragging the Floating Pill ----------------

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if self.pill.geometry().contains(event.position().toPoint()):
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & QtCore.Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    # ---------------- Theme & Styling (Exact ChatGPT / Skydive Look) ----------------

    def _toggle_theme(self) -> None:
        self.theme = "light" if self.theme == "dark" else "dark"
        self.cfg["theme"] = self.theme
        save_settings(self.cfg)
        self._apply_theme()

    def _apply_theme(self) -> None:
        t = THEMES[self.theme]
        self.wave_btn.set_theme(self.theme)
        self.theme_btn.setText("☀" if self.theme == "dark" else "☾")
        self.mic_btn.setIcon(make_mic_icon("#FFFFFF" if self._recording else t["ink"], False, 17))
        self.mic_btn.setIconSize(QtCore.QSize(17, 17))

        mode_dot = {"act": "#38BDF8", "guide": "#A78BFA", "mesh": "#10B981", "direct": "#F59E0B"}.get(self.mode, "#38BDF8")
        self.screen_btn.setIcon(make_screen_icon(t["ink"], mode_dot, 17))
        self.screen_btn.setIconSize(QtCore.QSize(17, 17))

        self.type_btn.setIcon(make_keyboard_icon(t["ink_muted"], 15))
        self.type_btn.setIconSize(QtCore.QSize(15, 15))
        self.expand_btn.setIcon(make_chevron_icon(t["ink_muted"], self._panel_open, 15))
        self.expand_btn.setIconSize(QtCore.QSize(15, 15))
        self.close_btn.setIcon(make_close_icon(t["ink_muted"], 14))
        self.close_btn.setIconSize(QtCore.QSize(14, 14))

        self.setStyleSheet(f"""
            * {{
                font-family: "Pretendard", "Malgun Gothic", "Segoe UI Variable Display", "Segoe UI", sans-serif;
            }}
            QFrame#skydivePill {{
                background-color: {t["pill_bg"]};
                border: 1px solid {t["pill_border"]};
                border-radius: 22px;
            }}
            QFrame#skydivePill[expanded="true"] {{
                border-radius: 26px;
            }}
            QLabel#islandCaption {{
                color: {t["ink_strong"]};
                font-size: 12.5px;
                font-weight: 500;
                padding: 0 4px;
            }}
            QFrame#toastCard {{
                background-color: {t["panel_bg"]};
                border: 1px solid {t["pill_border"]};
                border-radius: 16px;
            }}
            QLabel#toastLabel {{
                color: {t["ink"]};
                font-size: 12.5px;
                line-height: 1.45;
            }}
            QFrame#subPill {{
                background-color: {t["sub_bg"]};
                border: 1px solid {t["pill_border"]};
                border-radius: 15px;
            }}
            QFrame#popoverPanel {{
                background-color: {t["panel_bg"]};
                border: 1px solid {t["pill_border"]};
                border-radius: 20px;
            }}
            QListWidget#slashList {{
                background-color: {t["panel_bg"]};
                border: 1px solid {t["pill_border"]};
                border-radius: 14px;
                padding: 5px;
                color: {t["ink"]};
                font-size: 12.5px;
                outline: 0;
            }}
            QListWidget#slashList::item {{
                padding: 6px 10px;
                border-radius: 8px;
            }}
            QListWidget#slashList::item:selected, QListWidget#slashList::item:hover {{
                background-color: {t["hover_bg"]};
                color: {t["ink_strong"]};
            }}
            QLineEdit#promptInput {{
                background: transparent;
                border: none;
                color: {t["ink_strong"]};
                font-size: 13.5px;
                font-weight: 400;
                padding: 0 4px;
            }}
            QLineEdit#subInput {{
                background-color: {t["input_bg"]};
                border: 1px solid {t["border"]};
                border-radius: 10px;
                padding: 6px 11px;
                color: {t["ink_strong"]};
                font-size: 12.5px;
            }}
            QComboBox {{
                background-color: {t["input_bg"]};
                border: 1px solid {t["border"]};
                border-radius: 9px;
                padding: 4px 10px;
                color: {t["ink_strong"]};
                font-size: 12px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {t["panel_bg"]};
                color: {t["ink_strong"]};
                selection-background-color: {t["hover_bg"]};
            }}
            QPushButton#toolCircle {{
                background: transparent;
                border: none;
                border-radius: 13px;
            }}
            QPushButton#toolCircle:hover {{
                background-color: {t["hover_bg"]};
            }}
            QPushButton#toolCircle[recording="true"] {{
                background-color: #0EA5E9;
                border-radius: 15px;
            }}
            QPushButton#primaryCircle {{
                background-color: {t["primary_bg"]};
                border: none;
                border-radius: 16px;
            }}
            QPushButton#primaryCircle:hover {{
                background-color: {t["primary_hover"]};
            }}
            QPushButton#primaryCircle[running="true"] {{
                background-color: {t["stop_bg"]};
            }}
            QLabel#subDot {{
                color: #38BDF8;
                font-size: 10px;
            }}
            QLabel#subLabel {{
                color: {t["ink"]};
                font-size: 12px;
                font-weight: 500;
            }}
            QLabel#subHint {{
                color: {t["ink_muted"]};
                font-size: 11px;
            }}
            QPushButton#subStop {{
                background-color: rgba(239, 68, 68, 32);
                border: 1px solid rgba(239, 68, 68, 120);
                border-radius: 10px;
                padding: 0 9px;
                color: #EF4444;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton#subStop:hover {{
                background-color: #EF4444;
                color: #FFFFFF;
            }}
            QPushButton#tabBtn {{
                background: transparent;
                border: none;
                border-radius: 10px;
                padding: 4px 10px;
                color: {t["ink_muted"]};
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#tabBtn:checked {{
                background-color: {t["hover_bg"]};
                color: {t["ink_strong"]};
            }}
            QLabel#contextBadge {{
                color: {t["ink_muted"]};
                font-size: 11.5px;
                padding: 0 6px;
            }}
            QPushButton#ghostSmall {{
                background: transparent;
                border: 1px solid {t["border"]};
                border-radius: 8px;
                padding: 3px 9px;
                color: {t["ink_muted"]};
                font-size: 11.5px;
            }}
            QPushButton#ghostSmall:hover {{
                background-color: {t["hover_bg"]};
                color: {t["ink_strong"]};
            }}
            QPushButton#ghostSmall:checked {{
                background-color: rgba(14, 165, 233, 40);
                border: 1px solid #0EA5E9;
                color: #38BDF8;
                font-weight: 600;
            }}
            QPushButton#solidSmall {{
                background-color: {t["primary_bg"]};
                border: none;
                border-radius: 9px;
                padding: 5px 13px;
                color: {t["primary_fg"]};
                font-size: 12px;
                font-weight: 600;
            }}
            QFrame#hubCard {{
                background-color: {t["card_bg"]};
                border: 1px solid {t["border"]};
                border-radius: 13px;
            }}
            QLabel#hubHealthLbl {{
                color: {t["ink_strong"]};
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel#stepTimeline {{
                background-color: rgba(56, 189, 248, 20);
                border: 1px solid rgba(56, 189, 248, 70);
                border-radius: 10px;
                padding: 4px 10px;
                color: #38BDF8;
                font-size: 11.5px;
                font-weight: 600;
            }}
            QPushButton#subtleChip {{
                background-color: {t["card_bg"]};
                border: 1px solid {t["border"]};
                border-radius: 12px;
                padding: 5px 11px;
                color: {t["ink"]};
                font-size: 11.5px;
            }}
            QPushButton#subtleChip:hover {{
                background-color: {t["hover_bg"]};
                color: {t["ink_strong"]};
            }}
            QPushButton#subtleChip:checked {{
                background-color: rgba(14, 165, 233, 44);
                border: 1px solid #0EA5E9;
                color: #38BDF8;
                font-weight: 600;
            }}
            QTextBrowser#chatView {{
                background: transparent;
                border: none;
                color: {t["ink"]};
                font-size: 13px;
            }}
            QLabel#statusCard {{
                background-color: {t["card_bg"]};
                border: 1px solid {t["border"]};
                border-radius: 10px;
                padding: 7px 11px;
                color: {t["ink"]};
                font-size: 12px;
            }}
            QLabel#mutedLabel {{
                color: {t["ink_muted"]};
                font-size: 11.5px;
                font-weight: 600;
            }}
            QLabel#provTitle {{
                color: {t["ink_strong"]};
                font-size: 13.5px;
                font-weight: 700;
            }}
            QCheckBox {{
                color: {t["ink"]};
                font-size: 12.5px;
                spacing: 8px;
            }}
            QMenu {{
                background-color: {t["panel_bg"]};
                border: 1px solid {t["pill_border"]};
                border-radius: 12px;
                padding: 6px;
                color: {t["ink_strong"]};
            }}
            QMenu::item {{
                padding: 7px 14px;
                border-radius: 8px;
                font-size: 12.5px;
            }}
            QMenu::item:selected {{
                background-color: {t["hover_bg"]};
            }}
            QMenu::separator {{
                height: 1px;
                background: {t["border"]};
                margin: 5px 8px;
            }}
        """)
        self._sync_primary_btn()
        self._render_chat_entries()

    def _resize_window(self) -> None:
        expanded = self._composer_open or self._panel_open or self._slash_open
        live_wide = bool(self._live_caption_text or self.runner.is_running or self._state in ("running", "guiding", "done", "error"))
        pill_w = self.PILL_W if expanded else (self.ISLAND_LIVE_W if live_wide else self.ISLAND_IDLE_W)
        pill_h = self.PILL_H if expanded else self.ISLAND_H
        self.pill.setProperty("expanded", expanded)
        self.pill.style().unpolish(self.pill)
        self.pill.style().polish(self.pill)
        self.pill.setFixedSize(pill_w, pill_h)

        content_w = pill_w
        if self._panel_open:
            content_w = max(content_w, self.PANEL_W)
        if self._toast_visible:
            content_w = max(content_w, self.TOAST_W)
        w = content_w + self.PAD * 2
        h = pill_h + self.PAD * 2
        if self._toast_visible:
            self.toast_card.adjustSize()
            h += max(40, self.toast_card.sizeHint().height()) + 6
        if self._sub_visible and expanded:
            h += self.SUB_H + 6
        if self._slash_open:
            h += self.slash_list.height() + 6
        if self._panel_open:
            h += self.PANEL_H + 6

        old_w = self.width()
        cx = self.x() + old_w // 2
        self.setFixedSize(w, h)
        if old_w > 0 and self.isVisible():
            self.move(cx - w // 2, self.y())

    def _sync_mode_ui(self) -> None:
        m_title = next((m[1] for m in MODES if m[0] == self.mode), "화면 제어")
        backends = engine_bridge.detect_backends()
        b_label = next((b["label"] for b in backends if b["id"] == self.backend), "Auto")
        prov_cfg = multi_router.load_providers_config()
        rm = prov_cfg.get("route_mode", "auto")
        n_act = len(multi_router.get_active_providers(prov_cfg))
        if rm == "race" and n_act >= 2 and self.backend in ("auto", "skydive"):
            b_label = f"🏁 레이스({n_act})"
        elif rm == "parallel" and n_act >= 2 and self.backend in ("auto", "skydive"):
            b_label = f"🔀 비교({n_act})"
        elif b_label in ("Auto (Skydive Fast)", "Skydive Fast"):
            b_label = "⚡ Fast"
        elif self.backend not in ("auto", "direct", "skydive"):
            chain = engine_bridge.build_candidate_chain(self.backend)
            if chain and chain[0]["provider"] != self.backend and not chain[0]["blocked"]:
                b_label = f"{b_label}→{chain[0]['label'].split(' ')[0]}"
        live_tag = " · 대화" if self._live_conv else ""
        self.context_badge.setText(f"{m_title} · {b_label}{live_tag}")
        t = THEMES[self.theme]
        mode_dot = {"act": "#38BDF8", "guide": "#A78BFA", "mesh": "#10B981", "direct": "#F59E0B"}.get(self.mode, "#38BDF8")
        self.screen_btn.setIcon(make_screen_icon(t["ink"], mode_dot, 17))
        placeholders = {
            "act": "무엇이든 말하거나 입력하세요...",
            "guide": "화면에 표시할 위치를 물어보세요 (클릭 안 함)...",
            "mesh": "URL 또는 웹 작업을 입력하세요 (Browser Mesh)...",
            "direct": "VeloDesk 스크립트 직접 실행 (예: open 메모장)...",
        }
        self.input_box.setPlaceholderText(placeholders.get(self.mode, placeholders["act"]))

    def _sync_primary_btn(self) -> None:
        t = THEMES[self.theme]
        running = self.runner.is_running or self._recording
        self.primary_btn.setProperty("running", running)
        self.primary_btn.style().unpolish(self.primary_btn)
        self.primary_btn.style().polish(self.primary_btn)
        if running:
            self.primary_btn.setIcon(make_stop_icon(t["stop_fg"], 18))
            self.primary_btn.setToolTip("중지 (Esc ×2)")
        elif self.input_box.text().strip():
            self.primary_btn.setIcon(make_arrow_up_icon(t["primary_fg"], 18))
            self.primary_btn.setToolTip("보내기 (Enter)")
        else:
            self.primary_btn.setIcon(make_wave_icon(t["primary_fg"], 18))
            self.primary_btn.setToolTip("음성으로 시작 (Ctrl+Alt+V)")
        self.primary_btn.setIconSize(QtCore.QSize(18, 18))

    def _show_mode_engine_menu(self) -> None:
        menu = QtWidgets.QMenu(self)
        hdr1 = menu.addAction("작업 모드")
        hdr1.setEnabled(False)
        for mid, title, tip in MODES:
            act = menu.addAction(f"{'✓ ' if mid == self.mode else '   '}{title} — {tip}")
            act.triggered.connect(lambda _c, m=mid: self._set_mode(m))
        menu.addSeparator()
        hdr2 = menu.addAction("AI 엔진")
        hdr2.setEnabled(False)
        for b in engine_bridge.detect_backends():
            act = menu.addAction(f"{'✓ ' if b['id'] == self.backend else '   '}{b['label']} ({b['detail']})")
            act.setEnabled(bool(b["available"]))
            act.triggered.connect(lambda _c, bid=b["id"]: self._set_backend(bid))
        menu.exec(self.screen_btn.mapToGlobal(QtCore.QPoint(-140, self.screen_btn.height() + 8)))

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        self.cfg["mode"] = mode
        save_settings(self.cfg)
        self._sync_mode_ui()

    def _set_backend(self, bid: str) -> None:
        self.backend = bid
        self.cfg["backend"] = bid
        save_settings(self.cfg)
        self._sync_mode_ui()

    # ---------------- Slash Command Autocomplete ----------------

    def _on_input_changed(self, text: str) -> None:
        self._sync_primary_btn()
        stripped = text.lstrip()
        if stripped.startswith("/") and " " not in stripped and not self._recording:
            q = stripped.lower()
            matches = [(c, d) for c, d in SLASH_COMMANDS if c.strip().lower().startswith(q)]
            if matches:
                self.slash_list.clear()
                for cmd_s, desc in matches:
                    item = QtWidgets.QListWidgetItem(f"{cmd_s.strip():<12}  {desc}")
                    item.setData(QtCore.Qt.ItemDataRole.UserRole, cmd_s)
                    self.slash_list.addItem(item)
                self.slash_list.setCurrentRow(0)
                h = min(self.SLASH_H, max(44, len(matches) * 30 + 12))
                self.slash_list.setFixedHeight(h)
                self._slash_open = True
                self.input_box.slash_menu_active = True
                self.slash_list.show()
                self._resize_window()
                return
        self._hide_slash_menu()

    def _hide_slash_menu(self) -> None:
        if self._slash_open:
            self._slash_open = False
            self.input_box.slash_menu_active = False
            self.slash_list.hide()
            self._resize_window()

    def _move_slash_selection(self, delta: int) -> None:
        n = self.slash_list.count()
        if n <= 0:
            return
        cur = self.slash_list.currentRow()
        self.slash_list.setCurrentRow((cur + delta) % n)

    def _accept_slash_selection(self) -> None:
        item = self.slash_list.currentItem()
        if not item:
            return
        cmd_s = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
        self._hide_slash_menu()
        self.input_box.setText(cmd_s)
        self.input_box.setFocus()
        self.input_box.setCursorPosition(len(cmd_s))

    def _on_slash_item_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        cmd_s = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
        self._hide_slash_menu()
        if cmd_s.endswith(" "):
            self.input_box.setText(cmd_s)
            self.input_box.setFocus()
            self.input_box.setCursorPosition(len(cmd_s))
        else:
            self.input_box.clear()
            self._execute_text(cmd_s, from_voice=False)

    def _on_return_pressed(self) -> None:
        if self._slash_open:
            item = self.slash_list.currentItem()
            if item:
                cmd_s = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "")
                cur = self.input_box.text().strip()
                if cmd_s.strip() != cur:
                    self._on_slash_item_clicked(item)
                    return
            self._hide_slash_menu()
        self._on_submit()

    # ---------------- Actions & Voice ----------------

    def _on_primary_click(self) -> None:
        if self.runner.is_running or self._recording:
            self._stop_current()
        elif self.input_box.text().strip():
            self._on_submit()
        else:
            self._toggle_voice()

    def _on_submit(self) -> None:
        self._hide_slash_menu()
        text = self.input_box.text().strip()
        if not text:
            return
        self.speaker.stop()
        self.input_box.push_history(text)
        save_history(self.input_box._history)
        self.input_box.clear()
        self._execute_text(text, from_voice=False)
        self.input_box.setFocus()

    def _run_quick(self, cmd: str) -> None:
        self.speaker.stop()
        self._hide_slash_menu()
        self._execute_text(cmd, from_voice=False)

    def _open_mesh_url(self) -> None:
        url = self.mesh_url_input.text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        self.mesh_url_input.clear()
        self._execute_text(f"/mesh open {url}", from_voice=False)

    def _execute_text(self, text: str, from_voice: bool = False) -> None:
        self._done_reset_timer.stop()
        self.speaker.stop()
        self._last_input_was_voice = from_voice
        self._last_input_was_typed = not from_voice
        self._silent_this_turn = False
        self._task_started_at = time.time()
        self._streaming_text = ""
        self._stream_dirty = False
        self._hide_toast()
        if from_voice:
            self._live_caption_text = text[:38]
            self._update_island_caption()
            self._resize_window()
        if self.runner.is_running:
            self._append_chat("info", "진행 중 작업을 새 지시로 전환합니다...")
        self._append_chat("user", text)

        cb = engine_bridge.TaskCallbacks(
            on_status=lambda st, lbl: self.signals.statusChanged.emit(st, lbl),
            on_log=lambda k, m: self.signals.logAdded.emit(k, m),
            on_screenshot=lambda p: self.signals.screenshotReady.emit(p),
            on_done=lambda ok, s: self.signals.taskFinished.emit(ok, s),
            on_stream=lambda txt: self.signals.streamUpdated.emit(txt),
        )
        self.runner.run(text, self.mode, self.backend, cb)
        self._sync_primary_btn()

    def _stop_current(self) -> None:
        self._set_live_conv(False)
        self.speaker.stop()
        self._last_input_was_voice = False
        if self._recording:
            self._stop_voice(run_transcribe=False)
        if self.runner.is_running:
            self.runner.stop()
            self._set_visual_state("paused", "중지됨")
        self._sync_primary_btn()

    def _on_double_esc(self) -> None:
        self.speaker.stop()
        if self._live_conv:
            self._set_live_conv(False)
        if self._recording or self.runner.is_running:
            self._stop_current()

    def _on_escape(self) -> None:
        self.speaker.stop()
        if self._slash_open:
            self._hide_slash_menu()
            return
        if self._recording or self.runner.is_running:
            self._stop_current()
        elif self._panel_open:
            self._set_panel_open(False)
        else:
            self.input_box.clear()

    def _on_stream_updated(self, text: str) -> None:
        self._streaming_text = text
        self._stream_dirty = True
        if self._last_input_was_voice and not self._silent_this_turn and self.cfg.get("voice_tts", True):
            self.speaker.feed_stream(text)

    def _on_ui_tick(self) -> None:
        # Flush live streamed tokens cleanly (~16-30fps, zero flicker)
        if self._stream_dirty:
            self._stream_dirty = False
            self._render_chat_entries()

        # Live elapsed stopwatch on status subtitle pill while task runs
        if self._task_started_at > 0.0 and self._sub_visible and self._state in ("running", "guiding"):
            el = time.time() - self._task_started_at
            if self._base_sub_label:
                self.sub_label.setText(f"{self._base_sub_label} · {el:.1f}s")

    def _on_task_finished(self, ok: bool, summary: str) -> None:
        elapsed = (time.time() - self._task_started_at) if self._task_started_at > 0.0 else 0.0
        self._task_started_at = 0.0
        self._sync_primary_btn()

        if summary.startswith("__SILENT_PLAY__:"):
            self._silent_this_turn = True
            summary = summary[len("__SILENT_PLAY__:"):].strip()
            self.speaker.stop()

        # Finalize any streamed assistant text into a committed chat entry with speed badge
        if self._streaming_text.strip():
            final_txt = self._streaming_text.strip()
            self._streaming_text = ""
            self._stream_dirty = False
            self._last_ai_text = final_txt
            self._chat_entries.append({"kind": "ai", "text": final_txt, "elapsed": elapsed})
            self._render_chat_entries()
        elif ok and summary and summary not in ("__STOP_CONVERSATION__", "중지됨"):
            self._last_ai_text = summary

        # Show sleek auto-fading Floating Toast instead of dropping down the 420px chat drawer
        self._live_caption_text = ""
        toast_txt = self._last_ai_text if (ok and self._last_ai_text) else summary
        if (
            not self._panel_open
            and toast_txt
            and toast_txt not in ("__STOP_CONVERSATION__", "중지됨")
        ):
            self._show_toast(toast_txt, elapsed=elapsed, ms=(2400 if self._silent_this_turn else 4200))

        if self._panel_open and self.pages.currentIndex() == 3:
            self._refresh_mesh_panel()
        elif self._panel_open and self.pages.currentIndex() == 1:
            self._refresh_hub_panel()
        self._done_reset_timer.start(2400)

        # Return keyboard focus to VeloDesk's prompt input after a typed request completes
        # (prevents Chrome/desktop tool calls from stranding focus in the background app).
        if (
            self._last_input_was_typed
            and self.isVisible()
            and (self._panel_open or self._composer_open)
            and summary not in ("__STOP_CONVERSATION__", "중지됨")
        ):
            self._restore_input_focus()

        if summary == "__STOP_CONVERSATION__":
            self._set_live_conv(False)
            if self._last_input_was_voice and self.cfg.get("voice_tts", True):
                self.speaker.speak("대화를 종료했습니다.")
            self._last_input_was_voice = False
            return

        if not self.isVisible():
            self.speaker.stop()
            self._last_input_was_voice = False
            return

        if self._silent_this_turn:
            self.speaker.stop()
            self._last_input_was_voice = False
            self._last_voice_activity_at = time.monotonic()
            self._consecutive_ignored_speech = 0
            if self._live_conv and self.isVisible() and self._panel_open:
                QtCore.QTimer.singleShot(650, lambda: self._on_relisten_requested(reset_idle=True))
            else:
                self._sync_wake_listener()
            return

        if self._last_input_was_voice and summary and summary != "중지됨":
            self._last_voice_activity_at = time.monotonic()
            self._consecutive_ignored_speech = 0
            if self.cfg.get("voice_tts", True):
                on_done = (lambda: self.signals.relistenRequested.emit()) if self._live_conv else None
                self.speaker.finish_stream(summary, on_done=on_done)
            elif self._live_conv and ok:
                QtCore.QTimer.singleShot(450, lambda: self._on_relisten_requested(reset_idle=True))

    def _live_idle_timeout_sec(self) -> float:
        raw = float(self.cfg.get("live_idle_timeout_s", 180.0))
        if raw <= 0.0:
            return 0.0
        return max(30.0, raw)

    def _is_live_idle_expired(self, now_mono: Optional[float] = None) -> bool:
        budget = self._live_idle_timeout_sec()
        if budget <= 0.0:
            return False
        now = time.monotonic() if now_mono is None else now_mono
        return (now - self._last_voice_activity_at) >= budget

    def _on_relisten_requested(self, reset_idle: bool = True) -> None:
        if time.monotonic() < getattr(self, "_wake_pending_until", 0.0):
            return
        if self.speaker.is_speaking:
            QtCore.QTimer.singleShot(250, lambda: self._on_relisten_requested(reset_idle=reset_idle))
            return
        if self._live_conv and self.isVisible() and not self._recording and not self.runner.is_running:
            if reset_idle:
                self._last_voice_activity_at = time.monotonic()
            QtCore.QTimer.singleShot(600 if reset_idle else 250, self._start_voice)
        else:
            self._sync_wake_listener()

    def _dismiss_window(self) -> None:
        """Clicking X or hiding the floating widget immediately ends live conversation, mic, and TTS."""
        if self._live_conv:
            self._set_live_conv(False)
        self._last_input_was_voice = False
        self.speaker.stop()
        if self._recording:
            self._stop_voice(run_transcribe=False)
        if self._panel_open:
            self._set_panel_open(False)
        self.hide()
        self._sync_wake_listener()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        if self._live_conv:
            self._set_live_conv(False)
        self._last_input_was_voice = False
        self.speaker.stop()
        if self._recording:
            self._stop_voice(run_transcribe=False)
        super().hideEvent(event)
        self._sync_wake_listener()

    def _sync_wake_listener(self) -> None:
        if not hasattr(self, "wake_listener"):
            return
        if not self.cfg.get("voice_always_wake", True):
            self.wake_listener.stop()
            return
        if self._recording or self._live_conv or self.speaker.is_speaking:
            self.wake_listener.pause()
        else:
            if not self.wake_listener.is_running:
                self.wake_listener.start()
            else:
                self.wake_listener.resume()

    def _sleep_live_conv_to_wake(self, reason: str = "idle_timeout") -> None:
        """Auto-sleep an idle continuous conversation back to 0-RAM-leak wake-word standby."""
        if not self._live_conv and not self._recording:
            self._sync_wake_listener()
            return
        if hasattr(self, "wake_listener"):
            self.wake_listener._log(f"LIVE_CONV_AUTO_SLEEP ({reason}) -> returning to wake standby")
        self._live_conv = False
        if self._recording:
            self._stop_voice(run_transcribe=False)
        if hasattr(self, "live_conv_chip") and self.live_conv_chip.isChecked():
            self.live_conv_chip.blockSignals(True)
            self.live_conv_chip.setChecked(False)
            self.live_conv_chip.blockSignals(False)
        if not self.runner.is_running:
            self._set_visual_state("idle", "")
        self._sync_wake_listener()
        self._sync_mode_ui()

    def _on_wake_word_detected(self, trailing_cmd: str) -> None:
        now_m = time.monotonic()
        self._last_voice_activity_at = now_m
        self._consecutive_ignored_speech = 0
        self._wake_pending_until = now_m + 1.2
        if hasattr(self, "wake_listener"):
            self.wake_listener.pause()
        self.summon(focus_input=False)
        if not self._live_conv:
            self._set_live_conv(True)
        self.speaker.stop()
        wake_listener.play_wake_chime()
        cmd = (trailing_cmd or "").strip()
        if cmd:
            self._execute_text(cmd, from_voice=True)
        else:
            QtCore.QTimer.singleShot(210, self._start_voice)

    def _reset_after_done(self) -> None:
        if not self.runner.is_running and not self._recording and not self._external_active:
            self._set_visual_state("idle", "")
        self._sync_wake_listener()

    def _toggle_voice(self) -> None:
        if self._recording:
            self._stop_voice(run_transcribe=True)
        else:
            if not self._live_conv:
                self._set_live_conv(True)
            self._start_voice()

    def _start_voice(self) -> None:
        if self._recording:
            return
        # Instant barge-in: stop any ongoing spoken TTS reply immediately when user starts speaking
        self.speaker.stop()
        if hasattr(self, "wake_listener"):
            self.wake_listener.pause()
        if self.cfg.get("voice_filter_external", True):
            speech_filter.warmup_async()
        use_rt = bool(self.cfg.get("voice_realtime", True)) and bool(realtime_voice.load_openai_api_key())
        model_sz = str(self.cfg.get("whisper_model", "base") or "base")
        self._voice_heard_speech = False
        self._voice_silence_since = 0.0
        self._voice_peak_level = 0.0
        self._rt_voice = None

        if use_rt:
            idle_budget = self._live_idle_timeout_sec()
            if idle_budget <= 0.0:
                rt_idle = 300.0
            else:
                rem = idle_budget - (time.monotonic() - self._last_voice_activity_at)
                rt_idle = max(20.0, min(300.0, rem if rem > 0 else idle_budget))
            rt = realtime_voice.RealtimeVoiceSession(
                on_partial=lambda txt: self.signals.voicePartial.emit(txt),
                on_final=lambda txt, err: self.signals.voiceTranscribed.emit(txt, err),
                on_status=lambda msg: self.signals.voiceStatus.emit(msg),
                language="auto",
                fallback_model=model_sz,
                idle_timeout_s=rt_idle,
            )
            if rt.start():
                self._rt_voice = rt
            else:
                use_rt = False

        sr = realtime_voice.REALTIME_SAMPLE_RATE if use_rt else realtime_voice.LOCAL_SAMPLE_RATE
        chunk_cb = self._rt_voice.feed_pcm if self._rt_voice else None
        self._mic = win_native.MicRecorder(
            sample_rate=sr,
            on_level=lambda lv: self.signals.audioLevel.emit(lv),
            on_chunk=chunk_cb,
            keep_chunks=(not use_rt),
            max_keep_seconds=45.0,
            stall_timeout_s=6.0,
        )
        if not self._mic.start():
            if self._rt_voice:
                self._rt_voice.cancel()
                self._rt_voice = None
            err_m = self._mic.error or "마이크를 시작할 수 없습니다."
            self._append_chat("error", err_m)
            self._show_toast(err_m, ms=3000)
            self._sync_wake_listener()
            return
        self._recording = True
        self.input_box.clear()
        self.mic_btn.setProperty("recording", True)
        self.mic_btn.setIcon(make_mic_icon("#FFFFFF", False, 17))
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        hint = (
            "Skydive 실시간 음성 · 말씀하시면 끝나자마자 자동 전송됩니다"
            if self._rt_voice
            else "로컬 초고속 음성 · 말씀하시면 자동 인식됩니다"
        )
        self._set_visual_state("listening", hint)
        self._sync_primary_btn()

    def _stop_mic_ui(self) -> bytes:
        self._recording = False
        t = THEMES[self.theme]
        self.mic_btn.setProperty("recording", False)
        self.mic_btn.setIcon(make_mic_icon(t["ink"], False, 17))
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        wav = self._mic.stop() if self._mic else b""
        self._mic = None
        self._sync_primary_btn()
        return wav

    def _stop_voice(self, run_transcribe: bool) -> None:
        if not self._recording:
            return
        wav = self._stop_mic_ui()
        rt = self._rt_voice
        self._rt_voice = None
        if rt is not None:
            if run_transcribe:
                self._set_visual_state("running", "실시간 인식 마무리 중...")
                rt.finish()
            else:
                rt.cancel()
                self._set_visual_state("idle", "")
            return
        if not run_transcribe or not wav:
            self._set_visual_state("idle", "")
            return
        self._set_visual_state("running", "로컬 초고속 음성 인식 중...")
        model_sz = str(self.cfg.get("whisper_model", "base") or "base")

        def worker() -> None:
            try:
                text = engine_bridge.transcribe_wav(wav, model_size=model_sz)
                self.signals.voiceTranscribed.emit(text, "")
            except Exception as e:
                self.signals.voiceTranscribed.emit("", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_audio_level(self, level: float) -> None:
        self.wave_btn.set_audio_level(level)
        self.aura.set_audio_level(level)
        if self._recording and level > self._voice_peak_level:
            self._voice_peak_level = float(level)
        # Local offline mode auto end-of-speech VAD (hands-free like Skydive!)
        if self._recording and self._rt_voice is None:
            now = time.monotonic()
            if level >= 0.14:
                self._voice_heard_speech = True
                self._voice_silence_since = 0.0
            elif self._voice_heard_speech:
                if self._voice_silence_since <= 0.0:
                    self._voice_silence_since = now
                elif now - self._voice_silence_since >= 0.90:
                    self._voice_heard_speech = False
                    self._voice_silence_since = 0.0
                    self._stop_voice(run_transcribe=True)

    def _on_voice_partial(self, text: str) -> None:
        if text and self._recording:
            self._last_voice_activity_at = time.monotonic()
            self.input_box.setText(text)
            self._sync_primary_btn()

    def _on_voice_status(self, msg: str) -> None:
        if msg and self._recording:
            if "실시간 인식 중" in msg or "문장 끝" in msg:
                self._last_voice_activity_at = time.monotonic()
            self._set_visual_state("listening", msg)

    def _on_voice_transcribed(self, text: str, err: str) -> None:
        # If semantic_vad auto-completed while mic was still open, stop mic cleanly now!
        if self._recording:
            self._stop_mic_ui()
        self._rt_voice = None
        if err:
            self.input_box.clear()
            if err in ("idle_timeout", "idle_disconnect"):
                if self.cfg.get("voice_always_wake", True) and self._is_live_idle_expired():
                    self._sleep_live_conv_to_wake(err)
                    return
                if self._live_conv and self.isVisible():
                    QtCore.QTimer.singleShot(350, lambda: self._on_relisten_requested(reset_idle=False))
                    return
                self._sync_wake_listener()
                return
            if self._live_conv and self.isVisible():
                self._set_visual_state("listening", "연속 대화 대기 재연결 중...")
                QtCore.QTimer.singleShot(900, lambda: self._on_relisten_requested(reset_idle=False))
                return
            self._append_chat("error", f"음성 변환 실패: {err}")
            self._show_toast(f"음성 변환 실패: {err}", ms=3000)
            self._set_visual_state("error", "음성 변환 실패")
            self._done_reset_timer.start(2000)
            self._sync_wake_listener()
            return
        if not self.isVisible():
            self._set_visual_state("idle", "")
            self._sync_wake_listener()
            return
        if not text:
            self._set_visual_state("idle", "")
            if self._live_conv and self.isVisible():
                if self.cfg.get("voice_always_wake", True) and self._is_live_idle_expired():
                    self._sleep_live_conv_to_wake("empty_idle")
                else:
                    QtCore.QTimer.singleShot(250, lambda: self._on_relisten_requested(reset_idle=False))
            else:
                self._sync_wake_listener()
            return

        smart_flt = bool(self.cfg.get("voice_filter_external", True))
        wake_only = bool(self.cfg.get("voice_wake_word_only", False))
        peak_lv = float(self._voice_peak_level)
        last_ai = str(self._last_ai_text or "")
        is_cont = bool(self._live_conv)

        def _run_filter() -> None:
            dec = speech_filter.evaluate_addressed_speech(
                text,
                last_ai_text=last_ai,
                peak_level=peak_lv,
                is_continuous=is_cont,
                smart_filter=smart_flt,
                wake_word_only=wake_only,
            )
            self.signals.speechFilterDone.emit(dec.allow, dec.cleaned_text, f"{dec.layer}|{dec.reason}")

        threading.Thread(target=_run_filter, name="velodesk-speech-filter", daemon=True).start()

    def _on_speech_filter_done(self, allow: bool, cleaned_text: str, reason: str) -> None:
        if not self.isVisible():
            self._set_visual_state("idle", "")
            return
        layer, _, detail = reason.partition("|")
        if not detail:
            layer, detail = "", reason
        if not allow:
            self.input_box.clear()
            self._set_visual_state("idle", "")
            if layer == "layer1_sleep" and self.cfg.get("voice_always_wake", True):
                self._sleep_live_conv_to_wake("dismissed_by_user")
                return
            if layer in ("layer1_human", "layer3_local_ai"):
                self._consecutive_ignored_speech += 1
            idle_expired = self._is_live_idle_expired()
            if self._live_conv and self.cfg.get("voice_always_wake", True) and (
                self._consecutive_ignored_speech >= 4 or idle_expired
            ):
                why = "external_chatter_4x" if self._consecutive_ignored_speech >= 4 else "idle_after_ignore"
                self._sleep_live_conv_to_wake(why)
                return
            self.sub_label.setText(f"외부 대화 무시됨 · {detail}")
            self.sub_dot.setStyleSheet("color: #6B7280; font-size: 10px;")
            self.sub_hint.setVisible(False)
            self.sub_stop.setVisible(False)
            self._sub_visible = True
            self.sub_pill.show()
            self._resize_window()
            self._done_reset_timer.start(1400)
            if self._live_conv and self.isVisible() and not self._recording:
                QtCore.QTimer.singleShot(260, lambda: self._on_relisten_requested(reset_idle=False))
            return
        self._consecutive_ignored_speech = 0
        self._last_voice_activity_at = time.monotonic()
        if self.cfg.get("voice_auto_run", True):
            self.input_box.push_history(cleaned_text)
            save_history(self.input_box._history)
            self.input_box.clear()
            self._execute_text(cleaned_text, from_voice=True)
        else:
            self.input_box.setText(cleaned_text)
            self.input_box.setFocus()
            self._set_visual_state("idle", "")

    # ---------------- Live State & Telemetry ----------------

    def _set_visual_state(self, state: str, label: str) -> None:
        if state == "silent_play":
            self._silent_this_turn = True
            self.speaker.stop()
            state = "done"
        self._state = state
        self.wave_btn.set_state(state)
        self.tray.setIcon(make_tray_icon(state != "idle", 64))

        dot_colors = {
            "listening": "#0EA5E9",
            "running": "#38BDF8",
            "guiding": "#A78BFA",
            "paused": "#F59E0B",
            "done": "#10B981",
            "error": "#EF4444",
        }
        self.sub_dot.setStyleSheet(f"color: {dot_colors.get(state, '#38BDF8')}; font-size: 10px;")

        active = state in ("listening", "running", "guiding")
        show_sub = bool(label) and state != "idle"
        self._sub_visible = show_sub
        self._base_sub_label = label if show_sub else ""
        if show_sub:
            self.sub_label.setText(label)
            self.sub_hint.setVisible(active)
            self.sub_stop.setVisible(active)
            self.sub_pill.show()
        else:
            self.sub_pill.hide()

        self._resize_window()
        if self.cfg.get("show_aura", True):
            self.aura.set_state(state)
        else:
            self.aura.set_state("idle")

    def _poll_telemetry(self) -> None:
        if WAKE_FILE.exists():
            try:
                mt = WAKE_FILE.stat().st_mtime
                if mt > self._last_wake_mtime:
                    self._last_wake_mtime = mt
                    self.summon()
            except Exception:
                pass

        now_ts = time.time()
        now_mono = time.monotonic()
        if self._recording:
            mic_bad = (self._mic is None) or self._mic.is_stalled(8.0)
            rt_bad = (self._rt_voice is not None) and (not self._rt_voice.is_alive)
            if mic_bad or rt_bad:
                if hasattr(self, "wake_listener"):
                    self.wake_listener._log(f"RECORDING_WATCHDOG_HEAL (mic_bad={mic_bad}, rt_bad={rt_bad})")
                self._stop_voice(run_transcribe=False)
                if self._live_conv and self.cfg.get("voice_always_wake", True) and self._is_live_idle_expired(now_mono):
                    self._sleep_live_conv_to_wake("stalled_idle")
                elif self._live_conv and self.isVisible():
                    QtCore.QTimer.singleShot(500, lambda: self._on_relisten_requested(reset_idle=False))
                else:
                    self._sync_wake_listener()

        rt_speaking = bool(self._rt_voice is not None and self._rt_voice.speech_started)
        if (
            self._live_conv
            and self.cfg.get("voice_always_wake", True)
            and not self.runner.is_running
            and not self.speaker.is_speaking
            and not self._voice_heard_speech
            and not rt_speaking
            and self._is_live_idle_expired(now_mono)
        ):
            self._sleep_live_conv_to_wake(f"{int(self._live_idle_timeout_sec())}s_idle")

        if (
            self._live_conv
            and self.isVisible()
            and not self._recording
            and not self.runner.is_running
            and not self.speaker.is_speaking
            and now_mono >= getattr(self, "_wake_pending_until", 0.0)
            and (now_ts - getattr(self, "_last_standby_kick", 0.0)) >= 3.0
        ):
            self._last_standby_kick = now_ts
            self._on_relisten_requested(reset_idle=False)
        elif (
            not self._live_conv
            and not self._recording
            and not self.speaker.is_speaking
            and self.cfg.get("voice_always_wake", True)
            and (now_ts - getattr(self, "_last_wake_kick", 0.0)) >= 5.0
        ):
            self._last_wake_kick = now_ts
            self._sync_wake_listener()

        if now_ts - getattr(self, "_last_quota_refresh", 0.0) >= 15.0:
            self._last_quota_refresh = now_ts
            try:
                self._sync_mode_ui()
            except Exception:
                pass

        snap = engine_bridge.get_status_snapshot()
        live = snap.get("live") or {}
        l_time = str(live.get("time", ""))
        l_state = str(live.get("state", "idle"))
        if l_time and l_time != self._last_live_time:
            self._last_live_time = l_time
            detail = live.get("detail") or {}
            caller = str(live.get("caller", "AI"))
            summary = str(detail.get("summary") or detail.get("error") or "")
            step = detail.get("step")
            total = detail.get("total")
            if l_state == "running":
                self._external_active = not self.runner.is_running
                step_txt = f" ({step}/{total})" if step and total else ""
                self._set_visual_state("running", f"{caller} · {summary}{step_txt}")
            elif l_state == "paused":
                self._external_active = False
                self._set_visual_state("paused", f"일시정지 · 사용자가 제어권 회수")
                self._done_reset_timer.start(3000)
            elif l_state in ("done", "error") and not self.runner.is_running:
                self._external_active = False
                if summary:
                    self._set_visual_state(l_state, f"{caller} · {summary[:40]}")
                    self._done_reset_timer.start(2000)

    # ---------------- Popover Panel & ChatGPT-Style Bubbles ----------------

    def _toggle_panel(self) -> None:
        self._set_panel_open(not self._panel_open)

    def _open_panel(self, tab: int = 0) -> None:
        self._switch_tab(tab)
        self._set_panel_open(True)

    def _restore_input_focus(self, retry: bool = True) -> None:
        """Bring VeloDesk back to foreground and focus prompt input so the user can type immediately."""
        if not self.isVisible() or not (self._panel_open or self._composer_open):
            return
        self._panel_opened_at = time.monotonic()
        win_native.force_foreground(int(self.winId()))
        self.raise_()
        self.activateWindow()
        self.input_box.setFocus(QtCore.Qt.FocusReason.ActiveWindowFocusReason)
        if retry:
            QtCore.QTimer.singleShot(90, lambda: (
                self._restore_input_focus(retry=False)
                if (self.isVisible() and (self._panel_open or self._composer_open) and not self.input_box.hasFocus())
                else None
            ))

    def _set_panel_open(self, open_: bool) -> None:
        self._panel_open = open_
        t = THEMES[self.theme]
        self.expand_btn.setIcon(make_chevron_icon(t["ink_muted"], open_, 15))
        if open_:
            self._hide_toast()
            self._panel_opened_at = time.monotonic()
            self._outside_mouse_was_down = win_native.is_mouse_button_down()
            self.panel.show()
            if not self._outside_click_timer.isActive():
                self._outside_click_timer.start()
            if self.pages.currentIndex() == 3:
                self._refresh_mesh_panel()
            elif self.pages.currentIndex() == 1:
                self._refresh_hub_panel()
        else:
            if not self._composer_open:
                self._outside_click_timer.stop()
            self.panel.hide()
        self._sync_island_chrome()
        if open_ and self.pages.currentIndex() == 0:
            self.input_box.setFocus()

    def _switch_tab(self, index: int) -> None:
        for i, b in enumerate(self.tab_btns):
            b.setChecked(i == index)
        self.pages.setCurrentIndex(index)
        if index == 1:
            self._refresh_hub_panel()
        elif index == 2:
            self._prov_cfg = multi_router.load_providers_config()
            self._refresh_provider_list(select_idx=max(0, self.prov_list.currentRow()))
        elif index == 3:
            self._refresh_mesh_panel()

    # ---------------- Beginner AI Connect & Multi-AI Routing Handlers ----------------

    def _set_route_mode(self, mode: str) -> None:
        self._prov_cfg["route_mode"] = mode
        multi_router.save_providers_config(self._prov_cfg)
        for k, b in self.route_btns.items():
            b.blockSignals(True)
            b.setChecked(k == mode)
            b.blockSignals(False)
        self._sync_mode_ui()

    def _refresh_provider_list(self, select_idx: int = 0) -> None:
        self.prov_list.blockSignals(True)
        self.prov_list.clear()
        for spec in multi_router.PROVIDER_CATALOG:
            pid = spec["id"]
            p = self._prov_cfg["providers"].get(pid, {})
            ready = bool(p.get("enabled")) and (not p.get("needs_key") or bool(p.get("effective_key")))
            dot = "🟢 " if ready else ("🟡 " if p.get("effective_key") else "⚪ ")
            item = QtWidgets.QListWidgetItem(f"{dot}{spec['name']}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, pid)
            self.prov_list.addItem(item)
        self.prov_list.blockSignals(False)
        idx = max(0, min(select_idx, self.prov_list.count() - 1))
        self.prov_list.setCurrentRow(idx)
        self._on_provider_selected(idx)

    def _current_provider_id(self) -> str:
        item = self.prov_list.currentItem()
        if not item:
            return "openai"
        return str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "openai")

    def _on_provider_selected(self, row: int) -> None:
        if row < 0 or row >= len(multi_router.PROVIDER_CATALOG):
            return
        spec = multi_router.PROVIDER_CATALOG[row]
        pid = spec["id"]
        p = self._prov_cfg["providers"].get(pid, {})
        self.prov_title_lbl.setText(f"{spec['name']}  ({spec['badge']})")
        self.prov_guide_lbl.setText(spec["guide"])
        self.prov_enabled_chk.setChecked(bool(p.get("enabled")))
        self.prov_key_input.setText(str(p.get("api_key") or ""))
        if not spec["needs_key"]:
            self.prov_key_input.setPlaceholderText("API 키 불필요 (로컬 무료 실행)")
        elif p.get("key_source") == "auto":
            self.prov_key_input.setPlaceholderText("✓ PC 환경/계정에서 API 키 자동 감지됨 (바꾸려면 새 키 입력)")
        else:
            self.prov_key_input.setPlaceholderText("API 키 붙여넣기")
        self.prov_model_combo.clear()
        models = list(spec.get("models") or [])
        cur_m = str(p.get("model") or spec["default_model"])
        if cur_m and cur_m not in models:
            models.insert(0, cur_m)
        self.prov_model_combo.addItems(models)
        self.prov_model_combo.setCurrentText(cur_m)
        self.prov_url_input.setText(str(p.get("base_url") or spec["base_url"]))
        lat = p.get("last_latency_ms")
        self.prov_status_lbl.setText(f"최근 응답 {lat}ms" if lat else "")

    def _open_provider_key_url(self) -> None:
        spec = multi_router.CATALOG_BY_ID.get(self._current_provider_id())
        if spec and spec.get("key_url"):
            import webbrowser
            webbrowser.open_new_tab(spec["key_url"])

    def _save_current_provider(self) -> dict:
        pid = self._current_provider_id()
        p = self._prov_cfg["providers"][pid]
        p["enabled"] = bool(self.prov_enabled_chk.isChecked())
        p["api_key"] = self.prov_key_input.text().strip()
        p["model"] = self.prov_model_combo.currentText().strip() or p["model"]
        p["base_url"] = self.prov_url_input.text().strip().rstrip("/") or p["base_url"]
        multi_router.save_providers_config(self._prov_cfg)
        self._prov_cfg = multi_router.load_providers_config()
        self._refresh_provider_list(select_idx=self.prov_list.currentRow())
        self.prov_status_lbl.setText("저장 완료 ✓")
        self._sync_mode_ui()
        return self._prov_cfg["providers"][pid]

    def _test_current_provider(self) -> None:
        prov = self._save_current_provider()
        pid = prov["id"]
        if prov.get("needs_key") and not prov.get("effective_key"):
            self.prov_status_lbl.setText("API 키를 먼저 입력해 주세요")
            return
        self.prov_status_lbl.setText("연결 확인 중...")

        def _worker() -> None:
            res = multi_router.test_provider(prov)
            self.signals.aiTestDone.emit(pid, bool(res["ok"]), int(res["latency_ms"]), str(res["reply"]))

        threading.Thread(target=_worker, name="opensky-ai-test", daemon=True).start()

    def _on_ai_test_done(self, pid: str, ok: bool, ms: int, reply: str) -> None:
        if ok:
            self._prov_cfg["providers"][pid]["last_latency_ms"] = ms
            self._prov_cfg["providers"][pid]["enabled"] = True
            multi_router.save_providers_config(self._prov_cfg)
            self._prov_cfg = multi_router.load_providers_config()
            self._refresh_provider_list(select_idx=self.prov_list.currentRow())
            self.prov_status_lbl.setText(f"✓ 연결 성공 · {ms}ms")
            self._sync_mode_ui()
        else:
            self.prov_status_lbl.setText(f"실패: {reply[:42]}")

    def _discover_local_ais(self) -> None:
        self.prov_status_lbl.setText("로컬 AI 탐색 중...")

        def _worker() -> None:
            found = multi_router.discover_local_ais()
            if not found:
                self.signals.localDiscoverDone.emit("실행 중인 Ollama(11434) / LM Studio(1234)가 없습니다.")
                return
            cfg = multi_router.load_providers_config()
            names = []
            for f in found:
                pid = f["id"]
                if pid in cfg["providers"]:
                    cfg["providers"][pid]["enabled"] = True
                    cfg["providers"][pid]["model"] = f["models"][0]
                    names.append(f"{f['name']}({f['models'][0]})")
            multi_router.save_providers_config(cfg)
            self.signals.localDiscoverDone.emit("연결 완료: " + ", ".join(names))

        threading.Thread(target=_worker, name="opensky-local-discover", daemon=True).start()

    def _on_local_discover_done(self, msg: str) -> None:
        self._prov_cfg = multi_router.load_providers_config()
        self._refresh_provider_list(select_idx=self.prov_list.currentRow())
        self.prov_status_lbl.setText(msg[:52])
        self._sync_mode_ui()

    def _copy_mcp_snippet(self) -> None:
        exe = str(velodesk_engine.VELODESK_EXE)
        snippet = json.dumps(
            {"mcpServers": {"velodesk": {"command": exe, "args": ["mcp"]}}},
            ensure_ascii=False,
            indent=2,
        )
        QtWidgets.QApplication.clipboard().setText(snippet)
        self.prov_status_lbl.setText("MCP JSON 복사됨 ✓")

    def _empty_chat_html(self) -> str:
        t = THEMES[self.theme]
        return (
            f"<div style='color:{t['ink_muted']}; padding:22px 10px; line-height:1.75;'>"
            f"<div style='color:{t['ink_strong']}; font-size:14px; font-weight:600; margin-bottom:6px;'>Skydive Fast 준비됨 ⚡</div>"
            "• <b>1~2초 직결 스트리밍</b>으로 유튜브 재생·웹 검색·화면 제어·번역을 바로 처리합니다.<br>"
            "• 좌측 <b>파형 버튼</b>으로 음성 명령, 입력창에 <b>/</b>로 빠른 명령 팔레트를 열어보세요.<br>"
            "• 바깥 화면을 클릭하면 대화창이 깔끔하게 닫히고, <b>고정</b> 버튼으로 열어둘 수 있습니다."
            "</div>"
        )

    def _clear_chat(self) -> None:
        self.speaker.stop()
        self.runner.clear_history()
        self._chat_entries.clear()
        self._streaming_text = ""
        self._last_ai_text = ""
        self._last_shot_path = ""
        self._stream_dirty = False
        self.chat_view.setHtml(self._empty_chat_html())
        self.shot_preview.hide()

    def _copy_last_reply(self) -> None:
        txt = (self._last_ai_text or self._streaming_text).strip()
        if not txt:
            return
        QtWidgets.QApplication.clipboard().setText(txt)
        orig = self.copy_btn.text()
        self.copy_btn.setText("복사됨 ✓")
        QtCore.QTimer.singleShot(1100, lambda: self.copy_btn.setText(orig))

    def _on_pin_toggled(self, checked: bool) -> None:
        self._panel_pinned = bool(checked)
        self.pin_btn.setText("고정됨" if self._panel_pinned else "고정")

    def _render_chat_entries(self) -> None:
        t = THEMES[self.theme]
        if not self._chat_entries and not self._streaming_text:
            self.chat_view.setHtml(self._empty_chat_html())
            return

        step_bg = "rgba(255,255,255,0.05)" if self.theme == "dark" else "rgba(0,0,0,0.045)"
        parts: list[str] = []
        for entry in self._chat_entries[-40:]:
            kind = entry["kind"]
            msg = entry["text"]
            el = entry.get("elapsed", 0.0)
            if kind == "user":
                escaped = _html.escape(msg).replace("\n", "<br>")
                parts.append(
                    f"<table width='100%' cellspacing='0' cellpadding='0' style='margin:6px 0 8px 0;'><tr>"
                    f"<td width='18%'></td>"
                    f"<td align='right'><table cellspacing='0' cellpadding='0'><tr>"
                    f"<td style='background:{t['user_bubble']}; color:{t['ink_strong']}; padding:7px 13px; border-radius:14px; font-size:13px;'>"
                    f"{escaped}</td></tr></table></td></tr></table>"
                )
            elif kind == "step":
                escaped = _html.escape(msg)
                parts.append(
                    f"<div align='left' style='margin:2px 0; font-size:11.5px; color:{t['ink_muted']};'>"
                    f"<span style='background:{step_bg}; padding:2px 8px; border-radius:8px;'>◦ {escaped}</span></div>"
                )
            elif kind == "error":
                escaped = _html.escape(msg).replace("\n", "<br>")
                parts.append(
                    f"<div align='left' style='margin:6px 0; padding:8px 11px; border-radius:10px; "
                    f"background:rgba(239,68,68,0.12); color:#F87171; font-size:12.5px;'>{escaped}</div>"
                )
            elif kind == "info":
                escaped = _html.escape(msg).replace("\n", "<br>")
                parts.append(
                    f"<div align='left' style='margin:4px 0; color:{t['ink_muted']}; font-size:12px;'>{escaped}</div>"
                )
            else:
                body_html = render_markdown_html(msg, self.theme)
                badge = (
                    f" <span style='color:{t['ink_muted']}; font-size:10.5px;'>⚡ {el:.1f}s</span>"
                    if el and el > 0.05 else ""
                )
                parts.append(
                    f"<div align='left' style='margin:6px 14px 10px 0; color:{t['ink']}; font-size:13px; line-height:1.62;'>"
                    f"{body_html}{badge}</div>"
                )

        if self._streaming_text:
            body_html = render_markdown_html(self._streaming_text, self.theme)
            parts.append(
                f"<div align='left' style='margin:6px 14px 10px 0; color:{t['ink']}; font-size:13px; line-height:1.62;'>"
                f"{body_html}<span style='color:#38BDF8;'>▍</span></div>"
            )

        self.chat_view.setHtml("".join(parts))
        sb = self.chat_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _append_chat(self, kind: str, message: str) -> None:
        if not message:
            return
        if kind == "user":
            self._step_trail.clear()
            if hasattr(self, "step_timeline"):
                self.step_timeline.hide()
        elif kind == "step":
            short = message.split("\n", 1)[0][:34]
            self._step_trail.append(f"✓ {short}")
            if hasattr(self, "step_timeline"):
                self.step_timeline.setText("  →  ".join(self._step_trail[-4:]))
                self.step_timeline.show()
        el = (time.time() - self._task_started_at) if (kind == "ai" and self._task_started_at > 0.0) else 0.0
        if kind == "ai":
            self._last_ai_text = message
        self._chat_entries.append({"kind": kind, "text": message, "elapsed": el})
        if len(self._chat_entries) > 60:
            self._chat_entries = self._chat_entries[-60:]
        self._render_chat_entries()

    def _show_screenshot(self, path: str) -> None:
        self._last_shot_path = path
        pix = QtGui.QPixmap(path)
        if pix.isNull():
            return
        scaled = pix.scaled(
            QtCore.QSize(self.PANEL_W - 36, 100),
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        self.shot_preview.setPixmap(scaled)
        self.shot_preview.show()

    def _refresh_mesh_panel(self) -> None:
        """Async non-blocking Browser Mesh status refresh (0 ms Qt UI stall)."""
        if self._mesh_refreshing:
            return
        self._mesh_refreshing = True

        def _worker() -> None:
            status_txt = "Browser Mesh 상태 조회 실패"
            sessions_html = ""
            try:
                code, out, _err = engine_bridge.run_opensky(["mesh", "doctor"], timeout=10)
                if code == 0 and out:
                    doc = json.loads(out)
                    ver = doc.get("agent_browser_version", "?")
                    ok = "SHA-256 확인" if doc.get("agent_browser_verified") else "미검증"
                    ch = "보호됨" if doc.get("owner_chrome_running") else "미실행"
                    cnt = doc.get("active_sessions", 0)
                    status_txt = f"Browser Mesh 정상 · v{ver} ({ok}) · Chrome {ch} · 세션 {cnt}개"
                    sessions = doc.get("sessions") or {}
                    if sessions:
                        rows = [
                            f"<b>{_html.escape(str(sid))}</b> &nbsp; <span style='color:#38BDF8;'>{_html.escape(str(s.get('url', '-')))}</span>"
                            for sid, s in sessions.items()
                        ]
                        sessions_html = "<br>".join(rows)
            except Exception:
                pass
            finally:
                self._mesh_refreshing = False
                self.signals.meshRefreshed.emit(status_txt, sessions_html)

        threading.Thread(target=_worker, name="opensky-mesh-refresh", daemon=True).start()

    def _apply_mesh_panel(self, status_txt: str, sessions_html: str) -> None:
        self.mesh_status_lbl.setText(status_txt)
        if sessions_html:
            self.mesh_sessions_box.setHtml(sessions_html)
        else:
            t = THEMES[self.theme]
            self.mesh_sessions_box.setHtml(
                f"<div style='color:{t['ink_muted']}; padding:10px;'>열린 격리 세션이 없습니다.</div>"
            )

    # ---------------- Settings Handlers ----------------

    def _on_exclude_toggled(self, checked: bool) -> None:
        self.cfg["exclude_from_capture"] = checked
        save_settings(self.cfg)
        win_native.set_exclude_from_capture(int(self.winId()), checked)
        self.aura._exclude = checked
        if self.aura.isVisible():
            win_native.set_exclude_from_capture(int(self.aura.winId()), checked)

    def _on_outside_close_toggled(self, checked: bool) -> None:
        self.cfg["close_on_outside_click"] = bool(checked)
        save_settings(self.cfg)

    def _on_aura_toggled(self, checked: bool) -> None:
        self.cfg["show_aura"] = checked
        save_settings(self.cfg)
        if not checked:
            self.aura.set_state("idle")

    def _on_voice_auto_toggled(self, checked: bool) -> None:
        self.cfg["voice_auto_run"] = checked
        save_settings(self.cfg)

    def _on_voice_rt_toggled(self, checked: bool) -> None:
        self.cfg["voice_realtime"] = checked
        save_settings(self.cfg)

    def _on_voice_tts_toggled(self, checked: bool) -> None:
        self.cfg["voice_tts"] = checked
        save_settings(self.cfg)
        if not checked:
            self.speaker.stop()

    def _on_voice_filter_toggled(self, checked: bool) -> None:
        self.cfg["voice_filter_external"] = bool(checked)
        save_settings(self.cfg)

    def _on_wake_only_toggled(self, checked: bool) -> None:
        self.cfg["voice_wake_word_only"] = bool(checked)
        save_settings(self.cfg)

    def _on_always_wake_toggled(self, checked: bool) -> None:
        self.cfg["voice_always_wake"] = bool(checked)
        save_settings(self.cfg)
        self._sync_wake_listener()

    def _on_live_idle_changed(self, idx: int) -> None:
        if not hasattr(self, "live_idle_combo"):
            return
        sec = int(self.live_idle_combo.itemData(idx) or 0)
        self.cfg["live_idle_timeout_s"] = sec
        save_settings(self.cfg)
        self._last_voice_activity_at = time.monotonic()

    def _set_live_conv(self, checked: bool) -> None:
        self._live_conv = bool(checked)
        self.cfg["live_conversation"] = self._live_conv
        save_settings(self.cfg)
        if hasattr(self, "live_conv_chip") and self.live_conv_chip.isChecked() != self._live_conv:
            self.live_conv_chip.blockSignals(True)
            self.live_conv_chip.setChecked(self._live_conv)
            self.live_conv_chip.blockSignals(False)
        if hasattr(self, "chk_live_conv") and self.chk_live_conv.isChecked() != self._live_conv:
            self.chk_live_conv.blockSignals(True)
            self.chk_live_conv.setChecked(self._live_conv)
            self.chk_live_conv.blockSignals(False)
        self._sync_mode_ui()


def run_qa_shots(out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    app = QtWidgets.QApplication(sys.argv)
    desk = VeloDeskDesk(exclude_override=False, theme_override="dark")
    desk.show()
    app.processEvents()

    def snap(name: str) -> None:
        app.processEvents()
        time.sleep(0.16)
        app.processEvents()
        desk.grab().save(str(out_dir / f"{name}.png"))

    # 1. Skydive Compact Idle Pill (Dark)
    snap("01_skydive_dark_idle")

    # 2. Skydive Active Voice Listening + Subtitle Pill
    desk._set_visual_state("listening", "Listening · 말씀하세요 (파형 클릭 시 전송)")
    desk.wave_btn.set_audio_level(0.78)
    for _ in range(6):
        desk.wave_btn._tick()
    desk.primary_btn.setProperty("running", True)
    desk.primary_btn.setIcon(make_stop_icon("#FFFFFF", 18))
    desk.primary_btn.style().unpolish(desk.primary_btn)
    desk.primary_btn.style().polish(desk.primary_btn)
    snap("02_skydive_listening")

    # 3. Skydive Expanded ChatGPT-style Popover (Dark)
    desk._set_visual_state("running", "Claude · '저장' 버튼 클릭 중 (2/4)")
    desk._open_panel(tab=0)
    desk._append_chat("user", "메모장 열고 오늘 회의 요약 적어줘")
    desk._append_chat("step", "opensky:launch (메모장)")
    desk._append_chat("step", "opensky:act (type 52 chars)")
    desk._append_chat("ai", "메모장을 열고 오늘 회의 핵심 내용 3건을 정리해 입력했습니다.")
    snap("03_skydive_dark_popover")

    # 4. VeloDesk Productivity Hub Tab (Dark) — PC Health, 1-Click Actions, Smart Clipboard Vault
    desk._set_visual_state("idle", "")
    desk._open_panel(tab=1)
    desk._refresh_hub_panel()
    desk._sync_primary_btn()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3.0 and "불러오는 중" in desk.hub_health_lbl.text():
        app.processEvents()
        time.sleep(0.08)
    snap("04_velodesk_hub")

    # 5. VeloDesk AI Connect & Multi-AI Routing Tab (Dark)
    desk._open_panel(tab=2)
    desk._sync_primary_btn()
    snap("05_velodesk_ai_connect")

    # 6. Light Mode (Browser Mesh tab)
    desk._toggle_theme()
    desk._open_panel(tab=3)
    desk._sync_primary_btn()
    snap("06_velodesk_light_mesh")

    desk.close()
    return 0


def main() -> int:
    if "--qa-shot" in sys.argv:
        idx = sys.argv.index("--qa-shot")
        out = Path(sys.argv[idx + 1]) if idx + 1 < len(sys.argv) else Path(r"docs/assets")
        return run_qa_shots(out)

    inst = win_native.SingleInstance()
    if inst.already_running:
        WAKE_FILE.write_text(datetime.now().isoformat(), encoding="utf-8")
        return 0

    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("VeloDesk")

    desk = VeloDeskDesk()
    hk_filter = HotkeyEventFilter(desk.handle_hotkey)
    app.installNativeEventFilter(hk_filter)

    desk.show()
    desk.summon()
    rc = app.exec()
    inst.close()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
