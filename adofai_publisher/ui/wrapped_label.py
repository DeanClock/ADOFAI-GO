"""长曲名、标签和路径可在词内换行，不撑宽所在卡片。"""

from PySide6.QtCore import QEvent, QPointF, QSize, Qt
from PySide6.QtGui import QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QLabel, QSizePolicy


class WrappedLabel(QLabel):
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def _text_layout(self, width):
        layout = QTextLayout(self.text().replace("\n", "\u2028"), self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        height = 0
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        return layout, int(height + .99)

    def minimumSizeHint(self):
        return QSize(1, self.fontMetrics().height())

    def sizeHint(self):
        return QSize(180, self.heightForWidth(180))

    def heightForWidth(self, width):
        margins = self.contentsMargins()
        return self._text_layout(width - margins.left() - margins.right())[1] + margins.top() + margins.bottom()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_text_height()

    def setText(self, text):
        super().setText(text)
        self._sync_text_height()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange,
                            QEvent.Type.ContentsRectChange):
            self._sync_text_height()

    def _sync_text_height(self):
        # 网格对跨列文字的 heightForWidth 缓存可能使用分配前的宽度；
        # 以最终内容宽度同步下限，避免词内换行后的末行被裁切。
        required = self.heightForWidth(self.width())
        if self.minimumHeight() != required:
            self.setMinimumHeight(required)

    def paintEvent(self, event):
        # 标签边框与底色由样式绘制，文字在内容区域内按词内换行布局绘制。
        from PySide6.QtWidgets import QStyle, QStyleOption
        painter = QPainter(self)
        option = QStyleOption()
        option.initFrom(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)
        rect = self.contentsRect()
        painter.setPen(self.palette().windowText().color())
        self._text_layout(rect.width())[0].draw(painter, QPointF(rect.x(), rect.y()))
        painter.end()
