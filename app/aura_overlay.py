"""Skydive-style click-through Screen-Edge Aura overlay.
Renders an understated, refined atmospheric border glow around the monitor whenever VeloDesk
is actively listening, controlling the screen, guiding, or paused. Hidden completely when idle.
Excluded from all VeloDesk screenshots via WDA_EXCLUDEFROMCAPTURE."""
from __future__ import annotations

import math
from PySide6 import QtCore, QtGui, QtWidgets

import win_native


STATE_COLORS = {
    "idle": None,
    "listening": QtGui.QColor("#60A5FA"),   # Skydive soft luminous sky-blue voice glow
    "running": QtGui.QColor("#38BDF8"),     # Active computer-use sky aura
    "guiding": QtGui.QColor("#A78BFA"),     # Visual annotation guide glow
    "paused": QtGui.QColor("#F59E0B"),      # Amber — user took control
    "done": QtGui.QColor("#10B981"),        # Subtle completion emerald fade
    "error": QtGui.QColor("#EF4444"),       # Error red
}


class ScreenEdgeAura(QtWidgets.QWidget):
    """Full-screen transparent, click-through, capture-excluded glowing edge border."""

    def __init__(self, exclude_from_capture: bool = True):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowTransparentForInput
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._exclude = exclude_from_capture
        self._state = "idle"
        self._phase = 0.0
        self._intensity = 0.0
        self._target_intensity = 0.0
        self._audio_boost = 0.0

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._sync_geometry()

    def _sync_geometry(self) -> None:
        screen = QtGui.QGuiApplication.primaryScreen()
        if screen:
            self.setGeometry(screen.geometry())

    def set_audio_level(self, level: float) -> None:
        self._audio_boost = max(0.0, min(1.0, level))

    def set_state(self, state: str) -> None:
        if state not in STATE_COLORS:
            state = "idle"
        self._state = state
        if state == "idle":
            self._target_intensity = 0.0
        else:
            self._sync_geometry()
            self._target_intensity = 1.0
            if not self.isVisible():
                self.show()
                hwnd = int(self.winId())
                win_native.make_click_through_noactivate(hwnd)
                if self._exclude:
                    win_native.set_exclude_from_capture(hwnd, True)
            if not self._timer.isActive():
                self._timer.start()
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.08) % math.tau
        self._intensity += (self._target_intensity - self._intensity) * 0.22
        if self._target_intensity == 0.0 and self._intensity < 0.02:
            self._intensity = 0.0
            self._timer.stop()
            self.hide()
            return
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        base = STATE_COLORS.get(self._state)
        if not base or self._intensity <= 0.01:
            return

        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        pulse = 0.72 + 0.28 * math.sin(self._phase)
        if self._state == "listening":
            pulse = min(1.15, 0.68 + 0.48 * self._audio_boost)
        alpha_scale = self._intensity * pulse
        glow_depth = 16

        def edge_color(a: float) -> QtGui.QColor:
            c = QtGui.QColor(base)
            c.setAlphaF(max(0.0, min(1.0, a)))
            return c

        for rect, start, stop, peak in (
            ((0, 0, w, glow_depth), (0, 0), (0, glow_depth), 0.36),
            ((0, h - glow_depth, w, glow_depth), (0, h), (0, h - glow_depth), 0.30),
            ((0, 0, glow_depth, h), (0, 0), (glow_depth, 0), 0.30),
            ((w - glow_depth, 0, glow_depth, h), (w, 0), (w - glow_depth, 0), 0.30),
        ):
            g = QtGui.QLinearGradient(*start, *stop)
            g.setColorAt(0.0, edge_color(peak * alpha_scale))
            g.setColorAt(1.0, edge_color(0.0))
            p.fillRect(*rect, g)

        pen = QtGui.QPen(edge_color(0.82 * alpha_scale), 2.5)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(1.5, 1.5, w - 3.0, h - 3.0), 8.0, 8.0)
        p.end()
