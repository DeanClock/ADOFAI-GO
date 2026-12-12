"""文案与发布视觉试点回归，只使用临时目录与合成资料。"""

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QGridLayout

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.preflight import PreflightItem
from adofai_publisher.ui.pages import PreviewPage, WorkspacePage


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-profile"))
    return QApplication.instance() or QApplication([])


@pytest.fixture
def workspace(app, tmp_path):
    page = WorkspacePage(Settings(tmp_path / "settings.json"))
    page.resize(1280, 860)
    page.show()
    page.windowHandle().requestActivate()
    page.open_stage("publish")
    app.processEvents()
    yield page
    page.close()
    page.deleteLater()
    app.processEvents()


def _rect(widget, ancestor):
    return QRect(widget.mapTo(ancestor, QPoint()), widget.size())


def _assert_publish_grid(page):
    grid = page.publish_grid
    assert isinstance(grid, QGridLayout)
    widgets = (page.step_four, page.publish_review,
               page.copy_preview.details, page.copy_preview.checklist)
    positions = []
    for widget in widgets:
        index = grid.indexOf(widget)
        assert index >= 0
        positions.append(grid.getItemPosition(index))
    cards = [_rect(widget, page.publish_stage) for widget in (
        page.title_input.parentWidget(), page.snippet_card,
        page.copy_preview.details, page.copy_preview.checklist,
    )]
    if positions[1][1] == 1:
        assert positions == [(0, 0, 1, 1), (0, 1, 1, 1),
                             (1, 0, 1, 1), (1, 1, 1, 1)]
        for left, right in ((cards[0], cards[1]), (cards[2], cards[3])):
            assert left.top() == right.top()
            assert left.bottom() == right.bottom()
            assert left.right() < right.left()
        for upper, lower in ((cards[0], cards[2]), (cards[1], cards[3])):
            assert upper.left() == lower.left()
            assert upper.right() == lower.right()
            assert upper.bottom() < lower.top()
    else:
        assert positions == [(row, 0, 1, 1) for row in range(4)]
        assert all(card.left() == cards[0].left() for card in cards)
        assert all(card.right() == cards[0].right() for card in cards)
        assert all(after.top() > before.bottom() for before, after in zip(cards, cards[1:]))
    return positions, cards


@pytest.mark.parametrize("theme", ("dark", "light"))
@pytest.mark.parametrize("scale", (100, 125))
@pytest.mark.parametrize("size", ((1280, 860), (960, 640)))
def test_publish_hero_and_continuous_editor_fit_main_window(
    app, tmp_path, theme, scale, size
):
    """按真实主窗口尺寸验收，导航占用宽度也参与响应式断点计算。"""
    from adofai_publisher.ui.main_window import MainWindow
    from adofai_publisher.ui.theme import active_theme, apply_appearance, text_scale

    original_font = app.font()
    previous = {
        "theme": active_theme(),
        "text_scale": text_scale(),
        "reduce_motion": getattr(app, "_adofai_reduce_motion", False),
    }
    settings = Settings(tmp_path / "main-settings.json")
    settings.set("auto_check_updates", False)
    settings.set("theme", theme)
    settings.set("text_scale", scale)
    settings.set("reduce_motion", True)
    class PreviewWindow(MainWindow):
        def _enforce_window_visible(self):
            # 离屏平台虚拟屏幕只有 800×800，采用与 preview_ui 相同的固定窗口尺寸。
            pass

    window = PreviewWindow(settings)
    try:
        apply_appearance({"theme": theme, "text_scale": scale, "reduce_motion": True}, app)
        window.setMinimumSize(960, 640)
        window.resize(*size)
        window.show()
        window.open_page("workspace", stage="publish")
        page = window.workspace
        page.title_input.setText("【冰与火之舞】合成谱面 · 双星创作台 P10 通关")
        page.desc_input.setPlainText("合成简介，用于验证连续编辑与实时预览。")
        app.processEvents()

        assert (window.width(), window.height()) == size
        assert page.copy_preview.preview_title.text() == page.title_input.text()
        for widget in (page.copy_preview.cover_image, page.copy_preview.preview_title):
            assert widget.isVisible()
            assert page.rect().contains(_rect(widget, page)), (theme, scale, size, widget.objectName())
        assert not _rect(page.copy_preview.cover_image, page).intersects(
            _rect(page.copy_preview.preview_title, page)
        )
        switches = getattr(page, "publish_view_buttons", None)
        assert switches is None or not switches.isVisible()
        assert page.step_four.isVisible() and page.publish_review.isVisible()
        assert page.publish_review.isAncestorOf(page.snippet_card)
        assert all(page.copy_preview.checklist.isAncestorOf(value) for value in page.copy_preview.tuf_values.values())
        details = page.copy_preview.details
        checklist = page.copy_preview.checklist
        assert not page.step_four.isAncestorOf(details)
        assert not page.publish_review.isAncestorOf(checklist)
        positions, cards = _assert_publish_grid(page)
        assert _rect(page.step_five, page.publish_stage).top() > max(
            cards[2].bottom(), cards[3].bottom()
        )
        assert page.stack_inner.minimumSizeHint().width() <= page.stack_scroll.viewport().width()
        assert page.stack_scroll.horizontalScrollBar().maximum() == 0
        if size == (960, 640):
            assert positions == [(row, 0, 1, 1) for row in range(4)]

        viewport = page.stack_scroll.viewport()
        for widget in (page.title_input, page.tags_input, page.copy_preview.tuf_values["bvid"], page.snippet_card):
            page.stack_scroll.ensureWidgetVisible(widget, 0, 0)
            app.processEvents()
            assert _rect(widget, viewport).intersects(viewport.rect())
        assert page.rect().contains(_rect(page.next_button, page))
        assert page.rect().contains(_rect(page.publish_jump_button, page))
        uploaded = QSignalSpy(page.uploadRequested)
        submitted = QSignalSpy(page.tufRequested)
        page.publish_jump_button.click()
        app.processEvents()
        assert _rect(page.publish_panel.upload_button, viewport).intersects(viewport.rect())
        assert uploaded.count() == submitted.count() == 0
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        apply_appearance(previous, app)
        app.setFont(original_font)
        app.processEvents()


@pytest.mark.parametrize(
    ("items", "stage", "focus_name", "login_count"),
    (
        (
            [
                PreflightItem("cover", "封面", "warn", "建议补封面", "cover"),
                PreflightItem("copy", "文案", "error", "缺少标题", "copy:title"),
            ],
            "publish", "title_input", 0,
        ),
        (
            [
                PreflightItem("copy", "文案", "error", "缺少标签", "copy:tags"),
                PreflightItem("video", "视频", "error", "缺少视频", "video"),
            ],
            "publish", "tags_input", 0,
        ),
        (
            [PreflightItem("cover", "封面", "warn", "建议补封面", "cover")],
            "video", "cover_picker", 0,
        ),
        (
            [PreflightItem("login", "账号", "error", "登录失效", "login")],
            "publish", None, 1,
        ),
        (
            [
                PreflightItem("unlocated", "其他错误", "error", "无定位入口"),
                PreflightItem("copy", "文案", "warn", "建议补简介", "copy:description"),
            ],
            "publish", "desc_input", 0,
        ),
    ),
)
def test_hero_fix_uses_first_actionable_error_then_warning(
    workspace, app, monkeypatch, items, stage, focus_name, login_count
):
    from adofai_publisher.ui import pages

    page = workspace
    monkeypatch.setattr(pages, "build_preflight", lambda *args, **kwargs: items)
    page._refresh_check()
    app.processEvents()
    assert page.preflight_list.items == items
    button = page.copy_preview.fix_button
    assert button.isVisible() and button.isEnabled()
    uploaded = QSignalSpy(page.uploadRequested)
    submitted = QSignalSpy(page.tufRequested)
    login = QSignalSpy(page.loginCheckRequested)
    button.click()
    app.processEvents()
    assert page.current_stage == stage
    if focus_name:
        assert getattr(page, focus_name).hasFocus()
    assert login.count() == login_count
    assert uploaded.count() == submitted.count() == 0


@pytest.mark.parametrize(
    "items",
    (
        [],
        [PreflightItem("ready", "文案", "ok", "已就绪")],
        [PreflightItem("unlocated", "提示", "warn", "无定位入口")],
    ),
)
def test_hero_has_no_active_fix_without_actionable_item(workspace, app, monkeypatch, items):
    from adofai_publisher.ui import pages

    page = workspace
    monkeypatch.setattr(pages, "build_preflight", lambda *args, **kwargs: items)
    page._refresh_check()
    app.processEvents()
    button = page.copy_preview.fix_button
    assert not button.isVisible() or not button.isEnabled()
    assert page.preflight_list.items == items


def test_compact_hero_stays_visible_while_scrolling_and_hides_in_other_stages(workspace, app):
    page = workspace
    page.resize(800, 640)
    app.processEvents()
    hero = page.copy_preview
    assert not page.stack_inner.isAncestorOf(hero)
    initial = _rect(hero, page)
    scrollbar = page.stack_scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0
    scrollbar.setValue(scrollbar.maximum())
    app.processEvents()
    assert _rect(hero, page) == initial
    assert page.rect().contains(_rect(hero.cover_image, page))
    assert page.rect().contains(_rect(hero.preview_title, page))
    for stage in ("video", "performance"):
        page.open_stage(stage)
        app.processEvents()
        assert not hero.isVisible()
    page.open_stage("publish")
    app.processEvents()
    assert hero.isVisible() and page.step_four.isVisible() and page.publish_review.isVisible()


def test_compact_long_title_wraps_and_fix_reveals_field(workspace, app):
    page = workspace
    page.resize(800, 640)
    page.title_input.setText("W" * 80)
    for _ in range(4):
        app.processEvents()
    title = page.copy_preview.preview_title
    assert title.text() == page.title_input.text()
    assert title.height() >= title.heightForWidth(title.width()) > title.fontMetrics().height()
    assert page.stack_scroll.viewport().height() > page.title_input.height()
    for target, widget in (("copy:tags", page.tags_input), ("performance:feeling", page.feeling_input)):
        page._handle_preflight_fix(target)
        for _ in range(4):
            app.processEvents()
        viewport = page.stack_scroll.viewport()
        assert viewport.rect().contains(_rect(widget, viewport))


@pytest.mark.parametrize("width", (1280, 800))
def test_long_copy_scrolls_inside_preview_without_changing_card_heights(workspace, app, width):
    page = workspace
    page.resize(width, 900)
    page.title_input.setText("合成标题")
    page.desc_input.setPlainText("短简介")
    for _ in range(4):
        app.processEvents()
    widgets = (page.title_input.parentWidget(), page.snippet_card,
               page.copy_preview.details, page.copy_preview.checklist)
    heights = [widget.height() for widget in widgets]
    scroll = page.copy_preview.details_scroll
    scroll_height = scroll.height()
    description = "\n".join(f"第 {index:03d} 行合成文案，用于检查预览内部滚动。" for index in range(120))
    page.desc_input.setPlainText(description)
    for _ in range(4):
        app.processEvents()
    assert page.copy_preview.preview_desc.text() == description
    assert scroll.isAncestorOf(page.copy_preview.preview_desc)
    assert [widget.height() for widget in widgets] == heights
    assert scroll.height() == scroll_height
    assert scroll.horizontalScrollBar().maximum() == 0
    bar = scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(0)
    app.processEvents()
    first_rect = _rect(page.copy_preview.preview_desc, scroll.viewport())
    bar.setValue(bar.maximum())
    app.processEvents()
    last_rect = _rect(page.copy_preview.preview_desc, scroll.viewport())
    assert bar.value() == bar.maximum()
    assert last_rect.top() < first_rect.top()
    assert 0 <= last_rect.bottom() < scroll.viewport().height()
    _assert_publish_grid(page)
    page.desc_input.setPlainText("")
    for _ in range(4):
        app.processEvents()
    assert [widget.height() for widget in widgets] == heights
    assert scroll.height() == scroll_height
    assert bar.maximum() == 0


def test_review_fields_keep_live_data_and_standalone_ownership(workspace, app, tmp_path):
    page = workspace
    standalone = PreviewPage(Settings(tmp_path / "preview-settings.json"))
    cover = tmp_path / "synthetic-cover.png"
    image = QImage(640, 360, QImage.Format.Format_RGB32)
    image.fill(0x194C73)
    assert image.save(str(cover))
    values = dict(page.copy_preview.tuf_values)
    try:
        for number in (1, 2):
            draft = Draft(
                title=f"合成标题 {number}",
                description=f"合成简介 {number}",
                tags=[f"合成标签{number}"],
                cover_path=str(cover),
                level=LevelInfo(tuf_id=number, song=f"合成谱面 {number}", difficulty="P10"),
                feeling_rating=f"G{number + 10}",
                bvid="BV1xx411c7mD" if number == 2 else "",
            )
            page.load_draft(draft)
            standalone.refresh(draft)
            app.processEvents()
            assert page.copy_preview.preview_title.text() == draft.title
            assert page.copy_preview.preview_desc.text() == draft.description
            pixmap = page.copy_preview.cover_image.pixmap()
            assert not pixmap.isNull()
            assert abs(pixmap.width() * 9 - pixmap.height() * 16) <= 16
            for key, value in values.items():
                assert page.copy_preview.tuf_values[key] is value
                assert page.copy_preview.checklist.isAncestorOf(value)
                assert value.text() == standalone.copy_preview.tuf_values[key].text()
                assert standalone.copy_preview.isAncestorOf(standalone.copy_preview.tuf_values[key])
            assert draft.level.song in values["level"].text()
            assert values["feeling"].text() == draft.feeling_rating
        page.set_publish_mode("bili_only")
        assert "仅 B 站" in page.copy_preview.tuf_hint.text()
        page.set_publish_mode("dual")
        assert "提交 TUF" in page.copy_preview.tuf_hint.text()
    finally:
        standalone.close()
        standalone.deleteLater()
        app.processEvents()
