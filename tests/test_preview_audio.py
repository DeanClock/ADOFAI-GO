"""本地试听控件的合成无头回归，不创建或播放真实音频。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QIODevice
from PySide6.QtWidgets import QApplication

from adofai_publisher.ui import preview_audio
from adofai_publisher.ui.preview_audio import AudioPreview


class _Signal:
    def __init__(self) -> None:
        self.slots = []

    def connect(self, slot) -> None:
        self.slots.append(slot)

    def emit(self, *args) -> None:
        for slot in list(self.slots):
            slot(*args)


class _Device:
    def __init__(self, null: bool = False) -> None:
        self._null = null

    def isNull(self) -> bool:
        return self._null


class _AudioOutput:
    def __init__(self, parent=None, *, null_device: bool = False) -> None:
        self.parent = parent
        self.null_device = null_device
        self.volumes: list[float] = []
        self.deleted = False

    def device(self):
        return _Device(self.null_device)

    def setVolume(self, volume: float) -> None:
        self.volumes.append(float(volume))

    def deleteLater(self) -> None:
        self.deleted = True


class _Player:
    def __init__(self, parent=None) -> None:
        self.parent = parent
        self.positionChanged = _Signal()
        self.mediaStatusChanged = _Signal()
        self.errorOccurred = _Signal()
        self.playbackStateChanged = _Signal()
        self.audio_output = None
        self.source_device = None
        self.positions: list[int] = []
        self._position = 0
        self.play_calls = 0
        self.stop_calls = 0
        self.deleted = False
        self.error_string = ""
        self.emit_playing_on_play = True

    def setAudioOutput(self, output) -> None:
        self.audio_output = output

    def setSourceDevice(self, device) -> None:
        self.source_device = device

    def setPosition(self, position: int) -> None:
        self.positions.append(int(position))
        self._position = int(position)

    def position(self) -> int:
        return self._position

    def play(self) -> None:
        self.play_calls += 1
        if self.emit_playing_on_play:
            self.playbackStateChanged.emit("PlayingState")

    def stop(self) -> None:
        self.stop_calls += 1

    def deleteLater(self) -> None:
        self.deleted = True


class _File:
    def __init__(self, path: str) -> None:
        self.path = path
        self.open_mode = None
        self.opened = False
        self.closed = False
        self.open_result = True
        self.error_text = ""

    def open(self, mode) -> bool:
        self.open_mode = mode
        self.opened = bool(self.open_result)
        return self.opened

    def close(self) -> None:
        self.closed = True

    def errorString(self) -> str:
        return self.error_text

    def deleteLater(self) -> None:
        pass


class _Multimedia:
    def __init__(self) -> None:
        self.null_devices = False
        self.outputs: list[_AudioOutput] = []
        self.players: list[_Player] = []

        owner = self

        class AudioOutput(_AudioOutput):
            def __init__(self, parent=None) -> None:
                super().__init__(parent, null_device=owner.null_devices)
                owner.outputs.append(self)

        class Player(_Player):
            def __init__(self, parent=None) -> None:
                super().__init__(parent)
                owner.players.append(self)

        self.QAudioOutput = AudioOutput
        self.QMediaPlayer = Player


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication([])
    yield application
    application.processEvents()


@pytest.fixture
def track_factory(tmp_path):
    created: list[Path] = []

    def make(name: str = "synthetic-audio.bin", data: bytes = b"synthetic") -> Path:
        path = tmp_path / name
        path.write_bytes(data)
        created.append(path)
        return path

    return make


@pytest.fixture
def media(monkeypatch):
    fake = _Multimedia()
    files: list[_File] = []
    loads: list[bool] = []

    def load():
        loads.append(True)
        return fake

    def make_file(path: str) -> _File:
        device = _File(path)
        files.append(device)
        return device

    monkeypatch.setattr(preview_audio, "_load_qt_multimedia", load)
    monkeypatch.setattr(preview_audio, "QFile", make_file)
    fake.loads = loads
    fake.files = files
    return fake


@pytest.fixture
def instant_fade(monkeypatch):
    monkeypatch.setattr(preview_audio, "animations_enabled", lambda: False)


def _finish_fade(widget: AudioPreview) -> None:
    for _ in range(30):
        if widget._fade_mode is None:
            break
        widget._tick_fade()
    assert widget._fade_mode is None


def test_layout_is_compact_single_row_and_never_loads_eagerly(app, media, track_factory):
    widget = AudioPreview()
    assert widget.height() == 36
    assert widget.minimumSizeHint().width() <= 260
    widget.resize(260, 36)
    widget.show()
    app.processEvents()
    for child in (
        widget.play_button,
        widget.time_label,
        widget.progress_bar,
        widget.volume_label,
        widget.volume_slider,
    ):
        geometry = child.geometry()
        assert geometry.left() >= 0 and geometry.right() < widget.width()
        assert geometry.top() >= 0 and geometry.bottom() < widget.height()
    assert widget.play_button.isEnabled() is False
    assert widget.time_label.text() == "未选择曲目"
    assert widget.volume_slider.value() == 70
    assert widget.volume_slider.accessibleName() == "试听音量"
    source = track_factory()
    widget.set_track(source, start=2.5, duration=4.0)
    assert widget.play_button.isEnabled()
    assert widget.time_label.text() == "0:00/0:04"
    assert widget.progress_bar.maximum() == 4000
    assert widget._player is None and widget._audio_output is None and widget._file is None
    assert media.loads == []
    widget.close()


def test_play_uses_local_qfile_and_stops_at_segment_end(
    app, media, track_factory, instant_fade
):
    widget = AudioPreview()
    source = track_factory()
    widget.set_track(source, start=2.5, duration=4.0)
    widget.play_button.click()
    app.processEvents()

    assert len(media.loads) == 1
    assert len(media.players) == 1 and len(media.outputs) == 1
    player = media.players[0]
    output = media.outputs[0]
    device = media.files[0]
    assert player.source_device is device
    assert device.open_mode == QIODevice.OpenModeFlag.ReadOnly
    assert Path(device.path) == source
    assert player.audio_output is output
    assert player.positions and all(pos == 2500 for pos in player.positions)
    assert player.play_calls == 1
    assert output.volumes[-1] == pytest.approx(0.7)
    assert widget.is_playing and widget.play_button.text() == "停止"

    player._position = 3499
    player.positionChanged.emit(3499)
    assert widget.progress_bar.value() == 999
    assert widget.time_label.text() == "0:00/0:04"

    player._position = 6500
    player.positionChanged.emit(6500)
    assert not widget.is_playing and widget.play_button.text() == "播放"
    assert widget.progress_bar.value() == 4000
    assert widget.time_label.text() == "0:04/0:04"
    assert player.stop_calls == 1 and device.closed
    assert player.deleted and output.deleted
    widget.close()


def test_media_end_signal_also_stops_at_segment_end(
    app, media, track_factory, instant_fade
):
    widget = AudioPreview()
    widget.set_track(track_factory(), duration=3.0)
    widget.play_button.click()
    player = media.players[0]
    player.mediaStatusChanged.emit("EndOfMedia")
    assert not widget.is_playing
    assert widget.time_label.text() == "0:03/0:03"
    assert player.stop_calls == 1


def test_fade_in_and_track_switch_fade_out_without_autoplay(
    app, media, track_factory, monkeypatch
):
    monkeypatch.setattr(preview_audio, "animations_enabled", lambda: True)
    widget = AudioPreview()
    first = track_factory("first.bin")
    second = track_factory("second.bin")
    widget.set_track(first, duration=5)
    widget.volume_slider.setValue(60)
    widget.play_button.click()
    player = media.players[0]
    output = media.outputs[0]
    assert output.volumes[-1] == pytest.approx(0.0)
    assert widget._fade_mode == "in" and widget._fade_timer.isActive()
    widget._tick_fade()
    widget._tick_fade()
    assert 0.0 < output.volumes[-1] < 0.6
    _finish_fade(widget)
    assert output.volumes[-1] == pytest.approx(0.6)
    assert not widget._fade_timer.isActive()

    widget.set_track(second, duration=9)
    assert widget.path == second
    assert not widget.is_playing and widget.play_button.text() == "播放"
    assert widget.time_label.text() == "0:00/0:09"
    assert widget._fade_mode == "out" and player.stop_calls == 0
    assert len(media.players) == 1
    # 旧声部淡出期间出错只应释放旧后端，不能把新曲目变成错误页。
    player.errorOccurred.emit("FormatError", "stale fade error")
    assert widget.path == second and widget.error_message is None
    assert widget.play_button.isEnabled()
    assert player.stop_calls == 1 and media.files[0].closed
    assert widget._fade_mode is None
    widget.play_button.click()
    _finish_fade(widget)
    player = media.players[-1]
    output = media.outputs[-1]
    assert widget.is_playing

    widget.set_track(first, duration=5)
    assert widget._fade_mode == "out" and player.stop_calls == 0
    widget._tick_fade()
    assert 0.0 < output.volumes[-1] < 0.6
    _finish_fade(widget)
    assert output.volumes[-1] == pytest.approx(0.0)
    assert player.stop_calls == 1 and media.files[-1].closed
    assert len(media.players) == 2 and len(media.loads) == 2
    widget.close()


def test_rapid_switching_never_leaves_old_audio_or_stale_signals(
    app, media, track_factory, monkeypatch
):
    monkeypatch.setattr(preview_audio, "animations_enabled", lambda: True)
    widget = AudioPreview()
    first = track_factory("first.bin")
    second = track_factory("second.bin")
    third = track_factory("third.bin")
    widget.set_track(first, duration=5)
    widget.play_button.click()
    _finish_fade(widget)
    old_player = media.players[0]

    widget.set_track(second, duration=6)
    assert widget._fade_mode == "out"
    widget.set_track(third, duration=7)
    assert old_player.stop_calls == 1 and media.files[0].closed
    assert widget._fade_mode is None
    assert widget.path == third and not widget.is_playing
    assert len(media.players) == 1

    widget.play_button.click()
    assert len(media.players) == 2
    new_player = media.players[1]
    _finish_fade(widget)
    old_player._position = 500
    old_player.positionChanged.emit(500)
    old_player.errorOccurred.emit("FormatError", "stale old backend")
    assert widget.is_playing and widget.error_message is None
    assert widget.progress_bar.value() == 0 and widget.play_button.text() == "停止"

    # 新曲目淡入或淡出途中再次按下播放，会先立即停掉旧声部再启动。
    widget.set_track(first, duration=4)
    assert widget._fade_mode == "out"
    widget.play_button.click()
    assert new_player.stop_calls == 1
    assert len(media.players) == 3 and media.players[2].play_calls == 1
    _finish_fade(widget)
    assert widget.is_playing
    widget.close()


def test_stop_hide_parent_hide_and_close_stop_immediately(
    app, media, track_factory, instant_fade
):
    host = preview_audio.QWidget()
    widget = AudioPreview(host)
    host.resize(300, 60)
    widget.setGeometry(10, 10, 260, 36)
    host.show()
    app.processEvents()
    widget.set_track(track_factory(), duration=10)

    widget.play_button.click()
    player = media.players[0]
    widget.stop()
    assert player.stop_calls == 1 and media.files[0].closed
    assert widget.progress_bar.value() == 0 and not widget.is_playing

    widget.play_button.click()
    player = media.players[1]
    widget.hide()
    assert player.stop_calls == 1 and media.files[1].closed
    assert not widget.is_playing and widget.progress_bar.value() == 0
    widget.show()
    app.processEvents()

    widget.play_button.click()
    player = media.players[2]
    host.hide()
    app.processEvents()
    assert player.stop_calls == 1 and media.files[2].closed
    host.show()
    app.processEvents()

    widget.play_button.click()
    player = media.players[3]
    widget.close()
    assert player.stop_calls == 1 and media.files[3].closed


def test_no_device_is_visible_and_retry_recovers(
    app, media, track_factory, monkeypatch
):
    monkeypatch.setattr(preview_audio, "animations_enabled", lambda: False)
    widget = AudioPreview()
    widget.set_track(track_factory(), duration=5)
    media.null_devices = True
    widget.play_button.click()
    assert not widget.is_playing and not media.players
    assert widget.play_button.isEnabled()
    assert widget.time_label.text() == "无可用音频设备"
    assert widget.time_label.property("tone") == "bad"
    assert widget.progress_bar.isHidden()
    assert "音频输出设备" in widget.time_label.toolTip()
    assert widget.error_message and "音频输出设备" in widget.error_message
    assert media.outputs[0].deleted

    media.null_devices = False
    widget.play_button.click()
    assert widget.is_playing and widget.error_message is None
    assert widget.time_label.text() == "0:00/0:05"
    assert len(media.players) == 1
    widget.close()


@pytest.mark.parametrize(
    ("error_name", "expected"),
    [
        ("FormatError", "音频解码失败"),
        ("ResourceError", "音频资源错误"),
        ("AccessDeniedError", "无法读取音频"),
        ("NetworkError", "不支持网络音频"),
    ],
)
def test_decode_and_backend_errors_are_explicit_and_releasable(
    app, media, track_factory, instant_fade, error_name, expected
):
    widget = AudioPreview()
    widget.set_track(track_factory(), duration=5)
    widget.play_button.click()
    player = media.players[0]
    output = media.outputs[0]
    device = media.files[0]
    player.errorOccurred.emit(error_name, "synthetic detail")
    assert not widget.is_playing and widget.play_button.text() == "播放"
    assert widget.play_button.isEnabled()
    assert widget.time_label.text() == expected
    assert "synthetic detail" in widget.time_label.toolTip()
    assert widget.time_label.property("tone") == "bad"
    assert not widget.progress_bar.isVisible()
    assert player.stop_calls == 1 and device.closed and output.deleted


def test_invalid_media_status_reports_decode_failure(
    app, media, track_factory, instant_fade
):
    widget = AudioPreview()
    widget.set_track(track_factory(), duration=5)
    widget.play_button.click()
    media.players[0].mediaStatusChanged.emit("InvalidMedia")
    assert widget.time_label.text() == "音频解码失败"
    assert media.players[0].stop_calls == 1
    assert not widget.is_playing


def test_missing_plugin_file_open_and_play_exception_are_feedback(
    app, media, track_factory, instant_fade, monkeypatch
):
    widget = AudioPreview()
    widget.set_track(track_factory(), duration=5)

    monkeypatch.setattr(
        preview_audio,
        "_load_qt_multimedia",
        lambda: (_ for _ in ()).throw(ImportError("synthetic multimedia missing")),
    )
    widget.play_button.click()
    assert widget.time_label.text() == "音频组件不可用"
    assert "synthetic multimedia missing" in widget.time_label.toolTip()

    monkeypatch.setattr(preview_audio, "_load_qt_multimedia", lambda: media)
    original_factory = preview_audio.QFile
    bad_file = _File("bad")
    bad_file.open_result = False
    bad_file.error_text = "synthetic open denied"
    monkeypatch.setattr(preview_audio, "QFile", lambda path: bad_file)
    widget.play_button.click()
    assert widget.time_label.text() == "无法读取音频"
    assert "synthetic open denied" in widget.time_label.toolTip()

    monkeypatch.setattr(preview_audio, "QFile", original_factory)
    output_count = len(media.outputs)
    player_count = len(media.players)

    # 下一个假播放器通过实例方法注入故障。
    original_audio_output = media.QAudioOutput
    original_media_player = media.QMediaPlayer

    class FailingOutput(_AudioOutput):
        def __init__(self, parent=None):
            super().__init__(parent)
            media.outputs.append(self)

    class FailingPlayer(_Player):
        def __init__(self, parent=None):
            super().__init__(parent)
            media.players.append(self)

        def play(self):
            raise RuntimeError("synthetic play failure")

    media.QAudioOutput = FailingOutput
    media.QMediaPlayer = FailingPlayer
    try:
        widget.play_button.click()
    finally:
        media.QAudioOutput = original_audio_output
        media.QMediaPlayer = original_media_player
    assert widget.time_label.text() == "无法开始播放"
    assert "synthetic play failure" in widget.time_label.toolTip()
    assert len(media.outputs) == output_count + 1
    assert len(media.players) == player_count + 1
    assert media.players[-1].stop_calls == 1
    assert not widget.is_playing


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("remote", "仅支持本地音频"),
        ("unc", "仅支持本地音频"),
        ("playlist", "不支持播放列表"),
        ("missing", "找不到音频文件"),
        ("relative", "仅支持本地音频"),
        ("bad_range", "无效试听范围"),
    ],
)
def test_unsafe_or_invalid_sources_are_rejected_without_backend(
    app, media, track_factory, kind, expected
):
    widget = AudioPreview()
    if kind == "remote":
        path = Path("https://example.invalid/audio.mp3")
    elif kind == "unc":
        path = Path(r"\\synthetic-server\share\audio.mp3")
    elif kind == "playlist":
        path = track_factory("synthetic.m3u8")
    elif kind == "missing":
        path = Path.cwd() / "definitely-missing-synthetic-audio.bin"
    elif kind == "relative":
        path = Path("relative-synthetic-audio.bin")
    else:
        path = track_factory()
    widget.set_track(path, start=0, duration=0 if kind == "bad_range" else 5)
    assert widget.time_label.text() == expected
    assert widget.play_button.isEnabled() is False
    assert widget.path is None
    assert media.loads == [] and media.players == []
    assert widget.progress_bar.isHidden()


def test_set_track_none_and_slider_volume_update_live(
    app, media, track_factory, instant_fade
):
    widget = AudioPreview()
    widget.set_track(track_factory(), duration=8)
    widget.volume_slider.setValue(35)
    widget.play_button.click()
    output = media.outputs[0]
    assert output.volumes[-1] == pytest.approx(0.35)
    widget.volume_slider.setValue(80)
    assert output.volumes[-1] == pytest.approx(0.8)
    assert "80%" in widget.volume_slider.toolTip()

    widget.set_track(None)
    assert widget.path is None and not widget.is_playing
    assert widget.play_button.isEnabled() is False
    assert widget.time_label.text() == "未选择曲目"
    assert media.players[0].stop_calls == 1
    assert widget.progress_bar.value() == 0
