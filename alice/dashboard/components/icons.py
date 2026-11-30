"""Tiny vector icon set drawn with QPainter (no image assets, crisp at any DPI)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def make_icon(name: str, color: str = "#8B9AB4", size: int = 22) -> QIcon:
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(scale, scale)
    pen = QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen); p.setBrush(Qt.NoBrush)
    s = float(size)
    m = s * 0.2
    r = QRectF(m, m, s - 2 * m, s - 2 * m)
    if name == "chat":
        path = QPainterPath()
        path.addRoundedRect(QRectF(m, m, r.width(), r.height() * 0.78), 4, 4)
        path.moveTo(s * 0.34, s * 0.62); path.lineTo(s * 0.28, s * 0.82); path.lineTo(s * 0.5, s * 0.64)
        p.drawPath(path)
    elif name == "computer":
        p.drawRoundedRect(QRectF(m, m, r.width(), r.height() * 0.68), 3, 3)
        p.drawLine(QPointF(s * 0.35, s * 0.8), QPointF(s * 0.65, s * 0.8))
        p.drawLine(QPointF(s * 0.5, s * 0.68), QPointF(s * 0.5, s * 0.8))
    elif name == "system":
        pts = [(0.15, 0.6), (0.33, 0.6), (0.43, 0.3), (0.57, 0.78), (0.67, 0.5), (0.85, 0.5)]
        path = QPainterPath(QPointF(s * pts[0][0], s * pts[0][1]))
        for x, y in pts[1:]:
            path.lineTo(s * x, s * y)
        p.drawPath(path)
    elif name == "settings":
        c = QPointF(s / 2, s / 2)
        p.drawEllipse(c, s * 0.14, s * 0.14)
        for i in range(8):
            a = math.radians(i * 45)
            p.drawLine(QPointF(c.x() + math.cos(a) * s * 0.26, c.y() + math.sin(a) * s * 0.26),
                       QPointF(c.x() + math.cos(a) * s * 0.36, c.y() + math.sin(a) * s * 0.36))
        p.drawEllipse(c, s * 0.26, s * 0.26)
    elif name == "mic":
        p.drawRoundedRect(QRectF(s * 0.38, s * 0.16, s * 0.24, s * 0.4), s * 0.12, s * 0.12)
        path = QPainterPath(); path.moveTo(s * 0.26, s * 0.46)
        path.arcTo(QRectF(s * 0.26, s * 0.28, s * 0.48, s * 0.4), 180, 180)
        p.drawPath(path)
        p.drawLine(QPointF(s / 2, s * 0.68), QPointF(s / 2, s * 0.84))
    elif name == "send":
        path = QPainterPath(QPointF(s * 0.18, s * 0.5)); path.lineTo(s * 0.82, s * 0.2)
        path.lineTo(s * 0.62, s * 0.82); path.lineTo(s * 0.48, s * 0.56); path.closeSubpath()
        p.drawPath(path)
    elif name == "stop":
        p.setBrush(QColor(color)); p.drawRoundedRect(QRectF(s * 0.28, s * 0.28, s * 0.44, s * 0.44), 3, 3)
    elif name == "alice":
        # ALICE brand mark: midnight rounded square, cyan rings and an A glyph.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0C1632"))
        p.drawRoundedRect(QRectF(s * 0.04, s * 0.04, s * 0.92, s * 0.92), s * 0.25, s * 0.25)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#30B7E8"), max(1.2, s * 0.045), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawEllipse(QRectF(s * 0.16, s * 0.16, s * 0.68, s * 0.68))
        p.setPen(QPen(QColor("#60B2FF"), max(1.0, s * 0.035), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawEllipse(QRectF(s * 0.25, s * 0.25, s * 0.50, s * 0.50))
        path = QPainterPath(QPointF(s * 0.28, s * 0.74))
        path.lineTo(QPointF(s * 0.50, s * 0.25))
        path.lineTo(QPointF(s * 0.72, s * 0.74))
        p.setPen(QPen(QColor("#E8F6FF"), max(2.0, s * 0.085), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#48DCFF"))
        p.drawRoundedRect(QRectF(s * 0.34, s * 0.49, s * 0.32, s * 0.085), s * 0.04, s * 0.04)
        p.drawEllipse(QRectF(s * 0.455, s * 0.34, s * 0.09, s * 0.09))
    elif name == "orb":
        c = QPointF(s / 2, s / 2)
        p.drawEllipse(c, s * 0.3, s * 0.3); p.drawEllipse(c, s * 0.12, s * 0.12)
    elif name == "chevron_left":
        path = QPainterPath(QPointF(s * 0.6, s * 0.25)); path.lineTo(s * 0.4, s * 0.5); path.lineTo(s * 0.6, s * 0.75)
        p.drawPath(path)
    elif name == "chevron_right":
        path = QPainterPath(QPointF(s * 0.4, s * 0.25)); path.lineTo(s * 0.6, s * 0.5); path.lineTo(s * 0.4, s * 0.75)
        p.drawPath(path)
    p.end()
    return QIcon(pm)
