from PySide6.QtWidgets import QApplication

from adofai_publisher.level_organizer import OrganizeItem, OrganizePlan
from adofai_publisher.ui.disk_organizer import DiskOrganizerDialog
from adofai_publisher.ui.organize_history import OrganizeHistoryDialog


def _item(unit_type):
    return OrganizeItem(
        key="file:synthetic", song="Synthetic", source_folder="C:/levels/Incoming",
        target_folder="C:/levels/P/P10/Synthetic",
        source_path="C:/levels/Incoming/individual.zip",
        target_path="C:/levels/P/P10/Synthetic/individual.zip",
        old_category="P", old_band="P10", old_collection="", status="move",
        unit_type=unit_type,
    )


def test_organizer_archive_rows_show_the_file_not_the_shared_parent():
    app = QApplication.instance() or QApplication([])
    item = _item("archive")
    dialog = DiskOrganizerDialog(OrganizePlan("C:/levels", [item]))
    assert dialog.table.item(0, 3).toolTip() == item.source_path
    assert dialog.table.item(0, 4).toolTip() == item.target_path
    assert "individual.zip" in dialog.table.item(0, 3).text()
    assert not dialog.selected_keys()
    dialog.search.setText("individual.zip")
    app.processEvents()
    assert not dialog.table.isRowHidden(0)


def test_history_archive_file_search_and_legacy_directory_paths():
    app = QApplication.instance() or QApplication([])
    archive = {
        **_item("archive").to_dict(), "status": "moved",
        "recovery_note": "含其他文件的目标目录已保留",
    }
    legacy = {**_item("directory").to_dict(), "key": "legacy", "status": "moved"}
    legacy.pop("unit_type")
    records = [{
        "path": "C:/history/organize-synthetic.json", "created_at": "2026-12-05T00:00:00",
        "status": "completed", "moved": 2, "can_undo": True,
        "items": [archive, legacy],
    }]
    dialog = OrganizeHistoryDialog(records)
    assert dialog.detail_table.item(0, 3).toolTip() == archive["source_path"]
    assert dialog.detail_table.item(0, 4).toolTip() == archive["target_path"]
    assert archive["recovery_note"] in dialog.detail_table.item(0, 5).text()
    assert dialog.detail_table.item(1, 3).toolTip() == legacy["source_folder"]
    assert dialog.detail_table.item(1, 4).toolTip() == legacy["target_folder"]
    dialog.record_search.setText("individual.zip")
    app.processEvents()
    assert dialog.records_table.rowCount() == 1
    dialog.detail_search.setText("individual.zip")
    app.processEvents()
    assert dialog.detail_table.rowCount() == 2
