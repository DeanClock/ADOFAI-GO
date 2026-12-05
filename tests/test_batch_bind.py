import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

from adofai_publisher import workers
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.batch_bind import BatchBindDialog
from adofai_publisher.ui.theme import palette


def _app():
    return QApplication.instance() or QApplication([])


def _entry(key="folder:a", song="Time Leaper", **overrides):
    entry = {
        "key": key,
        "song": song,
        "path": f"C:/levels/{key.rsplit(':', 1)[-1]}.adofai",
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
    payload = LevelInfo.from_tuf(raw).to_dict()
    payload["difficulty"] = difficulty
    payload["charter"] = "Charter"
    return payload


def _status(dialog, row):
    return dialog.table.item(row, 4).text()


def _checked(dialog, row):
    return dialog.table.item(row, 0).checkState() == Qt.CheckState.Checked


def test_dialog_autochecks_unique_numeric_match_with_quadruple_status():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        dialog.set_row_results("folder:a", [_payload()])

        assert "数值唯一 · 350 / 2629 / 25 / 0" in _status(dialog, 0)
        assert _checked(dialog, 0)
        assert dialog.table.cellWidget(0, 3) is None
        assert "#10808" in dialog.table.item(0, 3).text()
        tooltip = dialog.table.item(0, 3).toolTip()
        assert "本地数值：350 / 2629 / 25 / 0" in tooltip
        assert "匹配口径：物量按 TUF 口径 2604" in tooltip
        assert "✓ 数值全等" in tooltip
        assert "数值 350 / 2604 / 25 / 0" in tooltip
        bindings = dialog.selected_bindings()
        assert len(bindings) == 1
        assert bindings[0][1].tuf_id == 10808
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_dialog_marks_multiple_numeric_matches_yellow_and_unchecked():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        dialog.set_row_results(
            "folder:a",
            [
                _payload(level_id=1, song="Time Leaper"),
                _payload(level_id=2, song="Another Song"),
            ],
        )

        assert _status(dialog, 0) == "数值相同 · 2 张 · 需选择"
        assert not _checked(dialog, 0)
        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            palette("light")["warning"]
        ).name()
        row_match = dialog._matches["folder:a"]
        assert row_match.selected is None
        assert dialog._selected["folder:a"] is None
        assert dialog.table.item(0, 3).text() == "未选择 · 点击核对候选"
        tooltip = dialog.table.item(0, 3).toolTip()
        assert tooltip.count("✓ 数值全等") == 2
        assert not dialog.selected_bindings()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_dialog_name_only_match_is_never_autochecked():
    app = _app()
    dialog = BatchBindDialog([_entry()], "dark")
    try:
        dialog.set_row_results(
            "folder:a",
            [_payload(song="Time Leaper", bpm=300, tilecount=2000, midspin=0, auto=0)],
        )

        assert _status(dialog, 0) == "仅名称匹配 · 100% · 需确认"
        assert not _checked(dialog, 0)
        assert dialog.table.item(0, 3).text() == "未选择 · 点击核对候选"
        assert "数值不同（BPM 300≠350；物量 2000≠2604；中旋 0≠25）" in (
            dialog.table.item(0, 3).toolTip()
        )
        assert not dialog.selected_bindings()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_dialog_marks_incomplete_candidate_numbers():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        dialog.set_row_results(
            "folder:a",
            [_payload(drop=("midspinCount", "autoTileCount"))],
        )

        assert _status(dialog, 0) == "数值不完整 · 需确认"
        assert not _checked(dialog, 0)
        tooltip = dialog.table.item(0, 3).toolTip()
        assert "数值不完整（缺 中旋、自动砖）" in tooltip
        assert "数值 350 / 2604 / ? / ?" in tooltip
    finally:
        dialog.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("kind", ["numeric_multi", "name_only"])
def test_checking_row_without_explicit_candidate_cannot_bind(kind):
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        payload = (
            [_payload(level_id=1), _payload(level_id=2)]
            if kind == "numeric_multi" else [_payload(bpm=300)]
        )
        dialog.set_row_results("folder:a", payload)
        dialog.table.item(0, 0).setCheckState(Qt.CheckState.Checked)

        assert dialog._matches["folder:a"].kind == kind
        assert dialog._selected["folder:a"] is None
        assert dialog.selected_bindings() == []
        assert not dialog.bind_button.isEnabled()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_different_ratings_remain_warning_and_menu_preserves_full_variant():
    app = _app()
    song = "Synthetic long song title beyond thirty four characters"
    dialog = BatchBindDialog([_entry(song=song)], "light")
    menu_labels = []

    def choose_variant():
        menu = dialog.findChildren(QMenu)[-1]
        menu_labels.extend(action.text() for action in menu.actions())
        action = next((item for item in menu.actions() if "#42" in item.text()), None)
        if action is not None:
            action.trigger()
        menu.close()

    try:
        dialog.set_row_results("folder:a", [
            _payload(level_id=17, song=song, difficulty="U5"),
            _payload(level_id=42, song=song + " (Nerfed)", difficulty="G8"),
        ])

        assert _status(dialog, 0) == "多评级歧义 · 2 张 · 需选择"
        assert not _checked(dialog, 0)
        tooltip = dialog.table.item(0, 3).toolTip()
        assert "当前数值无法区分" in tooltip
        assert "#17" in tooltip and "U5" in tooltip
        assert "#42" in tooltip and "G8" in tooltip
        assert song + " (Nerfed)" in tooltip

        QTimer.singleShot(0, choose_variant)
        dialog._open_candidate_menu(0, "folder:a")

        assert any(song + " (Nerfed)" in label and "#42" in label and "G8" in label
                   for label in menu_labels)
        assert dialog.selected_bindings()[0][1].tuf_id == 42
        assert _checked(dialog, 0)
        assert _status(dialog, 0) == "已选择 · 请确认变体与评级"
        assert dialog.table.item(0, 4).foreground().color().name() == QColor(
            palette("light")["warning"]
        ).name()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_manual_choices_require_final_confirmation_and_list_all_bindings(monkeypatch):
    app = _app()
    entries = [_entry(f"folder:{number}", f"Local Song {number}") for number in range(30)]
    dialog = BatchBindDialog(entries, "light")
    emitted = []
    confirmations = []
    answer = QMessageBox.StandardButton.No

    def confirm(message):
        confirmations.append((message.text(), message.detailedText()))
        assert message.defaultButton() == message.button(QMessageBox.StandardButton.No)
        return answer

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    dialog.bindRequested.connect(emitted.append)
    try:
        for number, entry in enumerate(entries):
            key = entry["key"]
            dialog.set_row_results(key, [
                _payload(level_id=number * 2 + 1, difficulty="U5", bpm=300 if number == 29 else 350),
                _payload(level_id=number * 2 + 2, song=f"Full Song {number} (Nerfed)", difficulty="G8", bpm=300 if number == 29 else 350),
            ])
            chosen = next(
                item.level for item in dialog._matches[key].candidates
                if item.level.tuf_id == number * 2 + 2
            )
            dialog._select_candidate(number, chosen)

        dialog._emit_bind()

        assert emitted == []
        assert dialog.bind_button.isEnabled()
        assert "其中 30 条为人工选择" in confirmations[0][0]
        details = confirmations[0][1]
        assert len(details.splitlines()) == 30
        for number in range(30):
            assert f"Local Song {number} → #{number * 2 + 2}" in details
            assert f"Full Song {number} (Nerfed) · G8" in details

        answer = QMessageBox.StandardButton.Yes
        dialog._emit_bind()

        assert len(emitted) == 1
        assert [level.tuf_id for _key, level in emitted[0]] == list(range(2, 61, 2))
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_cancel_preserves_manual_choice_and_research_clears_it():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    payload = [_payload(level_id=1, difficulty="U5"), _payload(level_id=2, difficulty="G8")]
    try:
        dialog._start_search()
        dialog.set_row_results("folder:a", payload)
        selected = dialog._matches["folder:a"].candidates[1].level
        dialog._select_candidate(0, selected)
        dialog._stop_search()
        dialog.set_search_cancelled(1)
        dialog.search_thread_finished()

        assert dialog.selected_bindings()[0][1].tuf_id == 2
        assert dialog.bind_button.isEnabled()

        dialog._start_search()

        assert dialog.selected_bindings() == []
        assert not dialog.bind_button.isEnabled()

        dialog.set_row_results("folder:a", payload)
        dialog.set_search_finished(1)

        assert dialog._selected["folder:a"] is None
        assert not _checked(dialog, 0)
        assert dialog.selected_bindings() == []
        assert not dialog.bind_button.isEnabled()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_unique_numeric_row_alternative_is_confirmed_as_manual(monkeypatch):
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    confirmations = []

    def confirm(message):
        confirmations.append((message.text(), message.detailedText()))
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    try:
        dialog.set_row_results("folder:a", [
            _payload(level_id=17), _payload(level_id=42, bpm=300, difficulty="U5"),
        ])
        assert dialog.selected_bindings()[0][1].tuf_id == 17

        dialog._select_candidate(0, dialog._matches["folder:a"].candidates[1].level)
        dialog._emit_bind()

        assert "其中 1 条为人工选择" in confirmations[0][0]
        assert "#42" in confirmations[0][1]
        assert "U5" in confirmations[0][1]
        assert "#17" not in confirmations[0][1]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_manual_selection_checks_row_and_reports_consistency():
    app = _app()
    dialog = BatchBindDialog([_entry()], "light")
    try:
        dialog.set_row_results(
            "folder:a",
            [
                _payload(level_id=1, song="Time Leaper"),
                _payload(
                    level_id=2,
                    song="Another Song",
                    bpm=300,
                    tilecount=2000,
                    midspin=0,
                    auto=0,
                ),
            ],
        )
        match = dialog._matches["folder:a"]
        equal = match.candidates[0].level
        different = match.candidates[1].level

        dialog._select_candidate(0, equal)

        assert _status(dialog, 0) == "已选择 · 数值一致"
        assert _checked(dialog, 0)
        assert dialog.selected_bindings()[0][1].tuf_id == 1

        dialog._select_candidate(0, different)

        assert _status(dialog, 0) == "已选择 · 数值不同"
        assert _checked(dialog, 0)

        dialog._select_candidate(0, None)

        assert _status(dialog, 0) == "不绑定"
        assert not _checked(dialog, 0)
        assert not dialog.selected_bindings()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_summary_counts_all_four_states_after_search():
    app = _app()
    entries = [
        _entry("folder:unique", "Unique Song"),
        _entry("folder:multi", "Multi Song"),
        _entry("folder:name", "Name Song"),
        _entry("folder:none", "No Song"),
    ]
    dialog = BatchBindDialog(entries, "dark")
    try:
        dialog._start_search()
        dialog.set_row_results(
            "folder:unique",
            [_payload(song="Unique Song")],
        )
        dialog.set_row_results(
            "folder:multi",
            [
                _payload(level_id=1, song="Multi Song"),
                _payload(level_id=2, song="Other Multi"),
            ],
        )
        dialog.set_row_results(
            "folder:name",
            [
                _payload(
                    song="Name Song",
                    bpm=300,
                    tilecount=2000,
                    midspin=0,
                    auto=0,
                )
            ],
        )
        dialog.set_row_results("folder:none", [])
        dialog.set_search_finished(4)

        summary = dialog.summary.text()
        assert "数值唯一 1" in summary
        assert "数值相同 1" in summary
        assert "仅名称 1" in summary
        assert "无候选 1" in summary
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_targets_carry_numeric_state_for_worker():
    app = _app()
    dialog = BatchBindDialog(
        [_entry(), _entry("folder:b", parse_error="谱面文件为空")], "light"
    )
    try:
        targets = dialog.targets()

        assert targets[0]["numeric_ready"] is True
        assert targets[0]["tilecount"] == 2604
        assert targets[0]["numeric_missing"] == []
        assert targets[1]["numeric_ready"] is False
        assert targets[1]["numeric_missing"] == ["解析失败"]
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_dialog_reports_parse_error_in_tooltip():
    app = _app()
    dialog = BatchBindDialog([_entry(parse_error="谱面文件为空")], "light")
    try:
        dialog.set_row_results("folder:a", [_payload()])

        tooltip = dialog.table.item(0, 3).toolTip()
        assert "本地解析失败，只按名称匹配" in tooltip
        assert not _checked(dialog, 0)
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_end_to_end_targets_worker_dialog_bind(tmp_path, monkeypatch):
    app = _app()
    app.processEvents()
    chart = tmp_path / "chart.adofai"
    chart.write_text("{}", encoding="utf-8")
    db = LevelLibraryDB(tmp_path / "library.json")
    db.upsert(
        LevelInfo(
            song="Time Leaper",
            artist="Artist",
            charter="Charter",
            difficulty="P10",
            bpm=350.0,
            tilecount=2629,
            midspin_count=25,
            auto_tile_count=0,
            playable_hits=2604,
        ),
        chart,
        {"source": "scan", "parse_error": "", "folder": str(tmp_path)},
    )
    db.save()
    entries = db.all()
    dialog = BatchBindDialog(entries, "light")
    try:
        targets = dialog.targets()
        assert targets[0]["numeric_ready"] is True
        assert targets[0]["tilecount"] == 2604

        class FakeLookup:
            def __init__(self):
                self.calls = []

            def search(self, query, limit=100, *, cancel_event=None):
                self.calls.append((query, limit))
                if query == "bpm=350, tilecount=2604":
                    return [LevelInfo.from_tuf(_payload_raw())]
                return []

        lookup = FakeLookup()
        monkeypatch.setattr(workers, "LevelLookup", lambda: lookup)
        payloads = []
        worker = workers.BatchLevelLookupWorker(targets)
        worker.progress.connect(lambda key, payload: payloads.append((key, payload)))
        worker.run()

        assert lookup.calls == [("bpm=350, tilecount=2604", 100)]
        assert len(payloads) == 1
        key, payload = payloads[0]
        dialog.set_row_results(key, payload)

        assert "数值唯一" in _status(dialog, 0)
        bindings = dialog.selected_bindings()
        assert len(bindings) == 1
        bound = db.bind_tuf(bindings[0][0], bindings[0][1])

        assert bound["tuf_id"] == 10808
        assert bound["path"] == str(chart)
        assert chart.is_file()
    finally:
        dialog.deleteLater()
        app.processEvents()


def _payload_raw():
    return {
        "id": 10808,
        "song": "Time Leaper",
        "difficulty": "P10",
        "bpm": 350,
        "tilecount": 2604,
        "midspinCount": 25,
        "autoTileCount": 0,
    }
