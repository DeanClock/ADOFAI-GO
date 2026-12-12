"""工作台发布阶段的作品区及局部样式。独立预览沿用原有布局。"""

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QStyle,
    QStyleOptionButton, QVBoxLayout, QWidget,
)

from ..preflight import preflight_counts
from .design_tokens import METRICS, MONO_FAMILY, STUDIO
from .stellar_sky import paint_sky, section_icon
from .orbit_art import OrbitCover, install_feedback
from .theme import active_theme, text_scale


class CardViewport(QScrollArea):
    """按字号给卡片正文留出稳定空间，超量时只滚动正文。"""

    def __init__(self, name, height):
        super().__init__()
        self._height = height
        self.setAccessibleName(name)
        self.setObjectName("StudioViewport")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.verticalScrollBar().rangeChanged.connect(self._update_focus)
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.body = QVBoxLayout()
        self.body.setSpacing(METRICS.space_8)
        outer.addLayout(self.body)
        outer.addStretch(1)
        self.setWidget(content)
        self.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)

    def _update_focus(self, low, high):
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if high > low else Qt.FocusPolicy.NoFocus)

    def sizeHint(self):
        return QSize(120, round(self._height * text_scale() / 100))

    def minimumSizeHint(self):
        return self.sizeHint()


class SnippetButton(QPushButton):
    """长词条在按钮内换行，点击和键盘插入仍使用原始文本。"""

    _flags = Qt.AlignmentFlag.AlignCenter.value | Qt.TextFlag.TextWrapAnywhere.value

    def sizeHint(self):
        hint = super().sizeHint()
        # 给双列布局最窄时的分组名、内边距和滚动条留出空间。
        limit = 156
        if hint.width() <= limit:
            return hint
        metrics = self.fontMetrics()
        rect = metrics.boundingRect(0, 0, limit - 24, 10000, self._flags, self.text())
        return QSize(limit, max(hint.height(), rect.height() + 16))

    def paintEvent(self, event):
        if super().sizeHint().width() <= self.width():
            return super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        painter = QPainter(self)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        painter.setPen(option.palette.buttonText().color())
        painter.drawText(self.rect().adjusted(8, 4, -8, -4), self._flags, self.text())
        painter.end()


class TrackLabel(QLabel):
    """英文曲名、连续的谱面编号在没有空格时也可以换行。"""

    def __init__(self, text=""):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def _lines(self, width):
        layout = QTextLayout(self.text().replace("\n", "\u2028"), self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        y = 0
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(width, 1))
            line.setPosition(QPointF(0, y))
            y += line.height()
        layout.endLayout()
        return layout, int(y + .99)

    def heightForWidth(self, width):
        return self._lines(width)[1]

    def minimumSizeHint(self):
        return QSize(1, self.fontMetrics().height())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        self._lines(self.width())[0].draw(painter, QPointF())
        painter.end()


def _text(name):
    label = TrackLabel() if name in ("TrackTitle", "Song") else QLabel()
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def build_header(hero):
    hero.setObjectName("OrbitHeader")
    hero.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight, hero)
    hero.cover_image = OrbitCover()
    hero.columns.addWidget(hero.cover_image, 0, Qt.AlignmentFlag.AlignVCenter)
    info = QVBoxLayout()
    hero.columns.addLayout(info, 1)
    info.addStretch()
    hero.preview_title = _text("TrackTitle")
    hero.preview_title.setAccessibleName("投稿标题预览")
    hero.song = _text("Song")
    hero.stats = _text("Stats")
    for widget in (hero.preview_title, hero.song, hero.stats):
        info.addWidget(widget)
    info.addStretch()
    status = QHBoxLayout()
    hero.missing = _text("Missing")
    hero.fix_button = QPushButton("去处理")
    hero.fix_button.setObjectName("FixTrack")
    hero.fix_target = ""
    status.addWidget(hero.missing, 1)
    status.addWidget(hero.fix_button)
    info.addLayout(status)
    info.addStretch()


def configure_header(hero, width, narrow, pinned):
    margin = 28 if pinned else METRICS.space_16
    pad = METRICS.space_12 if narrow else METRICS.space_16
    hero.columns.setContentsMargins(margin, pad, margin, pad)
    hero.columns.setSpacing(METRICS.space_16 if narrow else METRICS.space_24)
    hero.columns.itemAt(1).layout().setSpacing(5 if narrow else 9)
    stacked = width < 530 * text_scale() / 100
    hero.columns.setDirection(
        QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
    )
    w = max(160, min(240 if narrow else 440, int((width - 56) * (.28 if narrow else .4))))
    hero.cover_image.setFixedSize(w, round(w * 9 / 16))


def update_track(hero, draft):
    level = draft.level
    hero.song.setText(level.song if level else "")
    hero.song.setVisible(bool(hero.song.text()))
    stats = []
    if level:
        if level.difficulty:
            stats.append(level.difficulty)
        if level.bpm:
            stats.append(f"{level.bpm} BPM")
        if level.duration_ms:
            stats.append(level.duration_text.zfill(5))
    hero.stats.setText("   ·   ".join(stats))
    hero.stats.setVisible(bool(stats))
    if not draft.feeling_rating:
        hero.tuf_values["feeling"].setText("待填写")


def show_check(hero, items):
    errors, warnings, _ = preflight_counts(items)
    target = next((item for state in ("error", "warn") for item in items
                   if item.state == state and item.target), None)
    hero.fix_target = target.target if target else ""
    hero.fix_button.setVisible(bool(target))
    if target:
        hero.fix_button.setText(target.action)
        hero.fix_button.setToolTip(target.detail)
        hero.fix_button.setAccessibleName(f"{target.action} · {target.title}")
    if errors:
        summary = f"{errors} 项必须处理"
    elif warnings:
        summary = f"{warnings} 项建议"
    else:
        summary = "已就绪，请核对预览"
    if target:
        field = {"performance:feeling": "体感难度", "performance:judgements": "判定次数",
                 "copy:tags": "投稿标签", "copy:title": "投稿标题", "copy:description": "简介"}
        summary += "   ·   " + field.get(target.target, target.title)
    hero.missing.setText(summary)
    hero.missing.setToolTip(target.detail if target else "")


def navigation_colors():
    t = STUDIO[active_theme()]
    return dict(surface=t.bar, text=t.ink, border=t.line, accent=t.accent,
                accent_soft=t.tint, faint=t.muted, border_soft=t.line)


def _titles(page, t):
    for i, card in enumerate((page.copy_card, page.snippet_card,
                              page.copy_preview.details, page.copy_preview.checklist)):
        icon = getattr(card, "_studio_icon", None)
        if icon is None:
            layout = card.layout()
            title = layout.takeAt(0).widget()
            row = QHBoxLayout()
            row.setSpacing(METRICS.space_8)
            icon = QLabel()
            icon.setAccessibleName("")
            card._studio_icon = icon
            row.addWidget(icon)
            row.addWidget(title, 1)
            layout.insertLayout(0, row)
        icon.setPixmap(section_icon(i, t.violet, round(21*text_scale()/100),
                                    card.devicePixelRatioF()))


def apply_style(page, enabled):
    if not enabled:
        if getattr(page, "_studio_style", None):
            for widget in (page.stack_inner, page.navigation_footer, page.step_header,
                           page.step_one, page.stack_scroll):
                widget.setStyleSheet("")
            page._studio_style = None
        return
    key = active_theme(), text_scale()
    if getattr(page, "_studio_style", None) == key:
        return
    page._studio_style = key
    t = STUDIO[active_theme()]
    scale = text_scale() / 100
    _titles(page, t)
    page.stack_inner.setStyleSheet(f"QWidget#WorkspaceBody {{background:{t.canvas};}}")
    page.stack_scroll.setStyleSheet(f"""
        QScrollBar:vertical {{background:{t.canvas};}}
        QScrollBar::handle:vertical {{background:{t.line};}}
        QScrollBar::handle:vertical:hover {{background:{t.violet};}}
    """)
    page.step_header.setStyleSheet(f"QFrame#StepHeader {{background:{t.bar}; border-bottom:1px solid {t.line};}}")
    page.step_one.setStyleSheet(f"""
        QWidget#StudioModes {{background:{t.bar};}}
        QLabel#Muted {{color:{t.muted};}}
        QPushButton {{background:{t.bar}; border-color:{t.line}; color:{t.muted};}}
        QPushButton#SegmentButton {{background:{t.field}; color:{t.muted}; border-color:{t.line};}}
        QPushButton#SegmentButton:checked {{background:{t.tint}; color:{t.violet}; border-color:{t.violet};}}
        QPushButton:hover, QPushButton:focus {{border-color:{t.violet}; color:{t.ink};}}
    """)
    primary = f"""
        QPushButton#PrimaryButton, QPushButton#FixTrack {{
            background:{t.accent}; color:{t.on_accent}; border:none; font-weight:700;
            border-radius:{METRICS.radius_control}px;}}
        QPushButton#PrimaryButton:hover, QPushButton#FixTrack:hover {{background:{t.hover};}}
        QPushButton#PrimaryButton:pressed, QPushButton#FixTrack:pressed {{background:{t.pressed};}}
        QPushButton#PrimaryButton:focus, QPushButton#FixTrack:focus {{border:2px solid {t.violet};}}
    """
    page.navigation_footer.setStyleSheet(primary + f"""
        QWidget#WorkspaceFooter {{background:{t.bar}; border-top:1px solid {t.line};}}
        QLabel#StatusText {{color:{t.muted};}}
    """)
    page.copy_preview.setStyleSheet(primary + f"""
        QLabel#TrackTitle {{color:{t.ink}; font-size:{round(18*scale)}pt; font-weight:700;}}
        QLabel#Song {{color:{t.muted};}}
        QLabel#Stats {{color:{t.ice}; font-family:{MONO_FAMILY}; font-weight:600;}}
        QLabel#Missing {{color:{t.ink}; font-weight:600;}}
        QPushButton#FixTrack {{padding:6px 16px;}}
    """)
    page.copy_preview.update()
    page.publish_stage.setStyleSheet(f"""
        QFrame#Card {{background:{t.surface}; border:1px solid {t.line}; border-radius:{METRICS.radius_card}px;}}
        QLabel#CardTitle {{color:{t.ink}; font-size:{round(13*scale)}pt; font-weight:600;}}
        QLabel#Muted, QLabel#Faint, QLabel#CardHint, QLabel#SnippetGroup {{color:{t.muted};}}
        QLabel#Value {{color:{t.ink}; font-weight:400;}}
        QFrame#Divider {{background:{t.line};}}
        QPushButton#SnippetCard, QPushButton#GhostButton, QPushButton#GenerateCopy, QComboBox {{
            background:{t.field}; color:{t.ink}; border-color:{t.line};}}
        QPushButton#GenerateCopy {{background:{t.tint}; color:{t.violet};}}
        QPushButton#SnippetCard:hover, QPushButton#SnippetCard:focus,
        QPushButton#GenerateCopy:hover, QPushButton#GenerateCopy:focus,
        QPushButton#GhostButton:hover, QPushButton#GhostButton:focus, QComboBox:focus {{
            border-color:{t.violet}; color:{t.violet}; background:{t.tint};}}
        QPushButton#SnippetCard:checked {{background:{t.tint}; color:{t.violet}; border-color:{t.violet};}}
        QLineEdit, QPlainTextEdit {{background:{t.field}; color:{t.ink}; border:1px solid {t.line};
            selection-background-color:{t.violet}; selection-color:{t.canvas};}}
        QLineEdit:focus, QPlainTextEdit:focus {{border-color:{t.violet};}}
    """)
    for k, label in page.copy_preview.tuf_values.items():
        if k in ("speed", "accuracy", "judgements"):
            label.setStyleSheet(f"color:{t.ice}; font-family:{MONO_FAMILY}; font-weight:500;")
        elif k in ("video", "bvid", "feeling"):
            label.setStyleSheet(f"color:{t.muted};")
    for widget in (page.title_input, page.desc_input, page.tags_input,
                   page.copy_preview.fix_button, page.publish_jump_button):
        install_feedback(widget, t.violet)
