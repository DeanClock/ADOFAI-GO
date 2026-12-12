"""首页星轨：真实数据口径、溢出记录可达与装饰动效生命周期。"""

import pytest
from math import cos, sin
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

from adofai_publisher.ui.home_page import HomePage
from adofai_publisher.ui.home_observatory import ObservatoryArt
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    application = QApplication.instance() or QApplication([])
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


def populate(page):
    records = [{"title": f"{index} " + "LongUnbrokenSyntheticSong"*8,
                "created_at": "2026-12-12T12:00", "bvid": "BV_SYNTHETIC"}
               for index in range(30)]
    page.set_data(local_count=12, matched_count=4, pending_count=3,
                  submitted_count=1, collection_count=2,
                  recent_records=records, recent_charts=[])
    return records


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("size", [(1280, 860), (960, 640)])
def test_home_long_overflow_records_last_keyboard_activation_and_bounds(app, theme, scale, size):
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    page = HomePage()
    page.resize(*size)
    records = populate(page)
    page.show()
    for _ in range(6):
        app.processEvents()
    assert page.size().width() == size[0]
    assert page.recent_records.count() == 30
    assert page.recent_records.height() == round(210*scale/100)
    assert page.recent_records.verticalScrollBar().maximum() > 0
    assert page.recent_records.horizontalScrollBar().maximum() == 0
    scroll = page.findChild(QScrollArea)
    for card in (page.hero, page.records_card, page.charts_card):
        assert card.geometry().right() < scroll.widget().width()
    assert page.library_orbit.matched == 4
    assert page.library_heading.text() == "已匹配 TUF 编号"
    assert "4 个独立编号" in page.library_summary.text()
    assert "%" not in page.library_summary.text()
    opened = []
    page.recordRequested.connect(opened.append)
    page.recent_records.setCurrentRow(29)
    page.recent_records.scrollToBottom()
    page.recent_records.setFocus()
    QTest.keyClick(page.recent_records, Qt.Key.Key_Return)
    assert opened == [records[-1]]
    page.resize(700, 640)
    app.processEvents()
    page.resize(*size)
    app.processEvents()
    assert page.hero.width() == page.records_card.width() if page._recent_layout.direction() == page._recent_layout.Direction.TopToBottom else page.records_card.width() == page.charts_card.width()
    page.close()
    page.deleteLater()
    app.processEvents()


def test_home_decorative_motion_stops_hidden_minimized_and_reduced(app, monkeypatch):
    monkeypatch.setattr("adofai_publisher.ui.home_observatory.animations_enabled", lambda: True)
    page = HomePage()
    page.resize(1280, 860)
    page.show()
    app.processEvents()

    assert page.observatory._timer.isActive()
    page.hide()
    app.processEvents()
    assert not page.observatory._timer.isActive()
    page.show()
    app.processEvents()
    assert page.observatory._timer.isActive()
    page.showMinimized()
    app.processEvents()
    assert not page.observatory._timer.isActive()
    page.showNormal()
    app.processEvents()
    page.set_appearance({"reduce_motion": True})
    assert not page.observatory._timer.isActive()
    phase = page.observatory._phase
    page.observatory._advance()
    assert page.observatory._phase == phase
    page.close()
    page.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("size", [(360, 216), (680, 270)])
def test_both_bodies_and_trail_follow_the_rotated_rails(app, size):
    art = ObservatoryArt()
    art.resize(*size)
    for elapsed in (0, 7, 35, 48, 120):
        art._motion_seconds = elapsed
        for body in art._BODIES:
            center, rx, ry, rotation = art._orbit_geometry(body[0])
            for angle in (art._body_angle(body), art._body_angle(body)-.38):
                point = art._orbit_point(body[0], angle)-center
                x = point.x()*cos(rotation)+point.y()*sin(rotation)
                y = -point.x()*sin(rotation)+point.y()*cos(rotation)
                assert (x/rx)**2 + (y/ry)**2 == pytest.approx(1)
    art.deleteLater()


def test_orbits_use_elapsed_time_and_pause_without_hidden_time_jump(app, monkeypatch):
    monkeypatch.setattr("adofai_publisher.ui.home_observatory.animations_enabled", lambda: True)
    clock = [100.0]
    monkeypatch.setattr("adofai_publisher.ui.home_observatory.monotonic", lambda: clock[0])
    art = ObservatoryArt()
    art.resize(600, 216)
    art.show()
    app.processEvents()
    initial = [art._orbit_point(body[0], art._body_angle(body)) for body in art._BODIES]
    for value in (100.1, 100.25, 102.0):
        clock[0] = value
        art._advance()
    assert art._motion_seconds == pytest.approx(2)
    assert all(art._orbit_point(body[0], art._body_angle(body)) != point
               for body, point in zip(art._BODIES, initial))
    art.hide()
    clock[0] = 500
    art._advance()
    assert art._motion_seconds == pytest.approx(2)
    art.show()
    app.processEvents()
    clock[0] = 501
    art._advance()
    assert art._motion_seconds == pytest.approx(3)
    art.set_appearance({"reduce_motion": True})
    clock[0] = 900
    art._advance()
    assert art._motion_seconds == pytest.approx(3)
    art.close()
    art.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_orbit_frames_move_with_stable_background_and_clipped_corners(app, theme):
    apply_appearance({"theme": theme, "text_scale": 100}, app)
    art = ObservatoryArt()
    art.resize(600, 216)
    art.set_appearance({"reduce_motion": True})
    art.show()
    app.processEvents()
    first = art.grab().toImage()
    background = art._cache.cacheKey()
    art._motion_seconds = 9
    art.update()
    app.processEvents()
    second = art.grab().toImage()
    assert first != second
    assert background == art._cache.cacheKey()
    # 远山覆盖整个下边缘，两帧不受星体与尾迹影响。
    assert all(first.pixel(x, 210) == second.pixel(x, 210) for x in range(20, 580))
    assert first.pixel(0, 0) == second.pixel(0, 0)
    # 透明画布单独核对尾迹自身移动、低透明度与沿轨道渐隐。
    from PySide6.QtGui import QImage, QPainter
    frames = []
    for elapsed in (0, 9):
        art._motion_seconds = elapsed
        image = QImage(art.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        body = art._BODIES[0]
        art._draw_trail(painter, body[0], art._body_angle(body), "#ffffff")
        painter.end()
        alphas = [image.pixelColor(x, y).alpha() for x in range(image.width())
                  for y in range(image.height())]
        assert 0 < max(alphas) <= 85
        frames.append(image)
    assert frames[0] != frames[1]
    art.close()
    art.deleteLater()
    app.processEvents()
