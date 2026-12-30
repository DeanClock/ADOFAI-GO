import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QStyle, QStyleOptionViewItem

from adofai_publisher.ui.scan_report import ScanReportDialog
from adofai_publisher.ui.theme import apply_appearance, palette


def _app():
    return QApplication.instance() or QApplication([])


def _issue(path, kind, reason, retryable):
    return {"path": path, "kind": kind, "reason": reason, "retryable": retryable}


def _payload(**overrides):
    payload = {
        "count": 9,
        "created": 3,
        "updated": 2,
        "skipped": 1,
        "failed": 2,
        "scan_errors": [],
        "extracted": 1,
        "extract_errors": [],
        "directory": r"C:\Synthetic\Library",
        "extract_archives": True,
        "issues": [
            _issue(r"C:\Synthetic\Library\a.adofai", "解析失败", "谱面 JSON 不完整", True),
            _issue(r"C:\Synthetic\Library\pack.zip", "跳过", "未包含谱面文件", False),
            _issue(r"C:\Synthetic\Library\broken.zip", "自动解压失败", "压缩包已损坏", True),
            _issue(r"C:\Synthetic\Library\denied", "扫描目录失败", "拒绝访问", False),
        ],
    }
    payload.update(overrides)
    return payload


def _many_issues(count=240):
    issues = []
    for index in range(count):
        if index % 3 == 1:
            kind = "跳过" if index % 2 else "扫描目录失败"
            retryable = False
        else:
            kind = "解析失败"
            retryable = True
        reason = "合成原因" * (25 if index % 29 == 0 else 3)
        path = rf"C:\Synthetic\Library\entry_{index:03d}\chart.adofai"
        issues.append(_issue(path, kind, reason, retryable))
    return issues


def _dispose(app, *dialogs):
    for dialog in dialogs:
        dialog.close()
        dialog.deleteLater()
    app.processEvents()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_checkmark_stays_visible_on_highlighted_and_plain_rows(theme):
    app = _app()
    apply_appearance({"theme": theme, "text_scale": 125}, app)
    dialog = ScanReportDialog(_payload())
    try:
        dialog.show()
        app.processEvents()
        table = dialog.table
        index = table.model().index(0, 0)
        opt = QStyleOptionViewItem()
        opt.initFrom(table)
        opt.widget = table
        opt.rect = table.visualRect(index)
        table.itemDelegateForIndex(index).initStyleOption(opt, index)
        box = table.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, opt, table)
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=box.center())
        assert table.item(0, 0).checkState() == Qt.Checked
        for row in (0, 1):
            table.setCurrentCell(row, 1)
            app.processEvents()
            image = table.viewport().grab(box.adjusted(2, 2, -2, -2)).toImage()
            tones = [image.pixelColor(x, y).lightness()
                     for x in range(image.width()) for y in range(image.height())]
            assert max(tones) - min(tones) > 130
        table.setCurrentCell(0, 0)
        QTest.keyClick(table, Qt.Key_Space)
        assert table.item(0, 0).checkState() == Qt.Unchecked
    finally:
        _dispose(app, dialog)


def test_counts_and_issue_rows_only_allow_checked_retryable_paths():
    app = _app()
    payload = _payload()
    dialog = ScanReportDialog(payload)
    retried = []
    dialog.retryRequested.connect(retried.append)
    try:
        assert dialog.title_label.text() == "导入报告"
        assert dialog.retained_label.isHidden()
        labels = [dialog.count_labels[key].text() for key in
                  ("created", "updated", "skipped", "failed", "extracted")]
        assert labels == ["3", "2", "1", "2", "1"]
        assert dialog.extract_label.text() == "解压"
        assert dialog.table.rowCount() == len(payload["issues"])

        for row, issue in enumerate(payload["issues"]):
            assert dialog.table.item(row, 1).text() == issue["path"]
            assert dialog.table.item(row, 2).text() == issue["kind"]
            assert dialog.table.item(row, 3).text() == issue["reason"]
            check = dialog.table.item(row, 0)
            assert check.checkState() == Qt.CheckState.Unchecked
            if issue["retryable"]:
                assert check.flags() & Qt.ItemFlag.ItemIsUserCheckable
                assert dialog.table.item(row, 4).text() == "可重试"
            else:
                assert not check.flags() & Qt.ItemFlag.ItemIsUserCheckable
                assert dialog.table.item(row, 4).text() == "不可重试"

        assert not dialog.retry_button.isEnabled()
        dialog.table.item(2, 0).setCheckState(Qt.CheckState.Checked)
        dialog.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        assert dialog.retry_button.isEnabled()
        dialog.retry_button.click()

        assert retried == [[
            r"C:\Synthetic\Library\a.adofai",
            r"C:\Synthetic\Library\broken.zip",
        ]]
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        _dispose(app, dialog)


def test_retry_report_marks_current_counts_and_keeps_retained_issues_in_table():
    app = _app()
    payload = _payload(
        retry_count=2,
        retained_count=2,
        created=1,
        updated=1,
        skipped=0,
        failed=1,
        extracted=1,
        issues=[
            _issue(r"C:\Synthetic\Library\a.adofai", "解析失败", "本次重试仍失败", True),
            _issue(r"C:\Synthetic\Library\pack.zip", "跳过", "上轮保留的跳过项", False),
            _issue(r"C:\Synthetic\Library\denied", "扫描目录失败", "上轮保留的失败项", False),
        ],
    )
    dialog = ScanReportDialog(payload)
    try:
        assert dialog.title_label.text() == "本次重试报告"
        assert "本次重试" in dialog.hint.text()
        assert "仅统计本次" in dialog.hint.text()
        assert "2" in dialog.hint.text()
        assert not dialog.retained_label.isHidden()
        assert "保留" in dialog.retained_label.text()
        assert "2" in dialog.retained_label.text()
        assert dialog.table.rowCount() == 3
        assert [dialog.table.item(row, 1).text() for row in range(3)] == [
            issue["path"] for issue in payload["issues"]
        ]
        assert [dialog.count_labels[key].text() for key in
                ("created", "updated", "skipped", "failed", "extracted")] == [
            "1", "1", "0", "1", "1",
        ]
    finally:
        _dispose(app, dialog)


def test_skipped_items_and_disabled_extraction_are_not_retryable():
    app = _app()
    skipped = _issue(r"C:\Synthetic\pack.zip", "跳过", "没有谱面内容", True)
    dialog = ScanReportDialog(_payload(
        extract_archives=False,
        extracted=0,
        issues=[skipped],
    ))
    retried = []
    dialog.retryRequested.connect(retried.append)
    try:
        check = dialog.table.item(0, 0)
        assert "未开启" in dialog.extract_label.text()
        assert dialog.count_labels["extracted"].text() == "0"
        assert not check.flags() & Qt.ItemFlag.ItemIsUserCheckable
        check.setCheckState(Qt.CheckState.Checked)
        assert not dialog.retry_button.isEnabled()
        dialog.retry_button.click()
        assert retried == []
    finally:
        _dispose(app, dialog)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_status_colors_follow_theme(theme):
    app = _app()
    apply_appearance({"theme": theme, "text_scale": 100}, app)
    dialog = ScanReportDialog(_payload())
    try:
        expected = palette(theme)
        retryable = dialog.table.item(0, 4).foreground().color().name()
        skipped = dialog.table.item(1, 4).foreground().color().name()
        non_retryable = dialog.table.item(3, 4).foreground().color().name()
        assert retryable == QColor(expected["danger"]).name()
        assert skipped == QColor(expected["faint"]).name()
        assert non_retryable == QColor(expected["muted"]).name()

        other = "light" if theme == "dark" else "dark"
        apply_appearance({"theme": other, "text_scale": 100}, app)
        for _ in range(4):
            app.processEvents()
        refreshed = palette(other)
        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            refreshed["danger"]).name()
        assert dialog.table.item(1, 4).foreground().color().name() == QColor(
            refreshed["faint"]).name()
    finally:
        _dispose(app, dialog)


def test_locate_uses_current_row_and_empty_report_disables_actions():
    app = _app()
    dialog = ScanReportDialog(_payload())
    located = []
    dialog.locateRequested.connect(located.append)
    try:
        dialog.show()
        for _ in range(5):
            app.processEvents()
        assert dialog.locate_button.isEnabled()
        dialog.locate_button.click()
        assert located == [r"C:\Synthetic\Library\a.adofai"]

        dialog.table.setCurrentCell(1, 1)
        for _ in range(3):
            app.processEvents()
        assert dialog.locate_button.isEnabled()
        dialog.locate_button.click()
        assert located[-1] == r"C:\Synthetic\Library\pack.zip"
        assert dialog.isVisible()
        assert dialog.result() != QDialog.DialogCode.Accepted

        dialog.close_button.click()
        assert dialog.result() == QDialog.DialogCode.Rejected
    finally:
        _dispose(app, dialog)

    empty = ScanReportDialog(_payload(issues=[], failed=0, skipped=0))
    located.clear()
    empty.locateRequested.connect(located.append)
    try:
        empty.resize(480, 430)
        empty.show()
        for _ in range(5):
            app.processEvents()
        assert empty.table.rowCount() == 0
        assert empty.table.isHidden()
        assert not empty.empty_label.isHidden()
        assert not empty.locate_button.isEnabled()
        assert not empty.retry_button.isEnabled()
        empty.locate_button.click()
        assert located == []
    finally:
        _dispose(app, empty)


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("size", [(960, 640), (420, 560)])
def test_large_list_scrolls_with_responsive_cards_and_visible_actions(theme, scale, size):
    app = _app()
    issues = _many_issues()

    apply_appearance({"theme": theme, "text_scale": scale}, app)
    dialog = ScanReportDialog(_payload(issues=issues, extract_archives=False, extracted=0))
    located = []
    dialog.locateRequested.connect(located.append)
    try:
        dialog.resize(*size)
        dialog.show()
        for _ in range(8):
            app.processEvents()

        assert dialog.width() <= size[0]
        assert dialog.height() <= size[1]
        assert dialog.table.rowCount() == len(issues)
        assert dialog.table.viewport().height() >= 60
        assert dialog.table.horizontalScrollBar().maximum() == 0

        action_rects = []
        for button in (dialog.locate_button, dialog.retry_button, dialog.close_button):
            assert button.isVisible()
            assert button.width() >= button.sizeHint().width()
            rect = button.rect().translated(button.mapTo(dialog, QPoint(0, 0)))
            assert dialog.rect().contains(rect)
            assert not any(rect.intersects(other) for other in action_rects)
            action_rects.append(rect)

        card_rects = []
        for card in dialog.metric_cards:
            assert card.isVisible()
            rect = card.rect().translated(card.mapTo(dialog, QPoint(0, 0)))
            assert dialog.rect().contains(rect)
            assert not any(rect.intersects(other) for other in card_rects)
            card_rects.append(rect)
            assert card.value_label.width() >= card.value_label.minimumSizeHint().width()
            assert card.label.width() >= card.label.minimumSizeHint().width()

        colors = palette(theme)
        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            colors["danger"]).name()
        assert dialog.table.item(1, 4).foreground().color().name() == QColor(
            colors["faint"]).name()

        scrollbar = dialog.table.verticalScrollBar()
        assert scrollbar.maximum() > 0
        scrollbar.setValue(scrollbar.maximum())
        for _ in range(4):
            app.processEvents()
        last_index = dialog.table.model().index(len(issues) - 1, 1)
        assert dialog.table.viewport().rect().intersects(
            dialog.table.visualRect(last_index))

        dialog.table.setCurrentCell(len(issues) - 1, 1)
        app.processEvents()
        dialog.locate_button.click()
        assert located[-1] == issues[-1]["path"]

        scrollbar.setValue(0)
        for _ in range(4):
            app.processEvents()
        first_index = dialog.table.model().index(0, 1)
        assert dialog.table.viewport().rect().intersects(
            dialog.table.visualRect(first_index))
        dialog.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        assert dialog.retry_button.isEnabled()
    finally:
        _dispose(app, dialog)


def test_retry_report_keeps_overview_and_actions_visible_at_narrow_125_percent():
    from adofai_publisher.main import _load_fonts
    app = _app()
    _load_fonts()
    apply_appearance({"theme": "light", "text_scale": 125}, app)
    dialog = ScanReportDialog(_payload(
        retry_count=6,
        retained_count=17,
        extract_archives=False,
        extracted=0,
        issues=_many_issues(),
    ))
    try:
        dialog.resize(420, 560)
        dialog.show()
        for _ in range(8):
            app.processEvents()
        assert dialog.width() <= 420
        assert dialog.height() <= 560
        assert not dialog.retained_label.isHidden()
        assert dialog.table.viewport().height() >= 60
        for label in (dialog.hint, dialog.retained_label):
            rect = label.rect().translated(label.mapTo(dialog, QPoint(0, 0)))
            assert dialog.rect().contains(rect)
            assert label.height() >= label.heightForWidth(label.width())
        rects = []
        for button in (dialog.locate_button, dialog.retry_button, dialog.close_button):
            rect = button.rect().translated(button.mapTo(dialog, QPoint(0, 0)))
            assert dialog.rect().contains(rect)
            assert button.width() >= button.sizeHint().width()
            assert not any(rect.intersects(other) for other in rects)
            rects.append(rect)
    finally:
        _dispose(app, dialog)
