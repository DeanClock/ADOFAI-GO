"""三阶段编辑、外观事务与投稿详情的交互回归（全部使用合成资料）。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QBoxLayout

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.ui.pages import HistoryPage, PreviewPage, SettingsPage, WorkspacePage


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-profile"))
    return QApplication.instance() or QApplication([])


@pytest.fixture
def workspace(app, tmp_path):
    page = WorkspacePage(Settings(tmp_path / "settings.json"))
    page.resize(800, 720)
    page.show()
    page.windowHandle().requestActivate()
    app.processEvents()
    yield page
    page.close()
    page.deleteLater()
    app.processEvents()


def _publish_content_height(page):
    """常驻作品区与滚动区共同组成发布内容的可用高度。"""
    height = page.stack_scroll.viewport().height()
    if page.copy_preview.isVisible() and not page.stack_inner.isAncestorOf(page.copy_preview):
        height += page.copy_preview.height()
    return height


def test_stage_navigation_explains_missing_inputs_inline(workspace, app):
    page = workspace
    assert page.current_stage == "video"
    page.next_step()
    assert page.current_stage == "video"
    assert page.navigation_hint.isVisible()
    assert "视频" in page.navigation_hint.text()
    page.draft.video_path = "synthetic.mp4"
    page.next_step()
    assert page.current_stage == "performance"
    page.next_step()
    assert page.current_stage == "performance"
    assert "TUF" in page.navigation_hint.text()
    assert page.search_input.hasFocus()
    page.mode_bili_button.click()
    page.next_step()
    assert page.current_stage == "publish"
    assert len(page.step_bar.steps) == 3


def test_old_step_arguments_select_new_stage_and_region_without_publishing(workspace, app):
    page = workspace
    uploaded = QSignalSpy(page.uploadRequested)
    submitted = QSignalSpy(page.tufRequested)
    for argument, stage in (("1", "video"), ("2", "video"), ("3", "performance"), ("4", "publish"), ("5", "publish")):
        assert page.open_step_argument(argument)
        app.processEvents()
        assert page.current_stage == stage
        assert page.step_one.isVisible()
    assert page.publish_review.isVisible()
    assert page.step_four.isVisible()
    assert uploaded.count() == submitted.count() == 0
    assert not page.open_stage("unknown")


def test_legacy_publish_view_preserves_selection_and_final_snapshot(workspace, app):
    page = workspace
    page.open_step_argument("copy")
    page.title_input.setText("前半 后半")
    page.title_input.setSelection(0, 2)
    page.title_input.setFocus()
    app.processEvents()
    page.set_publish_view("preview")
    page.set_publish_view("edit")
    app.processEvents()
    assert page.title_input.selectedText() == "前半"
    assert page.step_four.isVisible() and page.publish_review.isVisible()
    assert page.copy_preview.isVisible()
    assert page.copy_preview.preview_title.text() == page._snapshot().title
    page.title_input.setText("修改后的最终标题")
    assert page.publish_panel.summary_values["title"].text() == "修改后的最终标题"


def test_snippet_keyboard_focus_keeps_last_editor_selection(workspace, app):
    page = workspace
    page.open_step_argument("copy")
    page.title_input.setText("替换 保留")
    page.title_input.setSelection(0, 2)
    page.title_input.setFocus()
    app.processEvents()
    button = page._snippet_buttons[0]
    button.setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    QTest.keyClick(button, Qt.Key.Key_Space)
    app.processEvents()
    assert page.title_input.text().endswith("保留")
    assert "替换" not in page.title_input.text()
    assert button.text() in page.title_input.text()
    assert page.title_input.hasFocus()


def test_stacked_media_and_publish_controls_fit_compact_width(workspace, app):
    page = workspace
    for stage in ("video", "performance", "publish"):
        page.open_stage(stage)
        app.processEvents()
        assert all(row.direction() == QBoxLayout.Direction.TopToBottom for row in page._responsive_rows)
        assert page.stack_inner.minimumSizeHint().width() <= page.stack_scroll.viewport().width()
    assert page.step_four.isVisible()
    switches = getattr(page, "publish_view_buttons", None)
    assert switches is None or not switches.isVisible()
    assert page.publish_check_summary.isVisible()
    page.publish_jump_button.click()
    app.processEvents()
    assert page.publish_panel.upload_button.isVisible()


def test_workspace_compacts_steps_and_keeps_navigation_at_bottom(workspace, app):
    from PySide6.QtCore import QPoint, QRect

    page = workspace
    assert page.step_bar.height() <= 54
    assert page.step_header.layout().contentsMargins().top() <= 4
    assert page.step_header.layout().contentsMargins().bottom() <= 4

    page.open_stage("publish")
    app.processEvents()
    button_rect = QRect(
        page.next_button.mapTo(page, QPoint()),
        page.next_button.size(),
    )
    assert page.height() - button_rect.bottom() <= 3
    assert _publish_content_height(page) >= 500


@pytest.mark.parametrize(
    ("width", "wraps"),
    ((1280, False), (800, False), (520, True)),
)
def test_publish_mode_group_stays_centered_when_layout_wraps(
    workspace, app, width, wraps
):
    page = workspace
    page.resize(width, 720)
    page.open_stage("video")
    app.processEvents()

    layout = page.step_one.layout()
    widgets = [
        layout.itemAt(index).widget()
        for index in range(layout.count())
        if layout.itemAt(index).widget() is not None
    ]
    rects = [
        QRect(widget.mapTo(page, QPoint()), widget.size())
        for widget in widgets
    ]
    rows = []
    for widget, rect in zip(widgets, rects):
        center_y = rect.center().y()
        for row in rows:
            if abs(center_y - row[0][1].center().y()) <= 1:
                row.append((widget, rect))
                break
        else:
            rows.append([(widget, rect)])
    assert len(rows) > 1 if wraps else len(rows) == 1

    content_center = page.step_two.mapTo(
        page, QPoint(page.step_two.width() // 2, 0)
    ).x()
    for row in rows:
        left = min(rect.left() for _widget, rect in row)
        right = max(rect.right() for _widget, rect in row)
        assert abs((left + right) // 2 - content_center) <= 2
        assert all(widget.isVisible() for widget, _rect in row)
    buttons = {
        page.mode_dual_button,
        page.mode_bili_button,
        page.resume_draft_button,
        page.recent_entries_button,
    }
    assert buttons.issubset(widgets)
    assert all(
        button.focusPolicy() != Qt.FocusPolicy.NoFocus for button in buttons
    )


def test_main_window_workspace_controls_share_size_and_status_spacing(app, tmp_path, monkeypatch):
    """主窗口集成时，工作台导航按钮与状态行文字应紧凑对齐。"""
    from PySide6.QtCore import QPoint, QRect
    from adofai_publisher.ui.main_window import MainWindow

    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-main-window"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    # 此用例验收1100×720布局；固定合成屏幕，避免offscreen默认800px
    # 屏幕的窗口恢复定时器在完整测试序列中把验收窗口缩小。
    from adofai_publisher.ui.window_placement import Rect
    monkeypatch.setattr(MainWindow, "_screen_rects", lambda self: ([Rect(0, 0, 1920, 1080)], 0))
    # 与正式启动一致：原生控件的sizeHint也必须使用应用正文字族，
    # 不能继承前一用例或Qt默认的系统字体（仅QSS无法重置原生度量）。
    from PySide6.QtGui import QFont, QFontDatabase
    from adofai_publisher.main import _load_fonts
    original_font = app.font()
    original_style = app.style().objectName()
    app.setStyle("Fusion")
    _load_fonts()
    families = set(QFontDatabase.families())
    family = next((name for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI")
                   if name in families), "Segoe UI")
    app.setFont(QFont(family, 10))
    settings = Settings(tmp_path / "main-window-settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    try:
        window.resize(1100, 720)
        window.open_page("workspace", stage="publish")
        window.show()
        # 等待窗口恢复与排队的响应式重排完成，验收最终布局。
        for _ in range(10):
            app.processEvents()

        page = window.workspace
        assert window._top_bar_compact
        assert window._top_bar_layout.contentsMargins().top() == 4
        assert page.back_button.size() == page.next_button.size()
        assert page.back_button.size().width() == 96
        assert page.back_button.size().height() == 36
        assert page.step_bar.height() < 54
        assert _publish_content_height(page) >= 550, (
            f"初始可编辑区过小：window={window.size()}, page={page.size()}, "
            f"viewport={page.stack_scroll.viewport().size()}, "
            f"status={window.status_line.height()}/{window.status_line.minimumHeight()}"
        )

        from PySide6.QtGui import QFontMetrics
        from adofai_publisher.ui.theme import role_font

        metrics = QFontMetrics(role_font("caption"))
        slot_width = max(1, page.step_bar.width() // len(page.step_bar.steps) - 8)
        label_height = max(
            metrics.boundingRect(
                QRect(0, 0, slot_width, 1000),
                Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                label,
            ).height()
            for label in page.step_bar.steps
        )
        radius = max(13, metrics.height() // 2 + 4)
        assert page.step_bar.height() >= 2 * radius + 6 + label_height

        next_rect = QRect(page.next_button.mapTo(window, QPoint()), page.next_button.size())
        text_rect = QRect(
            window.status_line.text_label.mapTo(window, QPoint()),
            window.status_line.text_label.size(),
        )
        gap = text_rect.top() - next_rect.bottom() - 1
        assert 0 <= gap <= 4, f"按钮底部到状态文字顶部间距过大：{gap}px"

        # 大字号下仍按最长按钮文字放大共同尺寸，不裁字且不让两颗按钮尺寸分叉。
        from PySide6.QtGui import QFontMetrics

        for scale in (100, 200):
            settings.set("text_scale", scale)
            window._apply_theme()
            app.processEvents()
            assert page.back_button.size() == page.next_button.size(), (
                f"{scale}%字号下导航按钮尺寸不一致："
                f"{page.back_button.width()}×{page.back_button.height()} / "
                f"{page.next_button.width()}×{page.next_button.height()}"
            )
            metrics = QFontMetrics(page.next_button.font())
            assert page.next_button.width() >= metrics.horizontalAdvance(page.next_button.text()) + 18
            assert page.next_button.height() >= metrics.height() + 2
            status_metrics = QFontMetrics(window.status_line.text_label.font())
            log_metrics = QFontMetrics(window.status_line.log_button.font())
            assert window.status_line.text_label.height() >= status_metrics.height()
            assert window.status_line.log_button.height() >= log_metrics.height() + 2
            assert window.status_line.log_button.width() >= (
                log_metrics.horizontalAdvance(window.status_line.log_button.text()) + 16
            )
            if scale == 200:
                assert _publish_content_height(page) >= 400
            next_rect = QRect(page.next_button.mapTo(window, QPoint()), page.next_button.size())
            text_rect = QRect(
                window.status_line.text_label.mapTo(window, QPoint()),
                window.status_line.text_label.size(),
            )
            gap = text_rect.top() - next_rect.bottom() - 1
            assert 0 <= gap <= 4, (
                f"{scale}%字号下按钮到状态文字间距为 {gap}px；"
                f"button={next_rect}, text={text_rect}, status={window.status_line.geometry()}"
            )

        workspace_status_height = window.status_line.height()
        window.open_page("home")
        app.processEvents()
        assert not window._top_bar_compact
        assert window._top_bar_layout.contentsMargins().top() == 14
        assert window.status_line.height() > workspace_status_height
    finally:
        window.close()
        app.processEvents()
        app.setFont(original_font)
        app.setStyle(original_style)


def test_default_publish_stage_starts_at_work_then_jump_is_explicit(workspace, app):
    page = workspace
    page.resize(1080, 820)
    page.open_stage("publish")
    app.processEvents()
    viewport = page.stack_scroll.viewport()
    assert page.stack_scroll.verticalScrollBar().value() == 0
    assert page.step_four.isVisible()
    assert page.publish_review.isVisible()
    for widget in (page.copy_preview.cover_image, page.copy_preview.preview_title):
        rect = QRect(widget.mapTo(page, QPoint()), widget.size())
        assert rect.intersects(page.rect())
    assert page.publish_stage.isAncestorOf(page.copy_preview)
    assert not page.step_four.isAncestorOf(page.copy_preview)
    assert page.copy_preview.mapTo(page, QPoint()).y() < page.step_four.mapTo(page, QPoint()).y()
    assert page.publish_review.isAncestorOf(page.snippet_card)
    assert all(page.copy_preview.checklist.isAncestorOf(value) for value in page.copy_preview.tuf_values.values())
    assert page.publish_stage.isAncestorOf(page.copy_preview.details)
    assert page.publish_stage.isAncestorOf(page.copy_preview.checklist)
    assert not page.step_four.isAncestorOf(page.copy_preview.details)
    assert not page.publish_review.isAncestorOf(page.copy_preview.checklist)
    page.stack_scroll.verticalScrollBar().setValue(0)
    assert page.step_five.parentWidget() is page.publish_stage
    assert not page.publish_review.isAncestorOf(page.publish_panel)
    assert page.publish_check_summary.isVisible()
    assert page.next_button.text() == "独立预览"
    uploaded = QSignalSpy(page.uploadRequested)
    submitted = QSignalSpy(page.tufRequested)
    page.publish_jump_button.click()
    app.processEvents()
    assert page.stack_scroll.verticalScrollBar().value() > 0
    rect = QRect(page.publish_panel.upload_button.mapTo(viewport, QPoint()), page.publish_panel.upload_button.size())
    assert rect.intersects(viewport.rect())
    assert uploaded.count() == submitted.count() == 0
    page.open_stage("publish")
    app.processEvents()
    assert page.stack_scroll.verticalScrollBar().value() == 0


def test_preview_refresh_hides_old_chips_before_deferred_deletion(workspace, app):
    page = workspace
    page.resize(1080, 820)
    page.open_stage("publish")
    preview = page.copy_preview
    preview.refresh(Draft(title="合成标题", tags=["旧标签一", "旧标签二"]))
    app.processEvents()
    old_chips = [preview.preview_tags.itemAt(i).widget() for i in range(preview.preview_tags.count())]
    # 不推进 DeferredDelete：实际连切页面时，待释放标签也必须立即退出绘制。
    preview.refresh(Draft(title="更新标题", tags=["当前标签"]))
    assert all(widget.isHidden() for widget in old_chips)
    app.processEvents()
    current = preview.preview_tags.itemAt(0).widget()
    assert current.isVisible()
    assert current.width() <= preview.width()
    assert current.height() < preview.cover_image.height()
    assert preview.cover_image.width() > 0


def test_manual_bvid_missing_and_invalid_input_show_persistent_inline_reason(workspace, app):
    page = workspace
    page.open_publish_step()
    app.processEvents()
    panel = page.publish_panel
    committed = QSignalSpy(panel.bvidCommitted)
    panel.bv_save.click()
    assert panel.bv_status.isVisible()
    assert "先填写" in panel.bv_status.text()
    assert panel.bv_input.hasFocus()
    panel.bv_input.setText("synthetic-invalid")
    panel.bv_save.click()
    assert "格式不正确" in panel.bv_status.text()
    assert panel.bv_input.selectedText() == "synthetic-invalid"
    assert committed.count() == 0
    panel.bv_input.setText("https://www.bilibili.com/video/BV1xx411c7mD")
    panel.bv_save.click()
    assert committed.count() == 1
    assert committed.at(0)[0] == "BV1xx411c7mD"
    assert panel.bv_status.isHidden()


def test_large_text_keeps_workspace_and_settings_content_within_viewport(app, tmp_path):
    from PySide6.QtGui import QFont
    from adofai_publisher.main import _load_fonts
    from adofai_publisher.ui.theme import apply_appearance, active_theme

    original_font = app.font()
    original_theme = active_theme()
    _load_fonts()
    app.setFont(QFont("Microsoft YaHei UI", 10))
    settings = Settings(tmp_path / "settings.json")
    workspace = WorkspacePage(settings)
    settings_page = SettingsPage(settings)
    try:
        apply_appearance({"theme": original_theme, "text_scale": 200, "reduce_motion": True}, app)
        workspace.resize(800, 720)
        workspace.show()
        workspace.bind_level(LevelInfo(tuf_id=10, song="合成谱面", artist="合成曲师", charter="合成谱师", difficulty="P10"))
        for stage in ("video", "performance", "publish"):
            workspace.open_stage(stage)
            app.processEvents()
            assert workspace.stack_inner.minimumSizeHint().width() <= workspace.stack_scroll.viewport().width(), stage
        workspace.resize(800, 450)
        workspace.open_stage("publish")
        app.processEvents()
        assert workspace.step_one.parentWidget() is workspace.stack_inner
        assert workspace.step_header.parentWidget() is workspace.stack_inner
        assert _publish_content_height(workspace) >= 250
        from PySide6.QtCore import QPoint, QRect
        viewport = workspace.stack_scroll.viewport()
        workspace.stack_scroll.ensureWidgetVisible(workspace.title_input, 0, 0)
        app.processEvents()
        title_rect = QRect(workspace.title_input.mapTo(viewport, QPoint()), workspace.title_input.size())
        assert title_rect.intersects(viewport.rect())
        assert workspace.publish_check_summary.isVisible()
        assert workspace.publish_jump_button.isVisible()
        settings_page.resize(800, 720)
        settings_page.show()
        for tab in settings_page._settings_groups:
            settings_page.show_tab(tab)
            app.processEvents()
            assert settings_page._scroll_area.widget().minimumSizeHint().width() <= settings_page._scroll_area.viewport().width(), tab
    finally:
        workspace.close()
        settings_page.close()
        workspace.deleteLater()
        settings_page.deleteLater()
        apply_appearance({"theme": original_theme, "text_scale": 100, "reduce_motion": False}, app)
        app.setFont(original_font)
        app.processEvents()


def test_standalone_preview_uses_draft_snapshot_and_same_check_fields(app, tmp_path):
    page = PreviewPage(Settings(tmp_path / "settings.json"))
    draft = Draft(title="快照标题", level=LevelInfo(tuf_id=1, song="合成谱面"))
    page.refresh(draft)
    draft.title = "后来修改"
    assert page.copy_preview.preview_title.text() == "快照标题"
    assert page.copy_preview._last_draft.title == "快照标题"
    assert page.issue_list.layout_box.count() > 0
    page.deleteLater()


def test_settings_six_groups_share_unsaved_buffer_and_discard(app, tmp_path):
    page = SettingsPage(Settings(tmp_path / "settings.json"))
    page.text_scale_combo.setCurrentIndex(page.text_scale_combo.findData(150))
    page.background_strength_spin.setValue(35)
    page.title_template.setText("未保存模板")
    for tab in ("appearance", "publishing", "accounts", "game", "obs", "about"):
        assert page.show_tab(tab)
        assert page.collect()["text_scale"] == 150
        assert page.title_template.text() == "未保存模板"
    cancelled = QSignalSpy(page.appearancePreviewCancelled)
    page.discard_changes()
    assert cancelled.count() == 1
    assert not page.is_dirty()
    assert page.collect()["background_strength"] == 20
    page.deleteLater()


def test_background_save_failure_keeps_all_unsaved_values_and_baseline(app, tmp_path, monkeypatch):
    from adofai_publisher.ui import appearance

    page = SettingsPage(Settings(tmp_path / "settings.json"))
    baseline = dict(page._baseline)
    page.background_path_input.setText(str(tmp_path / "broken.png"))
    page.title_template.setText("不应丢失")
    saved = QSignalSpy(page.saved)

    def fail(_path):
        raise appearance.BackgroundError("合成的保存失败")

    monkeypatch.setattr(appearance, "commit_background", fail)
    assert page.save() is False
    assert saved.count() == 0
    assert page._baseline == baseline
    assert page.is_dirty()
    assert page.title_template.text() == "不应丢失"
    assert "合成的保存失败" in page.appearance_status.text()
    assert page.current_tab == "appearance"
    page.deleteLater()


def test_background_preview_then_save_only_emits_managed_path(app, tmp_path):
    source = tmp_path / "synthetic.png"
    image = QImage(40, 30, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.blue)
    assert image.save(str(source))
    settings = Settings(tmp_path / "settings.json")
    page = SettingsPage(settings)
    page.background_path_input.setText(str(source))
    preview = QSignalSpy(page.appearancePreviewRequested)
    saved = QSignalSpy(page.saved)
    assert page.preview_appearance()
    assert preview.count() == 1
    assert saved.count() == 0
    assert settings.get("background_path") == ""
    assert page.save()
    assert saved.count() == 1
    managed = saved.at(0)[0]["background_path"]
    assert managed != str(source)
    assert "isolated-profile" in managed
    assert not page.is_dirty()
    page.deleteLater()


def test_background_thumbnail_selection_clear_discard_and_resize_reuse_decoded_images(app, tmp_path, monkeypatch):
    from adofai_publisher.ui import appearance, pages

    paths = [tmp_path / "saved.png", tmp_path / "selected.png"]
    for path, color in zip(paths, (Qt.GlobalColor.blue, Qt.GlobalColor.red)):
        image = QImage(80, 40, QImage.Format.Format_RGB32)
        image.fill(color)
        assert image.save(str(path))
    settings = Settings(tmp_path / "settings.json")
    settings.set("background_path", str(paths[0]))
    decoded = []
    original_load = appearance.load_background

    def load(path):
        decoded.append(str(path))
        return original_load(path)

    monkeypatch.setattr(appearance, "load_background", load)
    page = SettingsPage(settings)
    page.resize(800, 720)
    page.show()
    assert decoded == [str(paths[0])]
    assert not page.background_thumbnail.pixmap().isNull()
    assert page.background_thumbnail.pixmap().toImage().pixelColor(0, 0) == Qt.GlobalColor.blue
    monkeypatch.setattr(pages.QFileDialog, "getOpenFileName", lambda *_: (str(paths[1]), ""))
    page._browse_background()
    assert not page.background_thumbnail.isHidden()
    assert page.background_thumbnail.pixmap().toImage().pixelColor(0, 0) == Qt.GlobalColor.red
    assert page.preview_appearance()
    for width in (760, 1000, 800):
        page.resize(width, 720)
        page._scroll_area.verticalScrollBar().setValue(100)
        app.processEvents()
    assert decoded == [str(path) for path in paths]
    page.background_clear_button.click()
    assert page.background_thumbnail.pixmap().isNull()
    assert page.background_thumbnail.text() == "未设置背景"
    page.discard_changes()
    assert page.background_path_input.text() == str(paths[0])
    assert page.background_thumbnail.pixmap().toImage().pixelColor(0, 0) == Qt.GlobalColor.blue
    assert decoded == [str(path) for path in paths]
    assert not page.is_dirty()
    page.close()
    page.deleteLater()


@pytest.mark.parametrize("raises", [False, True])
def test_persistence_callback_failure_keeps_form_baseline_and_sends_no_success(app, tmp_path, raises):
    page = SettingsPage(Settings(tmp_path / "settings.json"))
    baseline = dict(page._baseline)
    page.title_template.setText("保存失败后仍保留的模板")
    saved = QSignalSpy(page.saved)
    appearance = QSignalSpy(page.appearance_changed)

    def persist(_values):
        if raises:
            raise OSError("合成的磁盘写入失败")
        return False

    page.persist_settings_callback = persist
    assert page.save() is False
    assert page._baseline == baseline
    assert page.is_dirty()
    assert page.title_template.text() == "保存失败后仍保留的模板"
    assert saved.count() == appearance.count() == 0
    assert "设置未保存" in page.appearance_status.text()
    page.deleteLater()


def test_history_selection_details_enter_and_persistent_failure(app):
    page = HistoryPage()
    page.resize(760, 700)
    page.show()
    records = [{"id": "synth-1", "song": "合成谱面", "title": "合成标题", "status": "failed", "last_error": "合成失败原因", "review_message": "合成审核说明"}]
    page.set_records(records)
    app.processEvents()
    assert "合成失败原因" in page.detail_text.toPlainText()
    assert page.detail_card.isVisible()
    assert page.history_columns.direction() == QBoxLayout.Direction.TopToBottom
    assert page.detail_card.mapTo(page, QPoint()).y() > page.table.mapTo(page, QPoint()).y() + page.table.height()
    page.history_scroll.ensureWidgetVisible(page.detail_load_button, 0, 0)
    app.processEvents()
    assert QRect(page.detail_load_button.mapTo(page.history_scroll.viewport(), QPoint()), page.detail_load_button.size()).intersects(page.history_scroll.viewport().rect())
    assert page.show_details_button.isEnabled()
    loaded = QSignalSpy(page.loadRequested)
    QTest.keyClick(page.table, Qt.Key.Key_Return)
    dialog = page._details_dialog
    assert dialog is not None and dialog.isVisible()
    from PySide6.QtWidgets import QPlainTextEdit, QPushButton
    assert "合成失败原因" in dialog.findChild(QPlainTextEdit, "HistoryDetailText").toPlainText()
    assert dialog.findChild(QPlainTextEdit, "HistoryDetailText").isReadOnly()
    assert loaded.count() == 0
    next(button for button in dialog.findChildren(QPushButton) if button.text() == "载入到工作台").click()
    assert loaded.count() == 1
    assert loaded.at(0)[0]["id"] == "synth-1"
    page.resize(1080, 700)
    app.processEvents()
    assert page.detail_card.isVisible()
    page.table.doubleClicked.emit(page.table.model().index(0, 0))
    assert page._details_dialog is not None
    assert loaded.count() == 1
    page._details_dialog.reject()
    page.set_error("合成同步失败")
    page.search_input.setText("不存在的谱面")
    assert page.failure_label.isVisible()
    assert page.failure_label.text() == "合成同步失败"
    assert not page.detail_load_button.isEnabled()
    assert not page.show_details_button.isEnabled()
    assert page.show_selected_details() is None
    assert not page.detail_card.isVisible()
    page.set_error("")
    assert page.failure_label.isHidden()
    page.close()
    page.deleteLater()
