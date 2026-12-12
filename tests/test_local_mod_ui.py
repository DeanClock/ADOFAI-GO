"""只使用合成路径，不执行真实安装。"""
import os
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.ui.chart_library import ChartLibraryPage
from adofai_publisher.ui.umm_page import UmmPage
from adofai_publisher.workers import UmmActionWorker


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def page(app, tmp_path):
    settings = Settings(tmp_path / "synthetic.json")
    settings.set("umm_game_dir", str(tmp_path / "Game"))
    widget = UmmPage(settings)
    yield widget
    widget.close()


def test_match_menu_is_connected(app):
    library = ChartLibraryPage()
    events = []
    library.batchBindRequested.connect(lambda: events.append(True))
    actions = {a.text(): a for a in library.local_tools_menu.actions()}
    actions["批量匹配TUF编号"].trigger()
    assert events == [True]
    library.close()


def test_mod_card_fits_scroll_area_and_keeps_version_prefix(app, page):
    page.resize(780, 640)
    page.show()
    app.processEvents()
    area = page.stack.widget(0)
    card = page.mods_card
    for width in (780, 1150, 660):
        page.resize(width, 640)
        # 跨过自适应断点后，布局重排和滚动条范围在后续事件中更新。
        for _ in range(5):
            app.processEvents()
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        app.processEvents()
        button = card.install_button
        assert button.visibleRegion().boundingRect() == button.rect()
        assert card.geometry().right() < area.viewport().width()
    assert page._mod_meta({"version": "v26w46b"}) == "v26w46b"


@pytest.mark.parametrize("folder", [False, True])
def test_pick_confirm_cancel_and_busy(page, tmp_path, monkeypatch, folder):
    path = str(tmp_path / ("本地模组" if folder else "本地模组.zip"))
    if folder:
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: path)
    else:
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (path, ""))
    sent = []
    page.actionRequested.connect(lambda *args: sent.append(args))
    button = page.mods_card.install_button
    assert button.text() == "安装本地mod"
    action = button.menu().actions()[int(folder)]
    def respond(box):
        assert box.defaultButton() == box.button(QMessageBox.StandardButton.Cancel)
        assert path in box.text()
        if confirm:
            next(b for b in box.buttons() if b.text() == "信任并安装").click()
        else:
            box.defaultButton().click()
    monkeypatch.setattr(QMessageBox, "exec", respond)
    confirm = False
    action.trigger()
    assert not sent
    confirm = True
    action.trigger()
    assert sent == [("install_local_mod", {"source_path": path, "game_dir": str(tmp_path / "Game")})]
    assert not button.isEnabled()
    page._confirm_local_mod(path)
    assert len(sent) == 1
    page.set_action_busy(False)
    page.show_action_result("install_local_mod", sent[0][1], {"id": "Example"})
    assert button.isEnabled() and "Example 已安装" in page.mods_result.text()


def test_card_drop_copy_only(app, page, tmp_path, monkeypatch):
    url = QUrl.fromLocalFile(str(tmp_path / "Demo.zip"))
    card = page.mods_card
    mime = QMimeData()
    paths = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: box.defaultButton().click())
    card.sourceDropped.connect(paths.append)
    for urls, allowed, accepted in [
        ([url, url], Qt.CopyAction, False),
        ([QUrl("https://example.invalid/demo.zip")], Qt.CopyAction, False),
        ([url], Qt.MoveAction, False),
        ([url], Qt.CopyAction | Qt.MoveAction, True),
    ]:
        mime.setUrls(urls)
        args = (allowed, mime, Qt.LeftButton, Qt.ShiftModifier)
        enter = QDragEnterEvent(QPointF(4, 4), *args)
        card.dragEnterEvent(enter)
        assert enter.isAccepted() == accepted
        drop = QDropEvent(QPointF(4, 4), *args)
        card.dropEvent(drop)
        assert drop.isAccepted() == accepted
        if accepted:
            assert drop.dropAction() == Qt.CopyAction
        app.processEvents()
    assert paths == [url.toLocalFile()]
    page.set_action_busy(True)
    enter = QDragEnterEvent(QPointF(4, 4), *args)
    card.dragEnterEvent(enter)
    assert not enter.isAccepted()


def test_worker_uses_confirmed_target(page, tmp_path, monkeypatch):
    from adofai_publisher import local_mod
    seen = []
    def install(settings, source):
        seen.append((settings.get("umm_game_dir"), source))
        return {"id": "Demo"}
    monkeypatch.setattr(local_mod, "install_local_mod", install)
    game = str(tmp_path / "Confirmed")
    source = tmp_path / "Demo.zip"
    worker = UmmActionWorker(page.settings, "install_local_mod",
                             {"game_dir": game, "source_path": str(source)})
    assert worker._dispatch()["id"] == "Demo"
    assert seen == [(game, Path(source))]
    assert page.settings.get("umm_game_dir") != game


def test_install_samples_refresh_and_reject_duplicate(page, tmp_path, monkeypatch):
    from adofai_publisher import umm
    from tools.preview_local_mod import create_samples

    monkeypatch.setattr(umm, "default_game_dir", lambda: None)
    monkeypatch.setattr(umm, "umm_installer_source", lambda _: None)
    game = tmp_path / "Game"
    game.mkdir()
    (game / umm.GAME_EXE).touch()
    samples = create_samples(tmp_path)
    for name, expected in [("文件夹示例", "FolderDemo"), ("压缩包示例.zip", "ZipDemo"),
                            ("无效示例.zip", None), ("压缩包示例.zip", None)]:
        payload = {"source_path": str(samples / name), "game_dir": str(game)}
        worker = UmmActionWorker(page.settings, "install_local_mod", payload)
        results, errors = [], []
        worker.finished.connect(lambda action, result: results.append(result))
        worker.failed.connect(errors.append)
        worker.run()
        if expected:
            assert not errors, errors
            assert results[0]["id"] == expected
            page.show_action_result(worker.action, payload, results[0])
            assert expected in page.mods_result.text()
            assert results[0]["warnings"][0] in page.mods_result.text()
        else:
            assert errors and not results
            page.show_action_error(worker.action, errors[0])
            assert errors[0] in page.mods_result.text()
    mods = {m["id"]: m["display_name"] for m in umm.list_mods(page.settings)}
    assert mods == {"FolderDemo": "文件夹示例", "ZipDemo": "压缩包示例"}


@pytest.mark.skipif(os.name != "nt", reason="Windows 目录联接")
@pytest.mark.parametrize("location", ["source", "child", "mods", "game"])
def test_worker_refuses_junctions(page, tmp_path, location):
    import _winapi
    from adofai_publisher import umm
    from tools.preview_local_mod import create_samples

    game = tmp_path / "Game"
    game.mkdir()
    (game / umm.GAME_EXE).touch()
    source = create_samples(tmp_path) / "文件夹示例"
    outside = tmp_path / "outside"
    outside.mkdir()
    link, target = {
        "source": (tmp_path / "linked-source", source),
        "child": (source / "linked-assets", outside),
        "mods": (game / "Mods", outside),
        "game": (tmp_path / "linked-game", game),
    }[location]
    _winapi.CreateJunction(str(target), str(link))
    assert link.lstat().st_file_attributes & 0x400
    worker = UmmActionWorker(page.settings, "install_local_mod", {
        "source_path": str(link if location == "source" else source),
        "game_dir": str(link if location == "game" else game),
    })
    errors = []
    worker.failed.connect(errors.append)
    worker.run()
    assert errors and "重解析" in errors[0]
    assert not (game / "Mods" / "FolderDemo").exists()
    assert not list(outside.iterdir())
    assert not list(game.glob(".adofai-local-mod-*"))
