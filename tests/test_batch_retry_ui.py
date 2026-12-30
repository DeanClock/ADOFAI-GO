import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QMenu, QPushButton

from adofai_publisher.ui.batch_bind import BatchBindDialog
from adofai_publisher.ui.theme import apply_appearance, palette, set_active_theme


def _app():
    return QApplication.instance() or QApplication([])


def _entry(key="folder:a", song="Time Leaper", **overrides):
    entry = {
        "key": key,
        "song": song,
        "path": f"C:/synthetic/{key.rsplit(':', 1)[-1]}.adofai",
        "bpm": 350.0,
        "tilecount": 2629,
        "midspin_count": 25,
        "auto_tile_count": 0,
        "playable_hits": 2604,
        "parse_error": "",
    }
    entry.update(overrides)
    return entry


def _payload(
    level_id=10808,
    song="Time Leaper",
    bpm=350,
    tilecount=2604,
    midspin=25,
    auto=0,
    drop=(),
    difficulty="P10",
    charter="Charter",
):
    raw = {
        "id": level_id,
        "song": song,
        "difficulty": difficulty,
        "bpm": bpm,
        "tilecount": tilecount,
        "midspinCount": midspin,
        "autoTileCount": auto,
    }
    for key in drop:
        raw.pop(key, None)
    payload = _payload_from_parts(raw, difficulty, charter)
    return payload


def _payload_from_parts(raw, difficulty, charter):
    from adofai_publisher.models import LevelInfo

    payload = LevelInfo.from_tuf(raw).to_dict()
    payload["difficulty"] = difficulty
    payload["charter"] = charter
    return payload


def _status(dialog, row):
    return dialog.table.item(row, 4).text()


def _candidate_text(dialog, row):
    return dialog.table.item(row, 3).text()


def _tooltip(dialog, row):
    return dialog.table.item(row, 3).toolTip()


def _checked(dialog, row):
    return dialog.table.item(row, 0).checkState() == Qt.CheckState.Checked


def _open_menu(dialog, row, key):
    actions = []

    def inspect():
        menu = dialog.findChildren(QMenu)[-1]
        for action in menu.actions():
            actions.append(
                {
                    "text": action.text(),
                    "tooltip": action.toolTip(),
                    "enabled": action.isEnabled(),
                }
            )
        menu.close()

    QTimer.singleShot(0, inspect)
    dialog._open_candidate_menu(row, key)
    return actions


def test_targets_forward_speed_bpms_list_without_mutating_entry():
    app = _app()
    speeds = [240, 180.5]
    dialog = BatchBindDialog(
        [_entry(speed_bpms=speeds), _entry("folder:b", "Plain Song")],
        "light",
    )
    try:
        targets = dialog.targets()

        assert targets[0]["speed_bpms"] == [240, 180.5]
        assert targets[0]["speed_bpms"] is not speeds
        assert targets[1]["speed_bpms"] == []
        targets[0]["speed_bpms"].append(999)
        assert speeds == [240, 180.5]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_candidate_ids_require_positive_integer_or_decimal_string():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        invalid_ids = [True, False, 1.0, 0, -3, None, "", "0", "-2", "1.5", "abc"]
        payload = []
        for bad_id in invalid_ids:
            item = _payload(level_id=100)
            item["tuf_id"] = bad_id
            payload.append(item)
        payload.append(_payload(level_id=101))
        payload[-1].pop("tuf_id")
        payload.append({})

        dialog.set_row_results("folder:a", payload)

        assert _status(dialog, 0) == "无候选"
        assert dialog._matches["folder:a"].candidates == []
        assert not _checked(dialog, 0)

        dialog.set_row_results(
            "folder:a",
            [
                _payload(level_id=17),
                _payload(level_id=18),
                _payload(level_id=19),
            ],
            {"error": "", "sources": {"18": "数字串 ID", "17": "整数 ID"}},
        )
        by_id = {
            str(item.level.tuf_id): item
            for item in dialog._matches["folder:a"].candidates
        }
        assert set(by_id) == {"17", "18", "19"}

        string_item = _payload(level_id=10808)
        string_item["tuf_id"] = "18"
        dialog.set_row_results(
            "folder:a",
            [string_item],
            {"error": "", "sources": {"18": "数字串 ID"}},
        )
        assert [item.level.tuf_id for item in dialog._matches["folder:a"].candidates] == [18]
        assert isinstance(dialog._matches["folder:a"].candidates[0].level.tuf_id, int)
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_non_string_candidate_song_does_not_crash_ui():
    app = _app()
    dialog = BatchBindDialog([_entry()], "dark")
    try:
        item = _payload(level_id=31, song="ignored")
        item["song"] = {"unexpected": ["shape"]}
        item["charter"] = 12

        dialog.set_row_results(
            "folder:a",
            [item],
            {"error": "", "sources": {"31": "数值命中"}},
        )

        assert _status(dialog, 0).startswith("数值唯一")
        assert dialog._selected["folder:a"].tuf_id == 31
        assert dialog._selected["folder:a"].song == ""
        assert "#31" in _candidate_text(dialog, 0)
        assert "(未命名)" in _candidate_text(dialog, 0)
        assert "来源：数值命中" in _tooltip(dialog, 0)
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_partial_failure_keeps_candidates_but_never_autoselects():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        dialog.set_row_results(
            "folder:a",
            [_payload(level_id=10808)],
            {
                "error": "网络异常",
                "sources": {"10808": "变速 BPM 240 + 物量"},
            },
        )

        assert "网络异常" in _status(dialog, 0)
        assert not _checked(dialog, 0)
        assert dialog._matches["folder:a"].selected is None
        assert dialog._selected["folder:a"] is None
        assert dialog.selected_bindings() == []
        assert dialog.retry_button.isEnabled()
        assert not dialog.retry_button.isHidden()
        assert "1" in dialog.retry_button.text()
        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            palette("light")["danger"]
        ).name()

        tooltip = _tooltip(dialog, 0)
        assert "网络异常" in tooltip
        assert "来源：变速 BPM 240 + 物量" in tooltip
        assert "四元组差异：✓ 数值全等" in tooltip
        assert "数值 350 / 2604 / 25 / 0" in tooltip

        actions = _open_menu(dialog, 0, "folder:a")
        candidate = next(action for action in actions if "#10808" in action["text"])
        assert "来源：变速 BPM 240 + 物量" in candidate["text"]
        assert "四元组差异：✓ 数值全等" in candidate["text"]
        assert "来源：变速 BPM 240 + 物量" in candidate["tooltip"]
        assert "数值全等" in candidate["tooltip"]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_speed_hit_is_manual_status_and_menu_stays_on_screen():
    app = _app()
    dialog = BatchBindDialog(
        [_entry("folder:a", "Speed Song", speed_bpms=[200])],
        "light",
    )
    opened = []
    long_source = "变速 BPM 200 + 物量 " + "超长依据" * 60
    try:
        dialog._start_search()
        dialog.set_row_results(
            "folder:a",
            [_payload(level_id=77, song="Speed Song", bpm=200)],
            {
                "error": "",
                "sources": {"77": long_source},
            },
        )
        dialog.set_search_finished(1)

        assert _status(dialog, 0) == "变速命中 · 需手选"
        assert not _checked(dialog, 0)
        assert dialog._selected["folder:a"] is None
        tooltip = _tooltip(dialog, 0)
        assert "变速命中" in tooltip
        assert "不会按起始 BPM 自动预选" in tooltip
        assert "名称相似度" not in tooltip
        assert "变速命中 1" in dialog.summary.text()
        assert "仅名称 1" not in dialog.summary.text()

        def inspect():
            menu = dialog.findChildren(QMenu)[-1]
            screen = dialog.screen() or QApplication.primaryScreen()
            opened.append(
                {
                    "width": menu.width(),
                    "available": screen.availableGeometry().width(),
                    "actions": [action.text() for action in menu.actions()],
                }
            )
            menu.close()

        QTimer.singleShot(0, inspect)
        dialog._open_candidate_menu(0, "folder:a")
        assert opened[0]["width"] <= opened[0]["available"]
        assert any("变速 BPM 200" in text for text in opened[0]["actions"])

        chosen = dialog._matches["folder:a"].candidates[0].level
        dialog._select_candidate(0, chosen)
        assert _checked(dialog, 0)
        assert dialog.selected_bindings()[0][1].tuf_id == 77
        assert "已选择" in _status(dialog, 0)
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_error_without_candidates_explains_failure_and_keeps_retry_entry():
    app = _app()
    dialog = BatchBindDialog([_entry()], "dark")
    try:
        dialog.set_row_results(
            "folder:a",
            [],
            {"error": "服务器异常", "sources": {}},
        )

        assert "服务器异常" in _status(dialog, 0)
        assert "无候选" not in _status(dialog, 0)
        assert not _checked(dialog, 0)
        assert dialog.selected_bindings() == []
        assert dialog.retry_button.isEnabled()
        assert "1" in dialog.retry_button.text()
        tooltip = _tooltip(dialog, 0)
        assert "服务器异常" in tooltip
        assert "重试失败行" in tooltip
        assert "没有搜索到 TUF 候选" not in tooltip

        actions = _open_menu(dialog, 0, "folder:a")
        failed = [action for action in actions if "服务器异常" in action["text"]]
        assert failed
        assert not failed[0]["enabled"]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_retry_only_failed_rows_preserves_success_and_manual_choices():
    app = _app()
    entries = [
        _entry("folder:success", "Unique Song", speed_bpms=[240, 180]),
        _entry("folder:manual", "Manual Song"),
        _entry("folder:error", "Failed Song"),
        _entry("folder:partial", "Partial Song"),
    ]
    dialog = BatchBindDialog(entries, "light")
    requested = []
    dialog.searchRequested.connect(requested.append)
    try:
        dialog._start_search()
        dialog.set_row_results("folder:success", [_payload(level_id=1, song="Unique Song")])
        dialog.set_row_results(
            "folder:manual",
            [
                _payload(level_id=2, song="Manual Song", bpm=300),
                _payload(level_id=3, song="Manual Song", bpm=280),
            ],
        )
        manual_level = dialog._matches["folder:manual"].candidates[1].level
        dialog._select_candidate(1, manual_level)
        dialog.set_row_results("folder:error", [], {"error": "网络异常", "sources": {}})
        dialog.set_row_results(
            "folder:partial",
            [
                _payload(level_id=4, song="Partial Song"),
                _payload(level_id=5, song="Partial Song", bpm=300),
            ],
            {
                "error": "响应解析异常",
                "sources": {
                    "4": "基础 BPM 350 + 物量",
                    "5": "名称相似",
                },
            },
        )
        partial_level = dialog._matches["folder:partial"].candidates[1].level
        dialog._select_candidate(3, partial_level)
        dialog.set_search_finished(4)
        before_success = (
            _status(dialog, 0),
            _candidate_text(dialog, 0),
            _tooltip(dialog, 0),
            _checked(dialog, 0),
        )
        before_manual = (
            _status(dialog, 1),
            _candidate_text(dialog, 1),
            _tooltip(dialog, 1),
            _checked(dialog, 1),
        )
        assert dialog.retry_button.isEnabled()
        assert "2" in dialog.retry_button.text()

        requested.clear()
        dialog.retry_button.click()

        assert len(requested) == 1
        retried = requested[0]
        assert [target["key"] for target in retried] == [
            "folder:error",
            "folder:partial",
        ]
        assert retried[0]["speed_bpms"] == []
        assert dialog._searching
        assert not dialog.search_button.isEnabled()
        assert not dialog.retry_button.isEnabled()
        assert not dialog.bind_button.isEnabled()
        assert dialog.stop_button.isEnabled()
        assert (
            _status(dialog, 0),
            _candidate_text(dialog, 0),
            _tooltip(dialog, 0),
            _checked(dialog, 0),
        ) == before_success
        assert (
            _status(dialog, 1),
            _candidate_text(dialog, 1),
            _tooltip(dialog, 1),
            _checked(dialog, 1),
        ) == before_manual
        assert dialog._selected["folder:partial"].tuf_id == 5
        assert _checked(dialog, 3)

        dialog.set_row_results(
            "folder:error",
            [_payload(level_id=6, song="Failed Song")],
            {"error": "", "sources": {"6": "名称精确"}},
        )
        dialog.set_row_results(
            "folder:partial",
            [
                _payload(level_id=4, song="Partial Song"),
                _payload(level_id=5, song="Partial Song", bpm=300),
            ],
            {
                "error": "",
                "sources": {"4": "基础 BPM 350 + 物量", "5": "名称相似"},
            },
        )
        assert dialog._completed == 2
        assert dialog.progress.value() == 2
        dialog.set_search_finished(2)

        assert not dialog._searching
        assert dialog.search_button.isEnabled()
        assert not dialog.retry_button.isEnabled()
        assert dialog.retry_button.isHidden()
        assert "重试完成" in dialog.summary.text()
        assert "失败 0" not in dialog.summary.text()
        assert _checked(dialog, 0) and dialog._selected["folder:success"].tuf_id == 1
        assert _checked(dialog, 1) and dialog._selected["folder:manual"].tuf_id == 3
        assert _checked(dialog, 2) and dialog._selected["folder:error"].tuf_id == 6
        assert _checked(dialog, 3) and dialog._selected["folder:partial"].tuf_id == 5
        assert "已手选" not in _status(dialog, 3)
        assert "已选择" in _status(dialog, 3)
        assert [level.tuf_id for _key, level in dialog.selected_bindings()] == [1, 3, 6, 5]

        actions = _open_menu(dialog, 3, "folder:partial")
        mismatching = next(action for action in actions if "#5" in action["text"])
        assert "来源：名称相似" in mismatching["text"]
        assert "BPM 300≠350" in mismatching["text"]
        assert "BPM 300≠350" in mismatching["tooltip"]
        assert "来源：名称相似" in mismatching["tooltip"]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_cancel_retry_restores_original_error_candidates_and_manual_choice():
    app = _app()
    entries = [
        _entry("folder:success", "Unique Song"),
        _entry("folder:partial", "Partial Song"),
        _entry("folder:error", "Failed Song"),
    ]
    dialog = BatchBindDialog(entries, "light")
    requested = []
    cancelled = []
    dialog.searchRequested.connect(requested.append)
    dialog.cancelSearchRequested.connect(lambda: cancelled.append(True))
    try:
        dialog._start_search()
        dialog.set_row_results("folder:success", [_payload(level_id=1, song="Unique Song")])
        dialog.set_row_results(
            "folder:partial",
            [
                _payload(level_id=4, song="Partial Song"),
                _payload(level_id=5, song="Partial Song", bpm=300),
            ],
            {"error": "响应解析异常", "sources": {"5": "名称相似"}},
        )
        partial_level = dialog._matches["folder:partial"].candidates[1].level
        dialog._select_candidate(1, partial_level)
        dialog.set_row_results("folder:error", [], {"error": "网络异常", "sources": {}})
        dialog.set_search_finished(3)

        def snapshot(row):
            status = dialog.table.item(row, 4)
            return (
                status.text(),
                status.foreground().color().name(),
                dialog.table.item(row, 3).text(),
                dialog.table.item(row, 3).toolTip(),
                _checked(dialog, row),
            )

        original = [snapshot(row) for row in range(3)]
        requested.clear()
        dialog.retry_button.click()
        assert len(requested) == 1
        assert [target["key"] for target in requested[0]] == [
            "folder:partial",
            "folder:error",
        ]
        assert dialog._selected["folder:partial"].tuf_id == 5
        assert _checked(dialog, 1)

        dialog._stop_search()
        assert cancelled == [True]
        assert dialog.stop_button.isEnabled() is False
        assert "正在停止" in dialog.progress_label.text()
        dialog.set_search_cancelled(0)
        dialog.search_thread_finished()

        assert [snapshot(row) for row in range(3)] == original
        assert dialog._selected["folder:partial"].tuf_id == 5
        assert dialog._selected["folder:success"].tuf_id == 1
        assert dialog._matches["folder:partial"].selected is None
        assert not dialog._searching
        assert dialog.retry_button.isEnabled()
        assert "2" in dialog.retry_button.text()
        assert "重试已停止" in dialog.summary.text()
        assert "失败 2" in dialog.summary.text()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_bound_failed_row_is_removed_from_retry_and_late_result_is_ignored():
    app = _app()
    entries = [
        _entry("folder:bound", "Bound Song"),
        _entry("folder:retry", "Retry Song"),
    ]
    dialog = BatchBindDialog(entries, "dark")
    requested = []
    dialog.searchRequested.connect(requested.append)
    try:
        dialog._start_search()
        dialog.set_row_results(
            "folder:bound",
            [_payload(level_id=20, song="Bound Song")],
            {"error": "网络异常", "sources": {}},
        )
        dialog._select_candidate(
            0, dialog._matches["folder:bound"].candidates[0].level
        )
        dialog.set_row_results(
            "folder:retry",
            [],
            {"error": "服务器异常", "sources": {}},
        )
        dialog.set_search_finished(2)
        assert "2" in dialog.retry_button.text()

        dialog.mark_results({"folder:bound"}, 0)
        assert dialog.table.rowCount() == 1
        assert "1" in dialog.retry_button.text()
        assert dialog.retry_button.isEnabled()

        requested.clear()
        dialog.retry_button.click()
        assert [target["key"] for target in requested[0]] == ["folder:retry"]
        dialog.mark_results({"folder:bound"}, 0)
        dialog.set_row_results(
            "folder:bound",
            [_payload(level_id=21, song="Bound Song")],
            {"error": "", "sources": {}},
        )
        assert dialog.table.rowCount() == 1
        assert "folder:bound" not in dialog._rows
        assert "folder:bound" not in dialog._matches
        assert "folder:bound" not in dialog._selected
        assert dialog._completed == 0
        assert dialog.selected_bindings() == []

        dialog.set_row_results(
            "folder:retry",
            [_payload(level_id=22, song="Retry Song")],
            {"error": "", "sources": {}},
        )
        dialog.set_search_finished(1)
        assert dialog.table.rowCount() == 1
        assert dialog._completed == 1
        assert [level.tuf_id for _key, level in dialog.selected_bindings()] == [22]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_close_during_retry_cancels_once_and_waits_for_thread_finish():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    requested = []
    cancelled = []
    dialog.searchRequested.connect(requested.append)
    dialog.cancelSearchRequested.connect(lambda: cancelled.append(True))
    try:
        dialog.set_row_results("folder:a", [], {"error": "网络异常", "sources": {}})
        dialog.show()
        dialog.retry_button.click()
        assert len(requested) == 1
        assert dialog._searching

        dialog.reject()
        dialog.reject()

        assert cancelled == [True]
        assert dialog.isVisible()
        assert "正在停止" in dialog.progress_label.text()
        dialog.set_search_cancelled(0)
        assert dialog.isVisible()
        dialog.search_thread_finished()
        assert not dialog.isVisible()
        assert dialog.result() == dialog.DialogCode.Rejected
        assert "网络异常" in _status(dialog, 0)
        assert dialog.retry_button.isEnabled()
    finally:
        dialog.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_retry_layout_and_tones_follow_theme_scale_and_window_size(theme, scale):
    app = _app()
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    entries = [_entry(f"folder:{index}", f"Song {index}") for index in range(12)]
    dialog = BatchBindDialog(entries, theme)
    try:
        dialog.show()
        for size in ((1280, 860), (960, 640), (1280, 860)):
            dialog.resize(*size)
            dialog._start_search()
            for index in range(12):
                key = f"folder:{index}"
                payload = (
                    [_payload(level_id=100 + index, song=f"Song {index}")]
                    if index % 2 == 0
                    else []
                )
                dialog.set_row_results(
                    key,
                    payload,
                    {
                        "error": "网络异常",
                        "sources": {str(100 + index): "变速 BPM 240 + 物量"},
                    },
                )
            dialog.set_search_finished(12)
            for _ in range(5):
                app.processEvents()

            assert dialog.width() <= size[0]
            assert dialog.height() <= size[1]
            assert dialog.retry_button.isVisible()
            assert dialog.retry_button.isEnabled()
            assert "12" in dialog.retry_button.text()
            buttons = [
                dialog.search_button,
                dialog.stop_button,
                dialog.retry_button,
                dialog.bind_button,
                next(button for button in dialog.findChildren(QPushButton) if button.text() == "关闭"),
            ]
            for button in buttons:
                top = button.mapTo(dialog, QPoint(0, 0))
                rect = button.rect().translated(top)
                assert dialog.rect().contains(rect), (size, button.text(), rect)
                assert button.width() >= button.sizeHint().width()
            assert dialog.table.item(0, 4).foreground().color().name() == QColor(
                palette(theme)["danger"]
            ).name()
            assert dialog.table.item(1, 4).foreground().color().name() == QColor(
                palette(theme)["danger"]
            ).name()
            assert "来源：变速 BPM 240 + 物量" in _tooltip(dialog, 0)
            assert "四元组差异：✓ 数值全等" in _tooltip(dialog, 0)
            assert dialog.table.viewport().width() > 0
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
        set_active_theme("dark")
        apply_appearance({"theme": "dark", "text_scale": 100}, app)


def test_refresh_theme_updates_error_tone_without_losing_retry_state():
    app = _app()
    set_active_theme("light")
    dialog = BatchBindDialog([_entry()], None)
    try:
        dialog.set_row_results("folder:a", [], {"error": "响应解析异常", "sources": {}})
        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            palette("light")["danger"]
        ).name()
        text = _tooltip(dialog, 0)
        retry_text = dialog.retry_button.text()

        set_active_theme("dark")
        dialog.refresh_theme()

        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            palette("dark")["danger"]
        ).name()
        assert _tooltip(dialog, 0) == text
        assert dialog.retry_button.text() == retry_text
        assert dialog.retry_button.isEnabled()
    finally:
        dialog.deleteLater()
        app.processEvents()
        set_active_theme("dark")
