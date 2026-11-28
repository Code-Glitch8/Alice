"""Reusable design-system widgets for the ALICE dashboard."""
from __future__ import annotations

import html
from collections import deque
from typing import Callable, Optional

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPropertyAnimation, QSize, Qt, QTimer, Signal, QPointF, QRectF,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from alice.dashboard import theme
from alice.dashboard.components.icons import make_icon


def fade_in(widget: QWidget, ms: int = 220) -> None:
    """One-shot opacity fade; the effect is removed afterwards so it never costs paint time."""
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(ms); anim.setStartValue(0.0); anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    anim.finished.connect(lambda: widget.setGraphicsEffect(None))
    anim.start(QPropertyAnimation.DeleteWhenStopped)


def soft_shadow(widget: QWidget, blur: int = 28, alpha: int = 90) -> None:
    fx = QGraphicsDropShadowEffect(widget)
    fx.setBlurRadius(blur); fx.setOffset(0, 6); fx.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(fx)


class Card(QFrame):
    """Glass-like surface with a title and a body layout."""

    def __init__(self, title: str = "", subtitle: str = "", parent=None, elevated: bool = False):
        super().__init__(parent)
        self.setObjectName("cardElevated" if elevated else "card")
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(20, 18, 20, 18)
        self._outer.setSpacing(10)
        if title:
            t = QLabel(title); t.setObjectName("cardTitle"); self._outer.addWidget(t)
        if subtitle:
            s = QLabel(subtitle); s.setObjectName("muted"); s.setWordWrap(True)
            self._outer.addWidget(s)
        self.body = QVBoxLayout(); self.body.setSpacing(8)
        self._outer.addLayout(self.body)

    def add(self, w: QWidget) -> QWidget:
        self.body.addWidget(w); return w


def muted_label(text: str, wrap: bool = True) -> QLabel:
    l = QLabel(text); l.setObjectName("muted"); l.setWordWrap(wrap)
    l.setStyleSheet(f"color:{theme.TEXT_MUTED}; font-size:{theme.TYPE['small']}pt; letter-spacing:0; background:transparent;")
    return l


class StatusChip(QFrame):
    """Pill with a coloured dot (animated pulse for in-progress states)."""

    def __init__(self, text: str = "", level: str = "muted", parent=None):
        super().__init__(parent)
        self.setObjectName("statusChip")
        self.setStyleSheet(f"QFrame#statusChip{{background:{theme.BG_ELEVATED};border:1px solid {theme.BORDER};border-radius:12px;}}")
        lay = QHBoxLayout(self); lay.setContentsMargins(10, 4, 12, 4); lay.setSpacing(7)
        self._dot = QLabel(); self._dot.setFixedSize(8, 8)
        self._text = QLabel(text)
        self._text.setStyleSheet(f"background:transparent;color:{theme.TEXT};font-size:{theme.TYPE['small']}pt;")
        lay.addWidget(self._dot); lay.addWidget(self._text)
        self._pulse = False; self._on = True
        self._timer = QTimer(self); self._timer.setInterval(600)
        self._timer.timeout.connect(self._blink)
        self.set(text, level)

    COLORS = {"ok": theme.SUCCESS, "busy": theme.CYAN, "warn": theme.WARNING,
              "error": theme.ERROR, "muted": "#56627A"}

    def set(self, text: str, level: str = "muted", pulse: bool = False) -> None:
        self._text.setText(text)
        self._level = level
        self._pulse = pulse
        self._paint_dot(True)
        if pulse and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()

    def text(self) -> str: return self._text.text()
    def level(self) -> str: return self._level

    def _paint_dot(self, on: bool) -> None:
        c = QColor(self.COLORS.get(self._level, "#56627A")); c.setAlphaF(1.0 if on else 0.3)
        self._dot.setStyleSheet(f"background:{c.name(QColor.HexArgb)};border-radius:4px;")

    def _blink(self) -> None:
        self._on = not self._on; self._paint_dot(self._on)

    def showEvent(self, e):
        super().showEvent(e)
        if self._pulse: self._timer.start()

    def hideEvent(self, e):
        super().hideEvent(e); self._timer.stop()


class NavButton(QPushButton):
    def __init__(self, icon_name: str, text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("navButton"); self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._icon_name, self._text = icon_name, text
        self.setIconSize(QSize(20, 20)); self.setToolTip(text)
        self.toggled.connect(self._restyle)
        self.set_compact(False); self._restyle(False)

    def _restyle(self, checked: bool) -> None:
        self.setIcon(make_icon(self._icon_name, theme.CYAN if checked else theme.TEXT_MUTED, 20))

    def set_compact(self, compact: bool) -> None:
        self.setText("" if compact else "  " + self._text)
        self.setStyleSheet("text-align:center;padding:11px 0;" if compact else "")


class AnimatedStack(QStackedWidget):
    """Stacked pages with a short fade on change (kept brief so it never feels slow)."""

    def set_page(self, index: int) -> None:
        if index == self.currentIndex():
            return
        self.setCurrentIndex(index)
        w = self.currentWidget()
        if w is not None:
            fade_in(w, 180)


class Sparkline(QWidget):
    """Lightweight history chart of real samples."""

    def __init__(self, color: str = theme.BLUE, maxlen: int = 60, parent=None):
        super().__init__(parent)
        self.color = color
        self.values: deque[float] = deque(maxlen=maxlen)
        self.setMinimumHeight(38)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def push(self, v: Optional[float]) -> None:
        if v is not None:
            self.values.append(max(0.0, min(100.0, float(v)))); self.update()

    def paintEvent(self, _e):
        if len(self.values) < 2:
            return
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height() - 4
        n = self.values.maxlen or 60
        step = w / (n - 1)
        x0 = w - step * (len(self.values) - 1)
        path = QPainterPath()
        for i, v in enumerate(self.values):
            pt = QPointF(x0 + i * step, 2 + h * (1 - v / 100.0))
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        c = QColor(self.color)
        fill = QPainterPath(path); fill.lineTo(w, h + 2); fill.lineTo(x0, h + 2); fill.closeSubpath()
        fc = QColor(c); fc.setAlphaF(0.14); p.fillPath(fill, fc)
        p.setPen(QPen(c, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)); p.drawPath(path)


class MetricCard(Card):
    """Title + big value + progress bar + optional sparkline. Shows 'Unavailable' honestly."""

    def __init__(self, title: str, color: str = theme.BLUE, spark: bool = False, parent=None):
        super().__init__(title, parent=parent)
        self.value_label = QLabel("—"); self.value_label.setObjectName("metricValue")
        self.detail = muted_label("")
        self.bar = QProgressBar(); self.bar.setRange(0, 100); self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setStyleSheet(f"QProgressBar::chunk{{background:{color};border-radius:4px;}}")
        self.spark = Sparkline(color) if spark else None
        self.add(self.value_label); self.add(self.bar); self.add(self.detail)
        if self.spark: self.add(self.spark)

    def set_value(self, percent: Optional[float], text: Optional[str] = None, detail: str = "") -> None:
        if percent is None:
            self.value_label.setText(text or "Unavailable"); self.bar.setValue(0); self.bar.setEnabled(False)
        else:
            self.value_label.setText(text or f"{percent:.0f}%"); self.bar.setValue(int(percent)); self.bar.setEnabled(True)
            if self.spark: self.spark.push(percent)
        self.detail.setText(detail)


class InfoCard(Card):
    """Title + one value line + detail; for non-numeric status (model, connection ...)."""

    def __init__(self, title: str, parent=None):
        super().__init__(title, parent=parent)
        self.value_label = QLabel("—"); self.value_label.setObjectName("cardBody")
        self.value_label.setStyleSheet(f"font-size:{theme.TYPE['section']}pt;font-weight:600;background:transparent;")
        self.value_label.setWordWrap(True)
        self.detail = muted_label("")
        self.add(self.value_label); self.add(self.detail)

    def set_value(self, value: str, detail: str = "") -> None:
        self.value_label.setText(value); self.detail.setText(detail)


class ThinkingIndicator(QWidget):
    """Three softly pulsing dots + status text. Timer runs only while visible."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self.text = "ALICE is thinking…"
        self.setFixedHeight(34)
        self._timer = QTimer(self); self._timer.setInterval(40)
        self._timer.timeout.connect(self._step)
        self.hide()

    def start(self, text: str = "ALICE is thinking…") -> None:
        self.text = text; self.show()

    def stop(self) -> None:
        self.hide()

    def showEvent(self, e): super().showEvent(e); self._timer.start()
    def hideEvent(self, e): super().hideEvent(e); self._timer.stop()

    def _step(self) -> None:
        self._phase += 0.12; self.update()

    def paintEvent(self, _e):
        import math
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        for i in range(3):
            a = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(self._phase * 2.2 - i * 0.9))
            c = QColor(theme.CYAN if i != 1 else theme.BLUE); c.setAlphaF(a)
            p.setBrush(c); p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(14 + i * 16, self.height() / 2), 4.5, 4.5)
        p.setPen(QColor(theme.TEXT_MUTED)); p.setFont(theme.app_font(theme.TYPE["small"]))
        p.drawText(QRectF(64, 0, self.width() - 64, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text)


class MessageBubble(QFrame):
    """One chat message. ALICE replies render Markdown (code blocks keep monospace)."""

    def __init__(self, role: str, text: str, parent=None):
        super().__init__(parent)
        self.role = role
        user = role == "user"; err = role == "error"
        bg = ("qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 rgba(67,139,255,0.34),stop:1 rgba(144,107,255,0.30))"
              if user else ("rgba(255,98,122,0.10)" if err else theme.BG_CARD))
        border = ("rgba(67,139,255,0.35)" if user else ("rgba(255,98,122,0.4)" if err else theme.BORDER))
        self.setObjectName("bubble")
        self.setStyleSheet(f"QFrame#bubble{{background:{bg};border:1px solid {border};border-radius:16px;}}")
        lay = QVBoxLayout(self); lay.setContentsMargins(14, 10, 14, 12); lay.setSpacing(4)
        who = QLabel("You" if user else ("ALICE · error" if err else "ALICE"))
        who.setStyleSheet(f"background:transparent;font-size:{theme.TYPE['label']}pt;font-weight:700;letter-spacing:1px;"
                          f"color:{theme.ERROR if err else (theme.CYAN if not user else '#CFE0FF')};")
        lay.addWidget(who)
        self.view = QTextBrowser()
        self.view.setFrameShape(QFrame.NoFrame)
        self.view.setOpenExternalLinks(True)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setStyleSheet("background:transparent;border:none;padding:0;")
        self.view.document().setDefaultStyleSheet(
            f"pre,code{{font-family:{', '.join(theme.MONO_STACK)};}} "
            f"pre{{background:#0B111D;padding:8px;}} a{{color:{theme.CYAN};}}")
        self.view.document().setDocumentMargin(2)
        if user or err:
            self.view.setPlainText(text)
        else:
            self.view.setMarkdown(text)
        self.view.document().documentLayout().documentSizeChanged.connect(self._fit)
        lay.addWidget(self.view)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self._fit()

    def plain_text(self) -> str:
        return self.view.toPlainText()

    def _fit(self, *_a) -> None:
        h = int(self.view.document().size().height()) + 6
        self.view.setFixedHeight(max(24, h))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.view.document().setTextWidth(max(50, self.view.viewport().width()))
        self._fit()


class ChatView(QScrollArea):
    """Scrolling conversation: bubbles aligned left/right, smooth autoscroll, entrance fade."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True); self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host = QWidget(); host.setObjectName("chatHost"); host.setStyleSheet("#chatHost{background:transparent;}")
        self._lay = QVBoxLayout(host); self._lay.setContentsMargins(24, 18, 24, 18); self._lay.setSpacing(14)
        self._lay.addStretch(1)
        self.setWidget(host)
        self.viewport().setStyleSheet("background:transparent;")
        self.bubbles: list[MessageBubble] = []
        self._scroll_anim = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
        self._scroll_anim.setDuration(200); self._scroll_anim.setEasingCurve(QEasingCurve.OutCubic)
        self.verticalScrollBar().rangeChanged.connect(self._on_range)
        self._stick = True

    MAX_FRACTION = 0.78

    def add_message(self, role: str, text: str) -> MessageBubble:
        bubble = MessageBubble(role, text)
        row = QWidget(); row.setStyleSheet("background:transparent;")
        h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0)
        if role == "user":
            h.addStretch(1); h.addWidget(bubble)
        else:
            h.addWidget(bubble); h.addStretch(1)
        self._lay.insertWidget(self._lay.count() - 1, row)
        self.bubbles.append(bubble)
        self._limit_width(bubble)
        fade_in(row, 240)
        self._stick = True
        return bubble

    def clear_messages(self) -> None:
        for b in self.bubbles:
            b.parentWidget().deleteLater()
        self.bubbles.clear()

    def _limit_width(self, b: MessageBubble) -> None:
        b.setMaximumWidth(max(260, int(self.viewport().width() * self.MAX_FRACTION)))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        for b in self.bubbles:
            self._limit_width(b)

    def _on_range(self, _lo, hi) -> None:
        if self._stick:
            self._scroll_anim.stop()
            self._scroll_anim.setStartValue(self.verticalScrollBar().value())
            self._scroll_anim.setEndValue(hi)
            self._scroll_anim.start()
            QTimer.singleShot(260, lambda: setattr(self, "_stick", False))


class Composer(QFrame):
    """Floating message composer: multiline input, voice and send buttons, recording status."""

    send_requested = Signal()
    voice_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("composer"); self.setProperty("focused", False)
        soft_shadow(self, 36, 110)
        root = QVBoxLayout(self); root.setContentsMargins(14, 10, 10, 10); root.setSpacing(4)
        self.status = QLabel(""); self.status.setStyleSheet(f"background:transparent;color:{theme.ERROR};font-size:{theme.TYPE['small']}pt;")
        self.status.hide(); root.addWidget(self.status)
        row = QHBoxLayout(); row.setSpacing(8)
        self.input = QTextEdit(); self.input.setObjectName("composerInput")
        self.input.setAcceptRichText(False)
        self.input.setFixedHeight(64)
        self.input.setPlaceholderText("Ask ALICE a question or request a supported desktop action…  (Ctrl+Enter to send)")
        self.input.installEventFilter(self)
        self.voice_button = QPushButton(); self.voice_button.setIcon(make_icon("mic", theme.CYAN, 20))
        self.voice_button.setIconSize(QSize(20, 20)); self.voice_button.setObjectName("secondaryButton")
        self.voice_button.setFixedSize(44, 44); self.voice_button.setCursor(Qt.PointingHandCursor)
        self.voice_button.setToolTip("Start voice input")
        self.voice_button.clicked.connect(self.voice_clicked)
        self.send_button = QPushButton(); self.send_button.setIcon(make_icon("send", "#FFFFFF", 20))
        self.send_button.setIconSize(QSize(20, 20)); self.send_button.setObjectName("primaryButton")
        self.send_button.setFixedSize(44, 44); self.send_button.setCursor(Qt.PointingHandCursor)
        self.send_button.setToolTip("Send (Ctrl+Enter)")
        self.send_button.clicked.connect(self.send_requested)
        row.addWidget(self.input, 1); row.addWidget(self.voice_button, 0, Qt.AlignBottom)
        row.addWidget(self.send_button, 0, Qt.AlignBottom)
        root.addLayout(row)

    def eventFilter(self, obj, ev):
        if obj is self.input and ev.type() in (QEvent.FocusIn, QEvent.FocusOut):
            self.setProperty("focused", ev.type() == QEvent.FocusIn)
            self.style().unpolish(self); self.style().polish(self)
        return super().eventFilter(obj, ev)

    def set_recording(self, recording: bool, label: str = "") -> None:
        self.voice_button.setObjectName("recordingButton" if recording else "secondaryButton")
        self.voice_button.setIcon(make_icon("stop" if recording else "mic", theme.ERROR if recording else theme.CYAN, 20))
        self.voice_button.setToolTip("Stop recording and transcribe" if recording else "Start voice input")
        self.voice_button.style().unpolish(self.voice_button); self.voice_button.style().polish(self.voice_button)
        self.status.setText(label); self.status.setVisible(bool(label))

    def set_status(self, text: str, color: str = theme.TEXT_MUTED) -> None:
        self.status.setStyleSheet(f"background:transparent;color:{color};font-size:{theme.TYPE['small']}pt;")
        self.status.setText(text); self.status.setVisible(bool(text))
