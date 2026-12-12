"""工作台作品区的静态星图。按逻辑尺寸、屏幕像素比与主题缓存。"""

from random import Random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient,
)

from .theme import active_theme


def _tint(color, alpha):
    result = QColor(color)
    result.setAlpha(alpha)
    return result


def _bloom(p, x, y, r, color, alpha):
    radial = QRadialGradient(QPointF(x, y), r)
    radial.setColorAt(0, _tint(color, alpha))
    radial.setColorAt(1, _tint(color, 0))
    p.fillRect(QRectF(x - r, y - r, 2*r, 2*r), radial)


def _star(p, x, y, r, color, glow=True):
    if glow:
        _bloom(p, x, y, r * 3, color, 55)
    star = QPainterPath()
    star.moveTo(x, y - r)
    for sx, sy in ((1, -1), (1, 1), (-1, 1), (-1, -1)):
        star.quadTo(x + sx*r*.08, y + sy*r*.08,
                    x + sx*r*.78 if sx != sy else x, y if sx != sy else y + sy*r)
    p.fillPath(star, QColor(color))


def _draw(p, w, h, dark, free_space):
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    bounds = QRectF(0, 0, w, h)
    clip = QPainterPath()
    clip.addRoundedRect(bounds, 16, 16)
    p.setClipPath(clip)
    base = QLinearGradient(0, h, w, 0)
    colors = (("#202b54", "#131b38", "#1d2044", "#303360") if dark
              else ("#d8e5ff", "#f2f5ff", "#eeecff", "#dadcff"))
    for stop, color in zip((0, .43, .74, 1), colors):
        base.setColorAt(stop, QColor(color))
    p.fillRect(bounds, base)
    _bloom(p, w*.40, h*.92, h*1.45, "#476fe2", 65 if dark else 33)
    _bloom(p, w*.96, h*.14, h*.87, "#a470f9", 68 if dark else 48)
    rng = Random(701)
    p.setPen(Qt.PenStyle.NoPen)
    for _ in range(int(w*h / 580)):
        x, y = rng.random()*w, rng.random()*h
        radius = rng.uniform(.32, 1.12)
        alpha = rng.randrange(50, 183)
        if .40 < x/w < .85:
            alpha //= 3
        p.setBrush(_tint("#c3dcff" if dark else "#625bad", alpha))
        p.drawEllipse(QPointF(x, y), radius, radius)
    # 两条相位不同的波带，在右侧交会。中部的标题留出低对比阅读区。
    p.setBrush(Qt.BrushStyle.NoBrush)
    for band in range(2):
        ramp = QLinearGradient(w*.31, 0, w*1.03, 0)
        for stop, color, alpha in (
            (0, "#7aa7ff", 0), (.16, "#7aa7ff", 34), (.33, "#7895ff", 7), (.56, "#9180e9", 16),
            (.79, "#a68dff" if dark else "#886ae4", 68),
            (.91, "#ffcfb1" if dark else "#df8552", 110),
            (1, "#93dfff" if dark else "#6599e4", 75),
        ):
            ramp.setColorAt(stop, _tint(color, alpha))
        for i in range(22):
            t = i/21
            path = QPainterPath()
            path.moveTo(.31*w, h*(.83+.13*t))
            if band:
                path.cubicTo(.62*w, h*(1.45-.35*t), .85*w, h*(.55+.11*t), 1.06*w, h*(.23-.22*t))
            else:
                path.cubicTo(.65*w, h*(.63+.22*t), .84*w, h*(1.35-.39*t), 1.06*w, h*(-.23+.34*t))
            p.setPen(QPen(ramp, .7 if i else 1.4))
            p.drawPath(path)
    # 右上角的星座只占边缘，避免遮住正文。
    s = min(w*.14, h*.57, max(32, free_space*.82))
    p.save()
    p.setOpacity(min(1, max(.12, free_space/60)))
    origin = QPointF(w - s*1.12, h*.08)
    points = [origin + QPointF(s*u, s*v) for u,v in
              ((0, .13), (.28, .32), (.52, .17), (.78, .51), (.95, .40))]
    p.setPen(QPen(_tint("#d6d8ff" if dark else "#574da8", 92), .85))
    p.drawPolyline(points)
    for i, point in enumerate(points):
        _star(p, point.x(), point.y(), (3, 5, 3, 8, 3)[i],
              ("#ffe2bc" if dark else "#ba602e") if i == 3 else ("#dadcff" if dark else "#7464c9"))
    p.restore()
    p.setPen(QPen(_tint("#aabfff" if dark else "#948ac6", 50), 1))
    p.drawRoundedRect(bounds.adjusted(.5, .5, -.5, -.5), 16, 16)


def paint_sky(hero):
    ratio = hero.devicePixelRatioF()
    title = hero.preview_title
    # 长标题和放大字号优先，星座只占剩余的行尾空间。
    free_space = max(0, min(192, title.width() - title.fontMetrics().horizontalAdvance(title.text())))
    key = (hero.width(), hero.height(), ratio, active_theme(), free_space)
    if getattr(hero, "_sky_key", None) != key:
        image = QPixmap(hero.size() * ratio)
        image.setDevicePixelRatio(ratio)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            _draw(painter, hero.width(), hero.height(), active_theme() == "dark", free_space)
        finally:
            painter.end()
        hero._sky_key, hero._sky_image = key, image
    painter = QPainter(hero)
    painter.drawPixmap(0, 0, hero._sky_image)
    painter.end()


def section_icon(kind, color, size, ratio):
    """羽笔、星簇、书页和节拍线，共用 24 单位画布。"""
    image = QPixmap(round(size*ratio), round(size*ratio))
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size/24, size/24)
    p.setPen(QPen(QColor(color), 1.65, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if kind == 0:
        path = QPainterPath(QPointF(4, 20))
        path.cubicTo(5, 8, 12, 3, 21, 3)
        path.quadTo(21, 8, 18, 11)
        path.lineTo(13, 12)
        path.lineTo(16, 14)
        path.quadTo(12, 18, 6, 18)
        path.moveTo(3, 21)
        path.lineTo(13, 11)
        p.drawPath(path)
    elif kind == 1:
        for x, y, r in ((10, 13, 9), (19, 5, 4), (19, 19, 3)):
            _star(p, x, y, r, color, glow=False)
    elif kind == 2:
        for d in (-1, 1):
            path = QPainterPath(QPointF(12, 7))
            path.quadTo(12+d*4, 4, 12+d*10, 5)
            path.lineTo(12+d*10, 18)
            path.quadTo(12+d*4, 17, 12, 20)
            path.closeSubpath()
            p.drawPath(path)
    else:
        for i, r in enumerate((2, 6, 9, 4, 7, 2)):
            p.drawLine(2+4*i, 12-r, 2+4*i, 12+r)
    p.end()
    return image


def paint_horizon(sidebar):
    """在导航项下方的空位画远山和流星，折叠或空间不足时隐藏。"""
    if sidebar.is_compact() or not sidebar.buttons:
        return
    last = list(sidebar.buttons.values())[-1]
    space = sidebar.height() - last.mapTo(sidebar, last.rect().bottomLeft()).y() - 50
    if space < 140:
        return
    height = min(330, space)
    w = sidebar.width()
    p = QPainter(sidebar)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(0, sidebar.height() - height)
    p.scale(w/216, height/330)
    dark = active_theme() == "dark"
    sky = QLinearGradient(0, 0, 0, 330)
    for stop, color, alpha in (
        (0, "#5740bc", 0), (.56, "#6d6ae4", 58), (.78, "#f19886", 100), (1, "#404795", 40)
    ):
        sky.setColorAt(stop, _tint(color, alpha if dark else alpha//2))
    p.fillRect(QRectF(0, 0, 216, 330), sky)
    _bloom(p, 54, 218, 108, "#ffa36f", 94 if dark else 55)
    rng = Random(72)
    p.setPen(Qt.PenStyle.NoPen)
    for _ in range(93):
        x, y = rng.uniform(0, 216), rng.uniform(12, 219)
        p.setBrush(_tint("#dfedff" if dark else "#6254ab", rng.randint(38, 180)))
        r = rng.uniform(.35, 1.1)
        p.drawEllipse(QPointF(x, y), r, r)
    for x, y, r in ((117, 69, 4), (32, 113, 2.7), (161, 164, 3), (77, 188, 2)):
        _star(p, x, y, r, "#fff4df" if dark else "#5e54af")
    tail = QLinearGradient(62, 156, 200, 54)
    tail.setColorAt(0, QColor("#ffe4bf" if dark else "#b1492a"))
    tail.setColorAt(1, _tint("#aba3ff", 0))
    p.setPen(QPen(tail, 1.2))
    p.drawLine(QPointF(62, 156), QPointF(200, 54))
    _star(p, 62, 156, 7, "#ffdfac" if dark else "#b1492a")
    # 分层山脊与封面相呼应，下沿留给本地运行提示。
    for i, ridge in enumerate((
        [195, 211, 230, 220, 198, 184, 200, 171, 186, 160],
        [216, 204, 234, 241, 229, 209, 229, 212, 202, 190],
        [223, 239, 242, 258, 265, 248, 241, 228, 219, 215],
    )):
        path = QPainterPath(QPointF(0, 332))
        for x in range(216):
            j, f = divmod(x, 24)
            y = ridge[j] + (ridge[j+1]-ridge[j])*f/24
            path.lineTo(x, y+rng.uniform(-2, 2))
        path.lineTo(216, 332)
        path.closeSubpath()
        colors = ("#414674", "#242e55", "#101529") if dark else ("#d4d6f4", "#e3e6fc", "#f8f8ff")
        p.fillPath(path, QColor(colors[i]))
    p.end()
