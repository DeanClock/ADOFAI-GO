"""本地沉浸选曲。与标准列表共享模型和选择，所有业务操作交给谱面库。"""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import Qt, QRectF, QRect, QSize, QEvent, QTimer, QVariantAnimation, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QLinearGradient, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListView, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate,
    QVBoxLayout, QWidget, QComboBox, QInputDialog, QDialog, QListWidget,
)

from .theme import role_font, tokens, text_scale, theme_bus
from .widgets import ChoiceCombo
from .selection_media import SelectionMedia
from .interactions import animations_enabled
from .motion import ART_MS


def rank_text(item):
    return str(item.level.difficulty or (item.entry or {}).get("band") or "未评级")


def backdrop(key):
    """没有曲绘时用稳定的几何星轨占位，不联网。"""
    t = tokens()
    pix = QPixmap(600, 420)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    hue = sum(map(ord, key)) % 120 + 190
    g = QLinearGradient(0, 0, 520, 420)
    g.setColorAt(0, QColor.fromHsv(hue, 158, 140))
    g.setColorAt(1, QColor(t.sidebar))
    p.fillRect(pix.rect(), g)
    p.translate(300, 184)
    p.rotate(-20)
    p.setPen(QPen(QColor(255, 255, 255, 90), 2))
    for i in range(4):
        p.drawEllipse(QRectF(-175-i*32, -50-i*19, 350+i*64, 100+i*38))
    p.setPen(Qt.NoPen)
    for x, y, r, color in [(-24, 2, 40, t.clay), (54, 5, 25, t.data)]:
        p.setBrush(QColor(color))
        p.drawEllipse(x-r, y-r, 2*r, 2*r)
    p.end()
    return pix


def button(text, callback, primary=False):
    b = QPushButton(text)
    b.setObjectName("PrimaryButton" if primary else "GhostButton")
    b.clicked.connect(callback)
    return b


def artwork(painter, box, image, radius):
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(box), radius, radius)
    painter.save()
    painter.setClipPath(clip)
    src = QRectF(image.rect())
    x = min(src.width(), src.height() * box.width() / max(1, box.height()))
    y = min(src.height(), src.width() * box.height() / max(1, box.width()))
    painter.drawPixmap(QRectF(box), image, QRectF((src.width()-x)/2, (src.height()-y)*0.30, x, y))
    painter.restore()


class Feature(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setMinimumHeight(104)
        self.current = self.previous = None
        self.fade = QVariantAnimation(self)
        self.fade.setDuration(ART_MS)
        self.fade.setStartValue(0.0)
        self.fade.setEndValue(1.0)
        self.fade.valueChanged.connect(self.update_frame)
        self.fade.finished.connect(self.finish)

    def update_frame(self, _):
        if not animations_enabled():
            self.finish()
        self.update()

    def finish(self):
        self.fade.stop()
        self.previous = None
        self.update()

    def set_image(self, image):
        self.fade.stop()
        self.previous, self.current = self.current, image
        if self.previous and self.isVisible() and animations_enabled():
            self.fade.start()
        else:
            self.finish()
        self.update()

    def paintEvent(self, event):
        item = self.owner.item()
        if not item or not self.current:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        rect = self.rect()
        if self.previous:
            self.draw_art(p, rect, self.previous)
            p.setOpacity(self.fade.currentValue())
        self.draw_art(p, rect, self.current)
        p.setOpacity(1)
        fade = QLinearGradient(0, 0, 0, self.height())
        fade.setColorAt(0, QColor(7, 11, 30, 0))
        fade.setColorAt(.37, QColor(7, 11, 30, 10))
        fade.setColorAt(1, QColor(7, 11, 30, 238))
        p.setPen(Qt.NoPen)
        p.setBrush(fade)
        p.drawRoundedRect(rect, 13, 13)
        title = item.level.song or "未命名谱面"
        subtitle = item.level.artist or "未知曲师"
        p.setPen(QColor("white"))
        p.setFont(role_font("card_title" if self.height()<210 else "page_title", True))
        width = rect.width() - 36
        h = p.fontMetrics().height()
        p.drawText(QRect(18, self.height()-h-39, width, h+2), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.ElideRight, width))
        p.setPen(QColor("#D7DDF7"))
        p.setFont(role_font("small"))
        p.drawText(QRect(18, self.height()-35, width, 25), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(subtitle, Qt.ElideRight, width))
        p.end()


    def draw_art(self, painter, rect, pixmap):
        # 宽高比差异大时用低分辨率柔化底图填满边缘，保留原画构图。
        if pixmap.width() * rect.height() > 1.5 * rect.width() * pixmap.height():
            artwork(painter, rect, pixmap.scaled(18, 12, Qt.IgnoreAspectRatio, Qt.SmoothTransformation), 13)
            height = round(rect.width() * pixmap.height() / pixmap.width())
            rect = QRect(0, max(0, (rect.height()-height)//3), rect.width(), height)
        artwork(painter, rect, pixmap, 13)


class TrackRow(QStyledItemDelegate):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def sizeHint(self, option, index):
        return QSize(100, round(73 * text_scale()/100))

    def paint(self, p, option, index):
        item = self.owner.page.local_model.item_at(index.row())
        if item is None:
            return
        title = item.level.song or "未命名谱面"
        rank = rank_text(item)
        bpm = item.level.bpm or "—"
        duration = item.level.duration_text if item.level.duration_ms else "—"
        t = tokens()
        rect = option.rect.adjusted(1, 3, -2, -3)
        selected = option.state & QStyle.State_Selected
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setBrush(QColor(t.selection_soft if selected else t.surface_hover
                          if option.state & QStyle.State_MouseOver else t.surface))
        p.setPen(QPen(QColor(t.selection if selected else t.line), 1.6 if selected else 1))
        p.drawRoundedRect(rect, 11, 11)
        y = rect.center().y()
        side = rect.height()-18
        artwork(p, QRect(rect.left()+12, y-side//2, side, side), self.owner.thumbnail(item), 8)
        x = rect.left()+side+24
        end = rect.right()-112
        p.setFont(role_font("body", True))
        p.setPen(QColor(t.ink))
        p.drawText(QRect(x, rect.top()+5, end-x, rect.height()//2), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.ElideRight, max(1,end-x)))
        p.setFont(role_font("small"))
        p.setPen(QColor(t.ink_muted))
        meta = f"{item.level.artist or '未知曲师'}   ·   {bpm} BPM   ·   {duration}"
        p.drawText(QRect(x,y,end-x,rect.height()//2-3), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(meta,Qt.ElideRight,max(1,end-x)))
        p.setPen(QColor(t.data))
        p.setFont(role_font("body",True))
        p.drawText(QRect(rect.right()-112,y-18,60,36),Qt.AlignCenter,rank)
        p.setFont(role_font("card_title",True))
        p.setPen(QColor(t.clay if (item.entry or {}).get("starred") else t.ink_faint))
        p.drawText(QRect(rect.right()-46,y-18,40,36),Qt.AlignCenter,"★" if (item.entry or {}).get("starred") else "☆")
        p.restore()


class ImmersiveSelector(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.images = OrderedDict()
        self.placeholder = {}
        self.media = SelectionMedia(self)
        self.media.loaded.connect(self._loaded)
        self.active_key = None
        self.outer = QBoxLayout(QBoxLayout.LeftToRight, self)
        self.outer.setContentsMargins(0,0,0,0)
        self.outer.setSpacing(16)
        self.hero = QFrame()
        self.hero.setObjectName("StatCard")
        self.pane = QBoxLayout(QBoxLayout.TopToBottom,self.hero)
        self.pane.setContentsMargins(14,14,14,14)
        self.pane.setSpacing(14)
        self.art = Feature(self)
        self.pane.addWidget(self.art,1)
        info = QVBoxLayout()
        info.setSpacing(9)
        self.credit = QLabel()
        self.credit.setObjectName("Muted")
        self.credit.setAlignment(Qt.AlignCenter)
        info.addWidget(self.credit)
        specs = QHBoxLayout()
        self.stats = []
        for tag in ["难度","BPM","时长","物量"]:
            cell = QVBoxLayout()
            cell.setSpacing(1)
            value = QLabel()
            self.stats.append(value)
            value.setAlignment(Qt.AlignCenter)
            label = QLabel(tag)
            label.setObjectName("Faint")
            label.setAlignment(Qt.AlignCenter)
            cell.addWidget(value)
            cell.addWidget(label)
            specs.addLayout(cell,1)
        info.addLayout(specs)
        from .preview_audio import AudioPreview
        self.audio = AudioPreview()
        info.addWidget(self.audio)
        tools = QHBoxLayout()
        self.details = button("详情", self._detail)
        self.note = button("备注", self._note)
        self.history = button("投稿记录", self._history)
        for b in (self.details, self.note, self.history):
            tools.addWidget(b)
        info.addLayout(tools)
        row = QHBoxLayout()
        self.game = button("在游戏中打开", self._game, True)
        self.publish = button("去投稿", page.local_publish_action.trigger)
        row.addWidget(self.game, 2)
        row.addWidget(self.publish)
        info.addLayout(row)
        self.pane.addLayout(info)
        self.outer.addWidget(self.hero, 9)
        right = QVBoxLayout()
        right.setSpacing(8)
        line = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索曲名、曲师或难度")
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(page.local_search.setText)
        line.addWidget(self.query, 1)
        self.star = button("仅星标", self._filter_stars)
        self.star.setObjectName("SegmentButton")
        self.star.setCheckable(True)
        line.addWidget(self.star)
        self.pick = button("随机抽谱", self._pick)
        line.addWidget(self.pick)
        right.addLayout(line)
        meta = QHBoxLayout()
        self.count = QLabel()
        self.count.setObjectName("Muted")
        meta.addWidget(self.count)
        self.folders = ChoiceCombo()
        self.folders.setMinimumContentsLength(5)
        self.folders.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.folders.setAccessibleName("个人谱面筛选")
        self.folders.activated.connect(page.personal_filter.setCurrentIndex)
        meta.addWidget(self.folders, 1)
        self.order = ChoiceCombo()
        self.order.addItems(["最近更新", "名称排序", "难度排序"])
        self.order.setPlaceholderText("打开时间")
        self.order.activated.connect(page.local_sort_combo.setCurrentIndex)
        meta.addWidget(self.order)
        self.direction = button("↓", page._toggle_local_order)
        self.direction.setAccessibleName("切换排序方向")
        meta.addWidget(self.direction)
        right.addLayout(meta)
        self.rows = QListView()
        self.rows.setAccessibleName("沉浸选曲列表")
        self.rows.setObjectName("ChartList")
        self.rows.setMouseTracking(True)
        self.rows.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.setItemDelegate(TrackRow(self))
        self.rows.setUniformItemSizes(True)
        self.rows.setMinimumHeight(66)
        self.rows.setModel(page.local_model)
        self.rows.setSelectionModel(page.local_list.selectionModel())
        self.rows.selectionModel().currentChanged.connect(self.select)
        self.rows.activated.connect(self._detail)
        self.rows.viewport().installEventFilter(self)
        self.rows.installEventFilter(self)
        self.rows.setToolTip("点击右侧星标或按空格收藏，按 Enter 查看详情")
        right.addWidget(self.rows, 1)
        self.empty = button("没有匹配的谱面，重置筛选", page.local_empty_action.click)
        right.addWidget(self.empty, 1)
        self.outer.addLayout(right, 11)
        theme_bus().changed.connect(self._appearance)

    def item(self):
        return self.page.local_model.item_at(self.rows.currentIndex().row())

    def _pick(self):
        self.page._pick_random()
        self.rows.scrollTo(self.rows.currentIndex(), QAbstractItemView.PositionAtCenter)
        self.rows.setFocus()

    def _filter_stars(self, checked):
        self.page.personal_filter.setCurrentIndex(1 if checked else 0)

    def _detail(self, *_):
        if self.item():
            self.audio.stop()
            self.page._emit_detail(self.item())

    def _game(self):
        self.audio.stop()
        self.page.local_game_action.trigger()

    def _note(self):
        item = self.item()
        if not item:
            return
        entry = item.entry
        value, accepted = QInputDialog.getMultiLineText(
            self, "个人备注", "仅保存在本地谱面库，清空可移除备注", entry.get("personal_note", ""))
        if accepted:
            self.page.personalRequested.emit([entry["key"]], "note", value)

    def _history(self):
        item = self.item()
        if not item:
            return
        records = self.page.records_for(item.level.tuf_id)
        dialog = QDialog(self)
        dialog.setWindowTitle("投稿记录")
        dialog.resize(540, 360)
        layout = QVBoxLayout(dialog)
        rows = QListWidget()
        layout.addWidget(rows)
        for record in records:
            rows.addItem(" · ".join(str(record.get(k) or "") for k in ("created_at","title","bvid")))
        if not records:
            rows.addItem("暂无关联投稿记录")
        layout.addWidget(button("关闭", dialog.accept))
        dialog.exec()
        dialog.deleteLater()

    def eventFilter(self, obj, event):
        if obj is self.rows and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space:
            if not event.isAutoRepeat():
                self._star(self.item())
            return True
        if (event.type() == QEvent.MouseButtonRelease and obj is self.rows.viewport()
                and event.button() == Qt.LeftButton):
            pos = event.position().toPoint()
            index = self.rows.indexAt(pos)
            if index.isValid() and pos.x() >= self.rows.viewport().width() - 48:
                QTimer.singleShot(0, self, lambda item=self.page.local_model.item_at(index.row()): self._star(item))
        return False

    def _star(self, item):
        if item and item.entry and item.entry.get("key"):
            action = "unstar" if item.entry.get("starred") else "star"
            self.page.personalRequested.emit([item.entry["key"]], action, "")

    def _appearance(self, *_):
        self.placeholder.clear()
        self.rows.doItemsLayout()
        self._layout()
        self.select()

    def _layout(self):
        compact = self.width() < max(900, 7 * text_scale()) or self.height() < 530
        self.outer.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self.pane.setDirection(QBoxLayout.LeftToRight if compact else QBoxLayout.TopToBottom)
        self.outer.setStretch(0, 0 if compact else 9)
        self.outer.setSpacing(8 if compact else 16)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        self.media.cancel()
        self.art.finish()
        self.audio.stop()
        self.active_key = None
        super().hideEvent(event)

    def refresh(self):
        if not self.isVisible():
            return
        page = self.page
        with QSignalBlocker(self.query):
            if self.query.text() != page.local_search.text():
                self.query.setText(page.local_search.text())
        self.star.setChecked(page.personal_filter.currentData() == "starred")
        if self.folders.model() is not page.personal_filter.model():
            self.folders.setModel(page.personal_filter.model())
        self.folders.setCurrentIndex(page.personal_filter.currentIndex())
        self.folders.setToolTip(self.folders.currentText())
        self.order.setEnabled(page.local_sort_combo.isEnabled())
        self.order.setCurrentIndex(page.local_sort_combo.currentIndex())
        self.direction.setEnabled(self.order.isEnabled())
        self.direction.setText(page.local_order_button.text()[0])
        count = page.local_model.rowCount()
        self.count.setText(f"{count} 首")
        self.pick.setEnabled(bool(count))
        self.rows.setVisible(bool(count))
        self.empty.setVisible(not count)
        self.empty.setText("没有匹配的谱面，重置筛选" if page._local_entries else "导入本地目录")
        self.hero.setVisible(bool(count))
        if count and not self.rows.currentIndex().isValid():
            self.rows.setCurrentIndex(page.local_model.index(0, 0))
        self.select()

    def invalidate_art(self):
        self.media.cancel()
        self.active_key = None
        self.images.clear()

    def thumbnail(self, item):
        key = self.page._item_key(item)
        if key in self.images:
            self.images.move_to_end(key)
            return self.images[key]
        if item.level.tuf_id and "online" in self.page.enabled_modules:
            image = self.page.thumbnail_loader.pixmap(item.level.tuf_id)
            if image and not image.isNull():
                return image
        seed = sum(map(ord, key)) % 6
        if seed not in self.placeholder:
            self.placeholder[seed] = backdrop(chr(24 * seed))
        return self.placeholder[seed]

    def select(self, *_):
        if not self.isVisible():
            return
        item = self.item()
        if not item:
            self.media.cancel()
            self.audio.stop()
            self.active_key = None
            return
        level = item.level
        artist = level.artist or "未知曲师"
        charter = level.charter or "未知谱师"
        credits = f"曲师  {artist}    ·    谱师  {charter}"
        self.credit.setToolTip(credits)
        self.credit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.credit.setTextFormat(Qt.PlainText)
        self.credit.setText(self.credit.fontMetrics().elidedText(credits, Qt.ElideRight, max(200,self.credit.width())))
        self.art.setToolTip(level.song or "未命名谱面")
        self.note.setToolTip("查看或编辑个人备注" if (item.entry or {}).get("personal_note") else "添加个人备注")
        for label, value in zip(self.stats, (rank_text(item), level.bpm or "—",
                                            level.duration_text if level.duration_ms else "—",
                                            level.tilecount or "—")):
            label.setTextFormat(Qt.PlainText)
            label.setStyleSheet(f"color: {tokens().data}; font-weight: 700")
            label.setToolTip(str(value))
            label.setText(label.fontMetrics().elidedText(str(value), Qt.ElideRight, 85))
        self.game.setEnabled(self.page.local_game_action.isEnabled())
        self.publish.setVisible(self.page.local_publish_action.isVisible())
        self.publish.setEnabled(self.page.local_publish_action.isEnabled())
        self.history.setVisible(self.page.local_publish_action.isVisible())
        entry = item.entry or {}
        key = (self.page._item_key(item), entry.get("path"), entry.get("variant"), entry.get("updated_at"))
        if key != self.active_key:
            self.active_key = key
            self.audio.set_track(None)
            self.art.set_image(self.thumbnail(item))
            self.media.request(item.local_path)

    def _loaded(self, media):
        if not self.active_key or not self.isVisible():
            return
        image, audio, start, length = media
        key = self.active_key[0]
        if not image.isNull():
            pixmap = QPixmap.fromImage(image)
            self.images[key] = pixmap.scaled(144, 144, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.images.move_to_end(key)
            if len(self.images) > 64:
                self.images.popitem(last=False)
            self.art.set_image(pixmap)
            self.rows.viewport().update()
        elif self.images.pop(key, None) is not None:
            self.art.set_image(self.thumbnail(self.item()))
            self.rows.viewport().update()
        self.audio.set_track(audio, start, length)
