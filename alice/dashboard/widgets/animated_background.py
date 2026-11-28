"""Very subtle moving aurora behind the main content. Paused when not visible/active."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QRadialGradient
from PySide6.QtWidgets import QWidget

from alice.dashboard import theme


class AnimatedBackground(QWidget):
    FPS = 15  # deliberately low: this is ambience, not content

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._t0 = time.monotonic()
        self.enabled = True
        self._timer = QTimer(self)
        self._timer.setInterval(int(1000 / self.FPS))
        self._timer.timeout.connect(self.update)
        app = QGuiApplication.instance()
        if app:
            app.applicationStateChanged.connect(lambda _s: self._sync())

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        self._sync()
        self.update()

    def _sync(self) -> None:
        active = (self.enabled and self.isVisible()
                  and QGuiApplication.applicationState() == Qt.ApplicationActive)
        if active and not self._timer.isActive():
            self._timer.start()
        elif not active:
            self._timer.stop()

    def showEvent(self, e): super().showEvent(e); self._sync()
    def hideEvent(self, e): super().hideEvent(e); self._sync()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG_MAIN))
        t = (time.monotonic() - self._t0) if self.enabled else 0.0
        w, h = self.width(), self.height()
        for (fx, fy, sp, col, rad, a) in (
            (0.2, 0.15, 0.11, theme.BLUE, 0.55, 0.13),
            (0.85, 0.8, 0.09, theme.VIOLET, 0.5, 0.11),
            (0.6, 0.3, 0.07, theme.CYAN, 0.4, 0.06),
        ):
            cx = w * (fx + 0.12 * math.sin(t * sp * 2 + fx * 9))
            cy = h * (fy + 0.12 * math.cos(t * sp * 2 + fy * 7))
            g = QRadialGradient(QPointF(cx, cy), max(w, h) * rad)
            c0 = QColor(col); c0.setAlphaF(a); c1 = QColor(col); c1.setAlphaF(0)
            g.setColorAt(0, c0); g.setColorAt(1, c1)
            p.fillRect(self.rect(), g)
