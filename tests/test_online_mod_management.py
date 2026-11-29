"""Online management regressions; no real account, network or game writes."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox
import json
from pathlib import Path
import zipfile
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

from adofai_publisher import adofaitools as api
from adofai_publisher.config import Settings
from adofai_publisher.ui.umm_page import UmmPage


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setattr("adofai_publisher.ui.umm_page.load_token", lambda *_: "test-token")
    app = QApplication.instance() or QApplication([])
    settings = Settings()
    settings.set("auto_check_updates", False)
    (tmp_path / "fake-game").mkdir()
    settings.set("umm_game_dir", str(tmp_path / "fake-game"))
    widget = UmmPage(settings)
    widget._test_app = app
    return widget


def test_tools_login_progress_is_visible_while_waiting(page):
    page.tools_login_button.setEnabled(False)
    page.set_tools_login_progress("正在验证 ADOFAI Tools 登录态…")
    assert page.tools_status.text() == "正在验证 ADOFAI Tools 登录态…"
    assert not page.tools_login_button.isEnabled()
    page.set_tools_login_failed("登录已取消")
    assert page.tools_login_button.isEnabled()


def test_search_enter_refresh_more_keep_applied_query(page):
    calls = []
    page.toolsRefreshRequested.connect(calls.append)
    page.tools_search_input.setText("  lib|test  ")
    QTest.keyClick(page.tools_search_input, Qt.Key.Key_Return)
    first = calls[-1]
    assert first["keyword"] == "lib|test"
    assert first["page"] == 1
    page.set_tools_items({**first, "items": [{"slug": "a"}], "total": 4})
    page.tools_search_input.setText("unsubmitted")
    page._load_more_tools()
    assert calls[-1]["keyword"] == "lib|test"
    assert calls[-1]["page"] == 2
    page.set_tools_items({**calls[-1], "items": [{"slug": "b"}], "total": 4})
    page._refresh_tools()
    assert calls[-1]["keyword"] == "lib|test"
    assert calls[-1]["page"] == 1
    page.tools_search_button.click()
    assert calls[-1]["keyword"] == "unsubmitted"


def test_unknown_total_browse_keeps_load_more_until_empty_page(page):
    calls = []
    page.toolsRefreshRequested.connect(calls.append)
    page._refresh_tools()
    first = calls[-1]
    first_items = [{"slug": f"mod-{i}"} for i in range(100)]
    page.set_tools_items({**first, "items": first_items, "total": 100, "total_known": False})
    assert not page.tools_more_button.isHidden()
    assert page.tools_more_button.isEnabled()
    assert page.tools_more_button.text() == "加载更多"
    assert "100 个资源已加载" in page.tools_scope.text()
    assert "100 / 100" not in page.tools_scope.text()

    page._load_more_tools()
    assert calls[-1]["page"] == 2
    page.set_tools_items({**calls[-1], "items": [{"slug": "mod-extra"}], "total": 1,
                          "total_known": False})
    assert not page.tools_more_button.isHidden()
    assert "101 个资源已加载" in page.tools_scope.text()
    assert "101 / 101" not in page.tools_scope.text()

    page._load_more_tools()
    assert calls[-1]["page"] == 3
    page.set_tools_items({**calls[-1], "items": [], "total": 0, "total_known": False})
    assert page.tools_more_button.isHidden()
    assert len(page._tools_items) == 101


@pytest.mark.parametrize("total_known", [True, False])
def test_known_total_browse_keeps_count_and_retry_semantics(page, total_known):
    calls = []
    page.toolsRefreshRequested.connect(calls.append)
    page._refresh_tools()
    page.set_tools_items({**calls[-1], "items": [{"slug": "a"}], "total": 3,
                          "total_known": total_known})
    assert page.tools_more_button.text() == ("加载更多（还有 2 个）" if total_known else "加载更多")
    assert ("1 / 3" if total_known else "站点未提供总数") in page.tools_scope.text()
    page._load_more_tools()
    failed = calls[-1]
    page.set_tools_error("offline", failed)
    assert page.tools_more_button.text() == "加载更多（重试）"
    assert page.tools_more_button.isEnabled()
    page._load_more_tools()
    assert calls[-1]["page"] == failed["page"]
    page.set_tools_items({**calls[-1], "items": [{"slug": "b"}], "total": 3,
                          "total_known": total_known})
    assert page.tools_more_button.text() == ("加载更多（还有 1 个）" if total_known else "加载更多")
    assert ("2 / 3" if total_known else "站点未提供总数") in page.tools_scope.text()
    page._load_more_tools()
    page.set_tools_items({**calls[-1], "items": [{"slug": "c"}], "total": 3,
                          "total_known": total_known})
    assert page.tools_more_button.isHidden() == total_known
    if not total_known:
        page._load_more_tools()
        page.set_tools_items({**calls[-1], "items": [], "total_known": False})
        assert page.tools_more_button.isHidden()
        assert " / " not in page.tools_scope.text()


def test_stale_list_and_error_do_not_replace_current_query(page, monkeypatch):
    calls = []
    page.toolsRefreshRequested.connect(calls.append)
    page._refresh_tools()
    old = calls[-1]
    page.tools_search_input.setText("new")
    page.tools_search_button.click()
    current = calls[-1]
    page.set_tools_items({**current, "items": [{"slug": "new"}], "total": 1})
    page.set_tools_items({**old, "items": [{"slug": "old"}], "total": 1})
    assert [i["slug"] for i in page._tools_items] == ["new"]
    messages = []
    monkeypatch.setattr(page, "_show_message", lambda *args: messages.append(args))
    page.set_tools_error("stale error", old)
    assert not messages
    assert [i["slug"] for i in page._tools_items] == ["new"]


def test_type_change_clears_query_and_empty_and_failed_page_retry(page, monkeypatch):
    calls = []
    page.toolsRefreshRequested.connect(calls.append)
    page.tools_search_input.setText("x")
    page.tools_search_button.click()
    page.tools_type_combo.setCurrentIndex(1)
    assert calls[-1]["keyword"] == ""
    assert page.tools_search_input.text() == ""
    page.set_tools_items({**calls[-1], "items": [], "total": 0})
    assert page._tools_items == []
    assert not page.tools_empty.isHidden()
    page._refresh_tools()
    page.set_tools_items({**calls[-1], "items": [{"slug": "a"}], "total": 3})
    page._load_more_tools()
    page.set_tools_error("offline", calls[-1])
    page._load_more_tools()
    assert calls[-1]["page"] == 2


def test_detail_request_preserves_identity_and_never_installs(page):
    details, installs = [], []
    page.toolsDetailRequested.connect(details.append)
    page.toolsDownloadRequested.connect(installs.append)
    item = {"slug": "a b", "resource_type": "LIBRARY", "display_name": "Name"}
    row = page._tools_row(item)
    from PySide6.QtWidgets import QPushButton
    next(b for b in row.findChildren(QPushButton) if b.text() == "查看详情并选择版本").click()
    assert details[-1]["slug"] == "a b"
    assert details[-1]["resource_type"] == "LIBRARY"
    assert installs == []


@pytest.mark.parametrize("kind,slug", [("MOD", "../x"), ("MOD", "x/y"), ("BAD", "x"), ("MOD", "https://evil.example")])
def test_detail_rejects_unsafe_identity(kind, slug, monkeypatch):
    monkeypatch.setattr(api, "_get", lambda *a, **k: pytest.fail("unsafe request"))
    with pytest.raises(api.AdofaiToolsError):
        api.mod_detail("token", kind, slug)


def test_detail_encodes_slug_component(monkeypatch):
    seen = []
    monkeypatch.setattr(api, "_get", lambda path, *_: seen.append(path) or {"data": {"slug": "a b?#"}})
    assert api.mod_detail("token", "MOD", "a b?#")["slug"] == "a b?#"
    assert seen == ["/api/mods/MOD/a%20b%3F%23"]


@pytest.mark.parametrize("manifest,selected,equal", [
    ("1.0", "1.0.0", True), ("1.2", "1.10", False),
    ("2.0", "1.9", False), ("", "1.0", False),
    ("1.0-beta", "1.0", False), ("3.4-156", "3.4-157", False),
    ("nightly", "release", False), ("v1.2.3", "1.2.3", True),
])
def test_selected_package_version_identity_only(manifest, selected, equal):
    assert api.same_package_version(manifest, selected) is equal


def test_latest_file_must_not_fall_back_to_unrelated_version():
    result = api.normalize_mod({"latestVersion": {"id": "latest", "versionId": "2.0"}, "versions": [
        {"id": "old", "versionId": "1.0", "files": [{"downloadUrl": "/old", "status": "READY"}]}
    ]})
    assert result["version"] == ""
    assert result["download_url"] == ""


def test_worker_keeps_query_context(monkeypatch):
    from adofai_publisher.workers import AdofaiToolsListWorker
    seen = []
    monkeypatch.setattr(api, "list_mods", lambda token, **kwargs: seen.append(kwargs) or {"items": [], "total": 0})
    worker = AdofaiToolsListWorker("token", "MOD", 3, keyword="foo|bar", request_id=7)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert seen == [{"resource_type": "MOD", "page": 3, "keyword": "foo|bar"}]
    assert results[0]["keyword"] == "foo|bar"
    assert results[0]["request_id"] == 7


def test_manual_replacement_still_requires_confirmation(page, monkeypatch):
    installs = []
    page.toolsDownloadRequested.connect(installs.append)
    item = {"slug": "mod-x", "version": "2.0", "display_name": "X",
            "selected_version_id": "chosen", "download_url": "/chosen"}
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    page._download_tool(item)
    assert not installs
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    page._download_tool(item)
    assert installs == [item]


def _detail():
    return {"slug": "mod-x", "displayName": "X", "description": "<img src='https://invalid/image'>plain",
            "latestVersion": {"id": "new", "versionId": "2.0"}, "versions": [
                {"id": "new", "versionId": "2.0", "versionType": "release", "changelog": "New text",
                 "files": [{"status": "READY", "name": "X.zip", "downloadUrl": "/new"}]},
                {"id": "pre", "versionId": "3.0-beta", "versionType": "author-preview",
                 "files": [{"status": "PENDING", "name": "bad.zip", "downloadUrl": "/pending"},
                           {"status": "READY", "name": "Beta.zip", "downloadUrl": "/beta"}]},
                {"id": "old", "versionId": "1.0", "files": []}]}


def test_detail_channels_versions_and_plain_text_never_auto_install(page):
    from adofai_publisher.ui.online_mod_dialog import OnlineModDialog
    dialog = OnlineModDialog({"slug": "mod-x", "resource_type": "MOD"}, _detail(), [], None, page)
    installs = []
    dialog.installRequested.connect(installs.append)
    assert dialog.description.toPlainText().startswith("<img")
    assert dialog.version_combo.currentData() is None
    assert not dialog.install_button.isEnabled()
    dialog.version_combo.setCurrentIndex(1)
    assert "New text" in dialog.version_text.toPlainText()
    dialog.channel_combo.setCurrentIndex(dialog.channel_combo.findData("author-preview"))
    assert dialog.version_combo.currentData() is None
    assert not dialog.install_button.isEnabled()
    dialog.version_combo.setCurrentIndex(1)
    assert dialog.file_combo.count() == 2  # placeholder + usable file, never PENDING
    assert installs == []
    dialog.file_combo.setCurrentIndex(1)
    dialog.install_button.click()
    assert installs[0]["version"] == "3.0-beta"
    assert installs[0]["download_url"] == "/beta"
    assert installs[0]["version_type"] == "author-preview"


def test_detail_without_channels_explicitly_says_unavailable(page):
    from adofai_publisher.ui.online_mod_dialog import OnlineModDialog
    detail = _detail()
    for version in detail["versions"]:
        version.pop("versionType", None)
    dialog = OnlineModDialog({"slug": "mod-x"}, detail, [], None, page)
    assert "未提供版本类型" in dialog.channel_hint.text()
    assert dialog.channel_combo.findData("stable") == -1


def test_stale_detail_response_and_error_are_ignored(page, monkeypatch):
    requests = []
    page.toolsDetailRequested.connect(requests.append)
    page._open_tool_detail({"slug": "old"})
    old = requests[-1]
    page._open_tool_detail({"slug": "mod-x"})
    page.set_tools_detail({"item": old, "detail": _detail()})
    assert page._tools_detail_dialog is None
    errors = []
    monkeypatch.setattr(page, "_show_message", lambda *a: errors.append(a))
    page.set_tools_detail_error("old error", old)
    assert not errors
    page.set_tools_detail({"item": requests[-1], "detail": _detail()})
    assert page._tools_detail_dialog is not None


def test_detail_error_refreshes_expired_login_status(page, monkeypatch):
    calls = []
    page.toolsDetailRequested.connect(calls.append)
    page._open_tool_detail({"slug": "x"})
    monkeypatch.setattr("adofai_publisher.ui.umm_page.load_token", lambda *_: "")
    page.set_tools_detail_error("请先登录 ADOFAI Tools", calls[-1])
    assert "未登录" in page.tools_status.text()


def test_bindings_persist_scoped_to_game_without_name_guessing(page):
    item = {"slug": "mod-x", "resource_type": "MOD", "display_name": "Foo"}
    mods = [{"id": "Foo", "installed": True, "version": "1.0"}]
    assert api.installed_match(item, mods, {}) is None
    api.bind_installed_mod(page.settings, item, "Foo")
    reloaded = Settings()
    assert api.installed_match(item, mods, api.mod_bindings(reloaded)) == mods[0]
    reloaded.set("umm_game_dir", str(Path(page.settings.get("umm_game_dir")).parent / "another-game"))
    assert api.mod_bindings(reloaded) == {}
    assert api.installed_match({**item, "resource_type": "TOOL"}, mods, {"MOD/mod-x": "Foo"}) is None


def test_installed_manifest_missing_version_not_installer_version(page, tmp_path, monkeypatch):
    source = tmp_path / "manifest"
    source.mkdir()
    (source / "Info.json").write_text(json.dumps({"Id": "Foo"}), encoding="utf-8")
    monkeypatch.setattr("adofai_publisher.umm.list_mods", lambda s: [
        {"id": "Foo", "installed": True, "version": "9.0", "source": str(source)}])
    assert api.installed_mods(page.settings)[0]["version"] == ""


def _game_archive(tmp_path, settings, *, package_id="Foo", package_version="2.0", unsafe=False):
    game = tmp_path / "game"
    game.mkdir()
    (game / "ADOFAI.exe").write_bytes(b"test")
    settings.set("umm_game_dir", str(game))
    target = game / "Mods" / "Foo"
    target.mkdir(parents=True)
    (target / "Info.json").write_text(json.dumps({"Id": "Foo", "Version": "1.0"}), encoding="utf-8")
    (target / "settings.json").write_text("user data", encoding="utf-8")
    (target / "code.dll").write_bytes(b"old")
    archive = tmp_path / "package.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Info.json", json.dumps({"Id": package_id, "Version": package_version}))
        zf.writestr("code.dll", b"new")
        if unsafe:
            zf.writestr("../escape", b"bad")
    return target, archive


@pytest.mark.parametrize("selected", ["0.5", "1.0", "2.0", "3.4-156"])
def test_manual_replacement_archive_preserves_data_and_umm_state(page, tmp_path, selected):
    target, archive = _game_archive(tmp_path, page.settings, package_version=selected)
    result = api.replace_installed_mod(page.settings, "Foo", archive, "1.0", selected)
    assert result["version"] == selected
    assert (target / "code.dll").read_bytes() == b"new"
    assert (target / "settings.json").read_text() == "user data"
    assert not list(target.parent.glob(".online-mod-*"))


@pytest.mark.parametrize("reason", ["id", "changed", "traversal"])
def test_manual_replacement_invalid_archive_or_changed_local_keeps_original(page, tmp_path, reason):
    target, archive = _game_archive(tmp_path, page.settings,
                                    package_id="Other" if reason == "id" else "Foo",
                                    unsafe=reason == "traversal")
    with pytest.raises(Exception):
        api.replace_installed_mod(page.settings, "Foo", archive, "0.5" if reason == "changed" else "1.0", "2.0")
    assert (target / "code.dll").read_bytes() == b"old"
    assert (target / "settings.json").read_text() == "user data"
    assert not (target.parent / "escape").exists()


def test_manual_replacement_failed_commit_restores_original(page, tmp_path, monkeypatch):
    target, archive = _game_archive(tmp_path, page.settings)
    import os
    replace = os.replace
    def fail_new(src, dst):
        if Path(src).name == "merged":
            raise OSError("locked")
        return replace(src, dst)
    monkeypatch.setattr(os, "replace", fail_new)
    with pytest.raises(Exception):
        api.replace_installed_mod(page.settings, "Foo", archive, "1.0", "2.0")
    assert (target / "code.dll").read_bytes() == b"old"
    assert (target / "settings.json").read_text() == "user data"


@pytest.mark.parametrize("selected", ["0.5", "1.0", "2.0"])
def test_manual_replacement_confirmation_local_versions_and_busy_guard(page, monkeypatch, selected):
    local = {"id": "mod-x", "installed": True, "version": "1.0"}
    monkeypatch.setattr(page, "_scan_tools_installed", lambda: setattr(page, "_tools_installed", [local]))
    calls, prompts = [], []
    page.toolsDownloadRequested.connect(calls.append)
    item = {"slug": "mod-x", "resource_type": "MOD", "version": selected,
            "selected_version_id": "chosen", "download_url": "/chosen"}
    def question(*args, **kwargs):
        prompts.append(args)
        return QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", question)
    page._download_tool(item)
    assert not calls and f"1.0 → {selected}" in prompts[0][2]
    assert prompts[0][1] == "手动替换所选版本"
    assert prompts[0][-1] == QMessageBox.StandardButton.No
    assert "完整备份" in prompts[0][2] and "常见配置" in prompts[0][2]
    assert not any(word in prompts[0][2] for word in ("所选版本较新", "比本地旧", "升级", "站点最新"))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    page._download_tool(item)
    assert calls[0]["replace_mod_id"] == "mod-x"
    assert calls[0]["expected_installed_version"] == "1.0"
    page._download_tool(item)
    assert len(calls) == 1
    page.set_tools_download_failed("test error")
    assert not page._tools_download_busy


def test_online_update_detection_removed():
    from adofai_publisher import workers
    assert not hasattr(workers, "AdofaiToolsUpdatesWorker")
    assert not hasattr(api, "compare_mod_versions")


def test_main_window_routes_query_detail_and_stale_auth_failure(page, monkeypatch):
    from adofai_publisher.ui.main_window import MainWindow
    from types import SimpleNamespace
    monkeypatch.setattr("adofai_publisher.ui.main_window.load_token", lambda *_: "test-token")
    jobs = []
    owner = SimpleNamespace(settings=page.settings, umm=page,
                            _start_worker=lambda worker, **callbacks: jobs.append((worker, callbacks)))
    owner._on_adofaitools_list_failed = lambda message, request: MainWindow._on_adofaitools_list_failed(owner, message, request)
    page.toolsRefreshRequested.connect(lambda req: MainWindow._load_adofaitools_mods(owner, req))
    page.tools_search_input.setText("query|data")
    page.tools_search_button.click()
    worker, callbacks = jobs[-1]
    assert worker.keyword == "query|data"
    assert worker.request_id == page._tools_pending["request_id"]
    page.tools_search_input.setText("other")
    page.tools_search_button.click()
    monkeypatch.setattr("adofai_publisher.ui.main_window.clear_token", lambda: pytest.fail("stale must not log out"))
    callbacks["on_failed"]("登录已失效")
    MainWindow._load_adofaitools_detail(owner, {"slug": "mod-x", "resource_type": "MOD"})
    assert jobs[-1][0].item["slug"] == "mod-x"
    assert "check_updates" not in page._tools_pending


def test_download_worker_preserves_selected_version_and_records_real_id(page, tmp_path, monkeypatch):
    from adofai_publisher.workers import AdofaiToolsDownloadWorker
    seen = []
    def download(*args, **kwargs):
        path = args[4] / "file.zip"
        path.write_bytes(b"fake")
        return path
    monkeypatch.setattr(api, "download_mod_file", download)
    monkeypatch.setattr(api, "mod_detail", lambda *a: pytest.fail("selected URL must not resolve latest"))
    def install(settings, mod_id, archive, **kwargs):
        seen.append((mod_id, kwargs["version"]))
        return {"id": "RealId", "source": str(tmp_path / "fake-installed")}
    monkeypatch.setattr("adofai_publisher.umm.install_mod_archive", install)
    item = {"slug": "mod-x", "resource_type": "MOD", "version": "1.0-beta", "download_url": "/beta",
            "selected_version_id": "beta"}
    worker = AdofaiToolsDownloadWorker("test", item, page.settings)
    results, errors = [], []
    worker.finished.connect(results.append)
    worker.failed.connect(errors.append)
    worker.run()
    assert results and not errors
    assert seen == [("mod-x", "1.0-beta")]
    assert api.mod_bindings(page.settings)["MOD/mod-x"] == "RealId"


def test_download_worker_update_uses_safe_replacement(page, tmp_path, monkeypatch):
    from adofai_publisher.workers import AdofaiToolsDownloadWorker
    monkeypatch.setattr(api, "download_mod_file", lambda *a, **k: tmp_path / "mock.zip")
    monkeypatch.setattr("adofai_publisher.umm.install_mod_archive", lambda *a, **k: pytest.fail("update must not ordinary-install"))
    seen = []
    def update(settings, mod_id, archive, old, selected):
        seen.append((mod_id, old, selected))
        return {"id": mod_id, "source": str(tmp_path / "fake-installed")}
    monkeypatch.setattr(api, "replace_installed_mod", update)
    item = {"slug": "mod-x", "resource_type": "MOD", "version": "2.0", "download_url": "/new",
            "replace_mod_id": "RealId", "expected_installed_version": "1.0", "selected_version_id": "chosen"}
    worker = AdofaiToolsDownloadWorker("test", item, page.settings)
    errors = []
    worker.failed.connect(errors.append)
    worker.run()
    assert not errors and seen == [("RealId", "1.0", "2.0")]


def test_worker_freezes_game_destination(page, tmp_path, monkeypatch):
    from adofai_publisher.workers import AdofaiToolsDownloadWorker
    original = page.settings.get("umm_game_dir")
    other = tmp_path / "other-game"
    other.mkdir()
    def download(*a, **k):
        page.settings.set("umm_game_dir", str(other))
        return tmp_path / "fake.zip"
    monkeypatch.setattr(api, "download_mod_file", download)
    destinations = []
    def install(settings, *a, **k):
        destinations.append(settings.get("umm_game_dir"))
        return {"id": "X"}
    monkeypatch.setattr("adofai_publisher.umm.install_mod_archive", install)
    worker = AdofaiToolsDownloadWorker("test", {"slug": "x", "download_url": "/x", "version": "1.0",
                                               "selected_version_id": "chosen"}, page.settings)
    worker.run()
    assert destinations == [original]
    assert api.mod_bindings(page.settings) == {}


def test_no_latest_pointer_does_not_guess_from_version_order():
    detail = _detail()
    detail.pop("latestVersion")
    assert api.normalize_mod(detail)["version"] == ""
    assert api.normalize_mod(detail)["download_url"] == ""


def test_manual_replacement_package_version_must_match_selected_version(page, tmp_path):
    target, archive = _game_archive(tmp_path, page.settings, package_version="0.5")
    with pytest.raises(api.AdofaiToolsError, match="版本"):
        api.replace_installed_mod(page.settings, "Foo", archive, "1.0", "2.0")
    assert (target / "code.dll").read_bytes() == b"old"


def test_manual_replacement_directory_file_conflict_keeps_original(page, tmp_path):
    target, archive = _game_archive(tmp_path, page.settings)
    (target / "Assets").mkdir()
    (target / "Assets" / "data").write_bytes(b"old asset")
    with zipfile.ZipFile(archive, "a") as zf:
        zf.writestr("Assets", b"new file")
    with pytest.raises(api.AdofaiToolsError, match="结构冲突"):
        api.replace_installed_mod(page.settings, "Foo", archive, "1.0", "2.0")
    assert (target / "Assets" / "data").read_bytes() == b"old asset"
    assert (target / "code.dll").read_bytes() == b"old"


def test_manual_replacement_does_not_keep_obsolete_runtime_but_backs_up_all_data(page, tmp_path):
    target, archive = _game_archive(tmp_path, page.settings)
    (target / "obsolete.dll").write_bytes(b"old runtime")
    (target / "unknown-data.bin").write_bytes(b"user unknown format")
    result = api.replace_installed_mod(page.settings, "Foo", archive, "1.0", "2.0")
    assert not (target / "obsolete.dll").exists()
    assert (target / "settings.json").read_text() == "user data"
    backup = Path(result["backup"])
    assert not backup.is_relative_to(target.parent)
    assert (backup / "obsolete.dll").read_bytes() == b"old runtime"
    assert (backup / "unknown-data.bin").read_bytes() == b"user unknown format"


def test_online_ui_has_no_update_entry_filter_or_recommendation(page):
    from PySide6.QtWidgets import QPushButton
    assert not hasattr(page, "tools_check_button")
    assert "updates" not in [page.tools_filter_combo.itemData(i)
                             for i in range(page.tools_filter_combo.count())]
    page._tools_installed = [{"id": "mod-x", "installed": True, "version": "9.0"}]
    row = page._tools_row({"slug": "mod-x", "version": "0.1", "resource_type": "MOD"})
    text = " ".join(w.text() for w in row.findChildren(QLabel) + row.findChildren(QPushButton))
    assert "9.0" in text
    assert not any(word in text for word in ("有更新", "版本相同", "较新", "可靠排序", "下载更新"))
    assert "检查更新" not in page.tools_scope.text()


@pytest.mark.parametrize("local_version", [None, "0.1", "9.0"])
def test_list_install_entry_always_opens_detail_not_latest(page, monkeypatch, local_version):
    from PySide6.QtWidgets import QPushButton
    if local_version:
        page._tools_installed = [{"id": "mod-x", "installed": True, "version": local_version}]
    details, installs = [], []
    page.toolsDetailRequested.connect(details.append)
    page.toolsDownloadRequested.connect(installs.append)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: pytest.fail("list must not confirm latest"))
    row = page._tools_row({"slug": "mod-x", "resource_type": "MOD", "version": "1.0", "download_url": "/latest"})
    actions = [b for b in row.findChildren(QPushButton) if b.text() != "查看详情"]
    assert actions
    actions[0].click()
    assert details[-1]["slug"] == "mod-x"
    assert not installs


def test_detail_requires_explicit_version_and_file_and_resets_on_type_change(page):
    from adofai_publisher.ui.online_mod_dialog import OnlineModDialog
    detail = _detail()
    detail["versions"][-1]["files"] = [{"name": "Old.zip", "status": "READY", "downloadUrl": "/old"}]
    detail["latestVersion"] = {"id": "old", "versionId": "1.0"}
    dialog = OnlineModDialog({"slug": "mod-x"}, detail, [], {"id": "local", "version": "9.0"}, page)
    installs = []
    dialog.installRequested.connect(installs.append)
    assert dialog.version_combo.currentData() is None
    assert dialog.file_combo.currentData() is None
    assert not dialog.install_button.isEnabled()
    assert all("站点最新" not in dialog.version_combo.itemText(i) for i in range(dialog.version_combo.count()))
    # Even the ancient site-latest is available, but never preselected/recommended.
    for version_id in ("old", "new", "pre"):
        index = next(i for i in range(dialog.version_combo.count())
                     if (dialog.version_combo.itemData(i) or {}).get("id") == version_id)
        dialog.version_combo.setCurrentIndex(index)
        assert dialog.file_combo.currentData() is None
        assert not dialog.install_button.isEnabled()
        assert not any(word in dialog.compare_label.text() for word in ("较新", "比本地旧", "排序", "发现"))
        dialog.file_combo.setCurrentIndex(1)
        assert dialog.install_button.isEnabled()
        assert len(installs) == ("old", "new", "pre").index(version_id)
        dialog.install_button.click()
        assert installs[-1]["selected_version_id"] == version_id
    dialog.channel_combo.setCurrentIndex(dialog.channel_combo.findData("release"))
    assert dialog.version_combo.currentData() is None and dialog.file_combo.currentData() is None
    assert not dialog.install_button.isEnabled() and len(installs) == 3


@pytest.mark.parametrize("missing", ["selected_version_id", "version", "download_url"])
def test_worker_refuses_implicit_latest_before_network(page, monkeypatch, missing):
    from adofai_publisher.workers import AdofaiToolsDownloadWorker
    touched = []
    monkeypatch.setattr(api, "mod_detail", lambda *a: touched.append("detail") or _detail())
    monkeypatch.setattr(api, "download_mod_file", lambda *a, **k: touched.append("download"))
    item = {"slug": "mod-x", "version": "2.0", "selected_version_id": "chosen", "download_url": "/chosen"}
    item.pop(missing)
    worker = AdofaiToolsDownloadWorker("test", item, page.settings)
    errors = []
    worker.failed.connect(errors.append)
    worker.run()
    assert errors and not touched
    assert "选择版本和文件" in errors[0]


def test_unselected_page_download_opens_detail_without_confirmation(page, monkeypatch):
    requests, installs = [], []
    page.toolsDetailRequested.connect(requests.append)
    page.toolsDownloadRequested.connect(installs.append)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: pytest.fail("selection required"))
    page._download_tool({"slug": "mod-x", "version": "2.0", "download_url": "/latest"})
    assert requests and not installs


def test_known_detail_url_is_fixed_origin():
    assert api.resource_page_url("MOD", "a b?#") == "https://www.adofaitools.top/#/mods/MOD/a%20b%3F%23"


def test_download_rejects_remote_filename_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr("requests.get", lambda *a, **k: pytest.fail("must reject before network"))
    with pytest.raises(api.AdofaiToolsError):
        api.download_mod_file("token", "MOD", "mod-x", "/download", tmp_path, file_name="../escape.zip")
