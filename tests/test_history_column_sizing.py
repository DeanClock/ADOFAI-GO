"""Regression coverage for stable, user-adjustable history table columns."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from adofai_publisher.ui.pages import HistoryPage


def _records() -> list[dict[str, str]]:
    return [
        {
            "id": "synthetic-1",
            "created_at": "2026-11-30T11:16:00",
            "song": "Synthetic Short",
            "difficulty": "P15",
            "accuracy": "99.82%",
            "bvid": "BV1xx411c7mD",
            "tuf_record_id": "71967",
            "status": "submitted",
            "review_status": "approved",
        },
        {
            "id": "synthetic-2",
            "created_at": "2026-11-30T11:17:00",
            "song": "Synthetic Chart With A Longer Name",
            "difficulty": "P21",
            "accuracy": "100.00%",
            "bvid": "BV1yy411c7nE",
            "tuf_record_id": "71968",
            "status": "submitted",
            "review_status": "pending",
        },
    ]


def test_history_columns_remain_stable_after_refresh_and_filter():
    app = QApplication.instance() or QApplication([])
    page = HistoryPage()
    try:
        page.resize(1060, 680)
        page.set_records(_records())
        page.show()
        app.processEvents()
        header = page.table.horizontalHeader()

        # Model a user's adjustment: widen difficulty and the final review column.
        header.resizeSection(2, header.sectionSize(2) + 24)
        header.resizeSection(7, header.sectionSize(7) + 24)
        adjusted_widths = [header.sectionSize(i) for i in range(8)]
        assert adjusted_widths[2] > 48
        assert adjusted_widths[7] > 58

        # Refresh and a transient filter must not discard the user's sizing.
        page.set_records(_records())
        assert [header.sectionSize(i) for i in range(8)] == adjusted_widths
        page.search_input.setText("Synthetic Chart")
        assert page.table.rowCount() == 1
        assert [header.sectionSize(i) for i in range(8)] == adjusted_widths
        page.search_input.clear()
        assert [header.sectionSize(i) for i in range(8)] == adjusted_widths

        # Refresh followed by a tiny change to a different section must not
        # trigger the old stretch-last-section jump.
        before_review = header.sectionSize(7)
        header.resizeSection(2, header.sectionSize(2) + 12)
        assert header.sectionSize(7) == before_review
    finally:
        page.deleteLater()
        app.processEvents()


def test_history_columns_are_adjustable_but_have_reasonable_bounds():
    app = QApplication.instance() or QApplication([])
    page = HistoryPage()
    try:
        page.resize(1060, 680)
        page.set_records(_records())
        page.show()
        app.processEvents()
        header = page.table.horizontalHeader()

        assert all(
            header.sectionResizeMode(column).name == "Interactive"
            for column in range(8)
        )

        # Qt headers can still be resized by the user, but no column can consume
        # an arbitrarily large part of the viewport.
        header.resizeSection(2, 10_000)
        assert header.sectionSize(2) < page.table.viewport().width()
        assert header.sectionSize(2) <= header.maximumSectionSize()
        assert page.table.horizontalScrollBar().maximum() > 0

        # A narrower viewport keeps the regular horizontal-scroll path usable.
        page.resize(820, 680)
        app.processEvents()
        assert page.table.horizontalScrollBar().maximum() > 0
        bar = page.table.horizontalScrollBar()
        bar.setValue(bar.maximum())
        app.processEvents()
        review_right = header.sectionViewportPosition(7) + header.sectionSize(7)
        assert review_right <= page.table.viewport().width()
        adjusted = [header.sectionSize(i) for i in range(8)]
        page.resize(1280, 680)
        app.processEvents()
        assert [header.sectionSize(i) for i in range(8)] == adjusted
    finally:
        page.deleteLater()
        app.processEvents()


def test_history_small_header_drag_does_not_expand_review_column():
    app = QApplication.instance() or QApplication([])
    page = HistoryPage()
    try:
        page.resize(1280, 680)
        page.set_records(_records())
        page.show()
        app.processEvents()
        page.set_records(_records())
        app.processEvents()
        header = page.table.horizontalHeader()
        viewport = header.viewport()
        before = header.sectionSize(2)
        review_before = header.sectionSize(7)
        start_x = header.sectionViewportPosition(2) + before
        y = viewport.height() // 2
        for event_type, x, button, buttons in (
            (QEvent.Type.MouseButtonPress, start_x, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseMove, start_x + 12, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, start_x + 12, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton),
        ):
            local = QPointF(x, y)
            event = QMouseEvent(
                event_type, local, QPointF(viewport.mapToGlobal(local.toPoint())),
                button, buttons, Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(viewport, event)
            app.processEvents()
        assert header.sectionSize(2) == before + 12
        assert header.sectionSize(7) == review_before
    finally:
        page.deleteLater()
        app.processEvents()


def test_history_long_content_is_bounded_and_available_in_tooltip():
    app = QApplication.instance() or QApplication([])
    page = HistoryPage()
    try:
        records = _records()
        records[0]["song"] = "A very long synthetic song " * 100
        page.set_records(records)
        header = page.table.horizontalHeader()
        assert header.sectionSize(1) <= header.maximumSectionSize()
        assert page.table.item(0, 1).toolTip() == records[0]["song"]
        widths = [header.sectionSize(i) for i in range(8)]
        page.search_input.setText("no matching row")
        assert page.table.isHidden()
        page.search_input.clear()
        assert not page.table.isHidden()
        assert [header.sectionSize(i) for i in range(8)] == widths
        page.set_records([])
        page.set_records(records)
        assert [header.sectionSize(i) for i in range(8)] == widths
    finally:
        page.deleteLater()
        app.processEvents()
