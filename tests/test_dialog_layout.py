"""独立弹窗在窄窗、放大文字和长合成内容下保留正文及操作入口。"""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from adofai_publisher.level_organizer import OrganizePlan
from adofai_publisher.ui.batch_bind import BatchBindDialog
from adofai_publisher.ui.chart_analyzer import ChartAnalyzerDialog
from adofai_publisher.ui.collection_manager import CollectionManagerDialog
from adofai_publisher.ui.dialog_layout import DialogActionLayout
from adofai_publisher.ui.disk_organizer import DiskOrganizerDialog
from adofai_publisher.ui.download_center import DownloadTasksDialog
from adofai_publisher.ui.online_mod_dialog import OnlineModDialog
from adofai_publisher.ui.organize_history import OrganizeHistoryDialog
from adofai_publisher.ui.theme import apply_appearance
from adofai_publisher.ui.wrapped_label import WrappedLabel


def _dialogs():
    return [
        BatchBindDialog([{"key": "synthetic", "song": "合成谱面" * 30}]),
        DiskOrganizerDialog(OrganizePlan("C:/synthetic/levels")),
        OrganizeHistoryDialog([]),
        DownloadTasksDialog(),
        CollectionManagerDialog([("合成合集" * 30, 100)]),
        ChartAnalyzerDialog(),
        OnlineModDialog({"slug": "synthetic", "display_name": "合成模组" * 30},
                        {"description": "合成介绍\n" * 300}, [], None),
    ]


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("size", [(1280, 860), (960, 640)])
def test_dialog_actions_remain_inside_window(theme, scale, size):
    app = QApplication.instance() or QApplication([])
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    dialogs = _dialogs()
    try:
        for dialog in dialogs:
            dialog.resize(*size)
            dialog.show()
            for _ in range(5):
                app.processEvents()
            assert dialog.width() <= size[0], type(dialog).__name__
            assert dialog.height() <= size[1], type(dialog).__name__
            for layout in dialog.findChildren(DialogActionLayout):
                rectangles = []
                for index in range(layout.count()):
                    button = layout.itemAt(index).widget()
                    if button is None or not button.isVisible():
                        continue
                    top = button.mapTo(dialog, QPoint(0, 0))
                    rect = button.rect().translated(top)
                    assert dialog.rect().contains(rect), (type(dialog).__name__, button.text(), rect)
                    assert button.width() >= button.sizeHint().width()
                    assert not any(rect.intersects(other) for other in rectangles)
                    rectangles.append(rect)
            if hasattr(dialog, "body_scroll"):
                assert dialog.body_scroll.horizontalScrollBar().maximum() == 0
            dialog.close()
    finally:
        for dialog in dialogs:
            dialog.deleteLater()
        app.processEvents()
        apply_appearance({"theme": "dark", "text_scale": 100}, app)


def test_operation_wrap_returns_to_single_row_and_keeps_selection():
    app = QApplication.instance() or QApplication([])
    dialog = CollectionManagerDialog([("第一项", 1), ("末项", 2)])
    dialog.list.setCurrentRow(1)
    dialog.resize(320, 480)
    dialog.show()
    for _ in range(5):
        app.processEvents()
    positions = [button.y() for button in dialog.findChildren(QPushButton)]
    assert len(set(positions)) > 1
    dialog.resize(960, 640)
    for _ in range(5):
        app.processEvents()
    assert len({button.y() for button in dialog.findChildren(QPushButton)}) == 1
    assert dialog.list.currentRow() == 1
    dialog.close()
    dialog.deleteLater()


def test_long_resource_content_keeps_capacity_and_footer_visible():
    app = QApplication.instance() or QApplication([])
    dialog = OnlineModDialog({"slug": "synthetic"}, {}, [], None)
    dialog.resize(600, 480)
    dialog.show()
    for _ in range(5):
        app.processEvents()
    height = dialog.description.height()
    dialog.description.setPlainText("合成内容\n" * 1000)
    for _ in range(5):
        app.processEvents()
    assert dialog.description.height() == height
    assert dialog.description.verticalScrollBar().maximum() > 0
    dialog.description.verticalScrollBar().setValue(dialog.description.verticalScrollBar().maximum())
    assert dialog.install_button.isVisible()
    assert dialog.rect().contains(dialog.install_button.mapTo(dialog, QPoint(0, 0)))
    assert dialog.body_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    dialog.close()
    dialog.deleteLater()


def test_initial_dialog_size_fits_owner_and_font_change_reflows_results():
    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    owner.resize(600, 480)
    owner.show()
    dialog = ChartAnalyzerDialog(parent=owner)
    dialog.show()
    for _ in range(5):
        app.processEvents()
    assert dialog.width() <= owner.width()
    assert dialog.height() <= owner.height()
    # 同一窗口中改变字号，字段顺序和末项仍留在可滚动的正文里。
    apply_appearance({"theme": "light", "text_scale": 125}, app)
    for _ in range(5):
        app.processEvents()
    assert not dialog._result_paired
    assert dialog._result_grid.getItemPosition(dialog._result_grid.indexOf(dialog.values["events"])) == (12, 1, 1, 1)
    assert dialog.body_scroll.verticalScrollBar().maximum() > 0
    assert dialog.rect().contains(dialog.add_button.mapTo(dialog, QPoint(0, 0)))
    dialog.close()
    owner.close()
    dialog.deleteLater()
    owner.deleteLater()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


@pytest.mark.parametrize("kind", ["analyzer", "resource"])
def test_dialog_layout_becomes_idle_after_resize_and_font_change(kind, monkeypatch):
    """无用户动作时不持续排入零毫秒重排，防止弹窗空闲占用事件循环。"""
    app = QApplication.instance() or QApplication([])
    dialog = (ChartAnalyzerDialog() if kind == "analyzer" else
              OnlineModDialog({"slug": "synthetic"}, {}, [], None))
    controller = dialog._dialog_layout
    original = controller.update
    calls = []

    def counted_update():
        calls.append(True)
        original()

    monkeypatch.setattr(controller, "update", counted_update)
    try:
        dialog.resize(960, 640)
        dialog.show()
        for _ in range(20):
            app.processEvents()
        idle_count = len(calls)
        for _ in range(60):
            app.processEvents()
        assert len(calls) == idle_count
        assert not controller._pending

        apply_appearance({"theme": "light", "text_scale": 125}, app)
        dialog.resize(720, 560)
        for _ in range(20):
            app.processEvents()
        assert len(calls) > idle_count
        idle_count = len(calls)
        for _ in range(60):
            app.processEvents()
        assert len(calls) == idle_count
        assert not controller._pending
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
        apply_appearance({"theme": "dark", "text_scale": 100}, app)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_long_unbroken_names_and_paths_wrap_without_losing_footer(theme):
    app = QApplication.instance() or QApplication([])
    apply_appearance({"theme": theme, "text_scale": 125}, app)
    analyzer = ChartAnalyzerDialog()
    analyzer.values["song"].setText("EnglishSongWithoutSpaces" * 30)
    analyzer.path_label.setText("C:/synthetic/" + "DirectoryWithoutSpaces" * 30 + ".adofai")
    analyzer.status.setText("SyntheticParserErrorWithoutSpaces" * 20)
    resource = OnlineModDialog(
        {"slug": "ResourceSlugWithoutSpaces" * 30,
         "display_name": "ResourceTitleWithoutSpaces" * 30}, {}, [], None,
    )
    resource.compare_label.setText("SyntheticVersionWithoutSpaces" * 30)
    try:
        for dialog in (analyzer, resource):
            dialog.resize(960, 640)
            dialog.show()
            for _ in range(20):
                app.processEvents()
            labels = [label for label in dialog.findChildren(WrappedLabel)
                      if len(label.text()) > 100]
            assert labels
            for label in labels:
                # 核对真实排版行与控件分配高度，避免只断言setWordWrap标志。
                text_layout, height = label._text_layout(label.contentsRect().width())
                assert text_layout.lineCount() > 1
                assert label.height() >= height
                last = text_layout.lineAt(text_layout.lineCount() - 1)
                assert last.textStart() + last.textLength() == len(label.text())
                assert label.width() <= dialog.body_scroll.viewport().width()
            area = dialog.body_scroll
            assert area.horizontalScrollBar().maximum() == 0
            assert area.verticalScrollBar().maximum() > 0
            area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
            app.processEvents()
            footer = dialog.add_button if dialog is analyzer else dialog.install_button
            assert dialog.rect().contains(footer.rect().translated(footer.mapTo(dialog, QPoint(0, 0))))
    finally:
        for dialog in (analyzer, resource):
            dialog.close()
            dialog.deleteLater()
        app.processEvents()
        apply_appearance({"theme": "dark", "text_scale": 100}, app)
