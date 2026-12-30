"""本地试听小控件：单行显示、按需加载、只播放本地文件。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFile, QIODevice, QTimer, Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QWidget,
)

from .interactions import animations_enabled, set_tone

_PLAYLIST_SUFFIXES = frozenset(
    {".m3u", ".m3u8", ".pls", ".xspf", ".wpl", ".asx"}
)
_FADE_MS = 160
_FADE_TICK_MS = 16
_PROGRESS_TICK_MS = 40
_DEFAULT_VOLUME = 70


def _load_qt_multimedia():
    """只在首次播放时导入 QtMultimedia。"""
    from PySide6 import QtMultimedia

    return QtMultimedia


def _class_name(value: Any) -> str:
    name = getattr(value, "name", None)
    if name:
        return str(name)
    return str(value).rsplit(".", 1)[-1]


def _format_time(milliseconds: int) -> str:
    seconds = max(0, int(milliseconds)) // 1000
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


class AudioPreview(QWidget):
    """手动播放一小段本地音频，默认静默且不创建媒体后端。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AudioPreview")
        self.setAccessibleName("本地片段试听")
        self.setFixedHeight(36)
        self.setMinimumWidth(232)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._path: Path | None = None
        self._start_ms = 0
        self._segment_ms = 15000
        self._elapsed_ms = 0
        self._volume = _DEFAULT_VOLUME / 100.0
        self._playing = False
        self._player: Any = None
        self._audio_output: Any = None
        self._file: Any = None
        self._gain = 1.0
        self._fade_mode: str | None = None
        self._fade_from_gain = 1.0
        self._fade_elapsed_ms = 0
        self._fade_duration_ms = _FADE_MS
        self._seek_on_playing = False
        self._error_short: str | None = None
        self._error_detail: str | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(5)

        self.play_button = QPushButton("播放", self)
        self.play_button.setObjectName("PrimaryButton")
        self.play_button.setFixedSize(50, 28)
        self.play_button.setStyleSheet("padding: 2px 6px; min-height: 0px;")
        self.play_button.setToolTip("手动试听已选片段（仅本地音频）")
        self.play_button.clicked.connect(self._toggle_playback)
        layout.addWidget(self.play_button, 0, Qt.AlignmentFlag.AlignVCenter)

        # 正常状态显示片段用时；出错时同一标签展开显示明确错误，保持单行。
        self.time_label = QLabel("未选择曲目", self)
        self.time_label.setObjectName("AudioPreviewStatus")
        self.time_label.setMinimumWidth(56)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        time_font = self.time_label.font()
        time_font.setPointSizeF(9.0)
        self.time_label.setFont(time_font)
        self.status_label = self.time_label
        layout.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("AudioPreviewProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setMinimumWidth(24)
        self.progress_bar.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.progress_bar.setAccessibleName("试听片段进度")
        layout.addWidget(self.progress_bar, 1, Qt.AlignmentFlag.AlignVCenter)

        self.volume_label = QLabel("音量", self)
        volume_font = self.volume_label.font()
        volume_font.setPointSizeF(9.0)
        self.volume_label.setFont(volume_font)
        self.volume_label.setToolTip("调整本次本地试听音量")
        layout.addWidget(self.volume_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(_DEFAULT_VOLUME)
        self.volume_slider.setSingleStep(5)
        self.volume_slider.setPageStep(10)
        self.volume_slider.setFixedHeight(22)
        self.volume_slider.setMinimumWidth(34)
        self.volume_slider.setMaximumWidth(44)
        self.volume_slider.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.volume_slider.setAccessibleName("试听音量")
        self.volume_slider.setToolTip(f"试听音量 {_DEFAULT_VOLUME}%")
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        layout.addWidget(self.volume_slider, 0, Qt.AlignmentFlag.AlignVCenter)

        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(_FADE_TICK_MS)
        self._fade_timer.timeout.connect(self._tick_fade)
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(_PROGRESS_TICK_MS)
        self._progress_timer.timeout.connect(self._sync_position)

        self._refresh_ui()

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def error_message(self) -> str | None:
        return self._error_detail

    def set_track(
        self,
        path: Path | None,
        start: float = 0,
        duration: float = 15,
    ) -> None:
        """设置待手动播放的片段；不会打开文件、加载媒体或自动播放。"""
        normalized, problem_short, problem_detail = self._validate_track(
            path, start, duration
        )
        if problem_short is not None:
            self._playing = False
            self._release_backend()
            self._path = None
            self._elapsed_ms = 0
            self._show_error(problem_short, problem_detail or problem_short)
            return

        start_ms, segment_ms = self._timing(start, duration)
        if self._player is not None:
            if self._playing:
                self._playing = False
                self._progress_timer.stop()
                self._begin_fade_out()
            else:
                # 上一次切歌尚在淡出时再次切歌：立即停掉旧声部，避免叠加。
                self._release_backend()

        self._path = normalized
        self._start_ms = start_ms
        self._segment_ms = segment_ms
        self._elapsed_ms = 0
        self._clear_error()
        self._refresh_ui()

    def stop(self) -> None:
        """立即停止并回到片段起点；不触碰待播路径。"""
        self._playing = False
        self._release_backend()
        self._elapsed_ms = 0
        self._refresh_ui()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.stop()
        super().closeEvent(event)

    def _validate_track(
        self, path: Path | None, start: float, duration: float
    ) -> tuple[Path | None, str | None, str | None]:
        if path is None:
            return None, None, None
        if not isinstance(path, Path):
            return (
                None,
                "仅支持本地音频",
                "试听只接受本机音频文件路径，不接受网址或播放列表。",
            )
        raw = str(path)
        lowered = raw.lower()
        if (
            "://" in raw
            or raw.startswith(("\\\\", "//"))
            or lowered.startswith(("file:", "http:", "https:", "rtsp:"))
        ):
            return (
                None,
                "仅支持本地音频",
                "试听仅使用本机文件，不访问网络地址或远程共享。",
            )
        if path.suffix.lower() in _PLAYLIST_SUFFIXES:
            return (
                None,
                "不支持播放列表",
                "试听只接受单个本地音频文件，不解析播放列表。",
            )
        try:
            absolute = path.is_absolute()
            exists_as_file = absolute and path.is_file()
        except OSError as exc:
            return None, "无法访问音频", f"无法访问所选本地音频：{exc}"
        if not absolute:
            return (
                None,
                "仅支持本地音频",
                "试听需要明确的本地文件路径。",
            )
        if not exists_as_file:
            return None, "找不到音频文件", "所选本地音频不存在或不是文件。"
        try:
            start_value = float(start)
            duration_value = float(duration)
        except (TypeError, ValueError):
            return None, "无效试听范围", "试听起点和时长必须是有限数字。"
        if (
            not math.isfinite(start_value)
            or not math.isfinite(duration_value)
            or duration_value <= 0
        ):
            return None, "无效试听范围", "试听时长必须大于 0 秒。"
        return path, None, None

    @staticmethod
    def _timing(start: float, duration: float) -> tuple[int, int]:
        start_ms = max(0, int(round(float(start) * 1000)))
        segment_ms = max(1, int(round(float(duration) * 1000)))
        return start_ms, segment_ms

    def _toggle_playback(self) -> None:
        if self._playing:
            self.stop()
        else:
            self._start_playback()

    def _start_playback(self) -> None:
        if self._path is None:
            return
        try:
            still_local_file = self._path.is_absolute() and self._path.is_file()
        except OSError:
            still_local_file = False
        if not still_local_file:
            self._path = None
            self._show_error("找不到音频文件", "所选本地音频不存在或不是文件。")
            return

        # 旧声部仍在淡出时点击新曲目的播放：先立即收尾旧后端。
        self._release_backend()
        self._clear_error()
        self._elapsed_ms = 0
        if not self._ensure_backend():
            return

        player = self._player
        self._playing = True
        self._seek_on_playing = True
        self._begin_fade_in()
        self._apply_volume()
        self._refresh_ui()
        try:
            player.setPosition(self._start_ms)
            self._progress_timer.start()
            player.play()
        except Exception as exc:  # noqa: BLE001 - 后端插件异常需要转为界面反馈
            self._fail_playback("无法开始播放", f"未能启动本地试听：{exc}")

    def _ensure_backend(self) -> bool:
        if self._path is None:
            return False
        try:
            multimedia = _load_qt_multimedia()
            audio_output = multimedia.QAudioOutput(self)
            self._audio_output = audio_output
            try:
                device = audio_output.device()
                unavailable = device is None or bool(device.isNull())
            except Exception:  # noqa: BLE001 - 设备枚举失败按无设备反馈
                unavailable = True
            if unavailable:
                self._fail_playback(
                    "无可用音频设备",
                    "未检测到可用的音频输出设备，请检查系统声音设置后重试。",
                )
                return False

            player = multimedia.QMediaPlayer(self)
            self._player = player
            self._connect_player(player)
            player.setAudioOutput(audio_output)

            file_device = QFile(str(self._path))
            self._file = file_device
            if not file_device.open(QIODevice.OpenModeFlag.ReadOnly):
                detail = file_device.errorString() or "无法打开本地音频文件。"
                self._fail_playback("无法读取音频", detail)
                return False
            player.setSourceDevice(file_device)
            return True
        except Exception as exc:  # noqa: BLE001 - 缺插件、导入或初始化失败
            self._fail_playback("音频组件不可用", f"未能加载本地试听组件：{exc}")
            return False

    def _connect_player(self, player: Any) -> None:
        player.positionChanged.connect(
            lambda position, active=player: self._on_position_changed(
                active, position
            )
        )
        player.mediaStatusChanged.connect(
            lambda status, active=player: self._on_media_status(active, status)
        )
        player.errorOccurred.connect(
            lambda error, message, active=player: self._on_error(
                active, error, message
            )
        )
        player.playbackStateChanged.connect(
            lambda state, active=player: self._on_playback_state(active, state)
        )

    def _on_playback_state(self, player: Any, state: Any) -> None:
        if player is not self._player or not self._playing:
            return
        if _class_name(state) == "PlayingState" and self._seek_on_playing:
            self._seek_on_playing = False
            try:
                player.setPosition(self._start_ms)
            except Exception:
                pass

    def _on_position_changed(self, player: Any, position: int) -> None:
        if player is not self._player or not self._playing:
            return
        self._consume_position(position)

    def _sync_position(self) -> None:
        if self._player is None or not self._playing:
            return
        try:
            position = int(self._player.position())
        except Exception as exc:  # noqa: BLE001 - 读取位置失败给出反馈
            self._fail_playback("播放进度读取失败", f"无法读取本地试听进度：{exc}")
            return
        self._consume_position(position)

    def _consume_position(self, position: int) -> None:
        end_ms = self._start_ms + self._segment_ms
        if int(position) >= end_ms:
            self._complete_naturally()
            return
        elapsed = max(0, min(self._segment_ms, int(position) - self._start_ms))
        if elapsed != self._elapsed_ms:
            self._elapsed_ms = elapsed
            self._refresh_progress()

    def _on_media_status(self, player: Any, status: Any) -> None:
        if player is not self._player:
            return
        name = _class_name(status)
        if not self._playing or self._fade_mode == "out":
            if name == "InvalidMedia" and self._fade_mode == "out":
                self._release_backend()
            return
        if name == "InvalidMedia":
            self._fail_playback(
                "音频解码失败", "无法解码所选本地音频文件，文件可能已损坏或格式不受支持。"
            )
        elif name == "EndOfMedia":
            self._complete_naturally()

    def _on_error(self, player: Any, error: Any, message: str) -> None:
        if player is not self._player:
            return
        if not self._playing or self._fade_mode == "out":
            # 切歌淡出中的旧后端异常只收尾旧声部，不污染新曲目的反馈。
            if self._fade_mode == "out":
                self._release_backend()
            return
        name = _class_name(error)
        if name in ("", "NoError", "None", "0"):
            return
        short, detail = {
            "FormatError": (
                "音频解码失败",
                "无法解码所选本地音频文件，文件可能已损坏或格式不受支持。",
            ),
            "AccessDeniedError": (
                "无法读取音频",
                "没有权限读取所选本地音频文件。",
            ),
            "ResourceError": (
                "音频资源错误",
                "无法加载所选本地音频资源，请确认文件仍可读取。",
            ),
            "NetworkError": (
                "不支持网络音频",
                "试听仅使用本地文件，已停止本次播放。",
            ),
        }.get(name, ("音频播放失败", "本地试听未能继续，请稍后重试。"))
        reason = str(message or "").strip()
        if reason:
            detail = f"{detail}（{reason}）"
        self._fail_playback(short, detail)

    def _complete_naturally(self) -> None:
        if not self._playing:
            return
        self._playing = False
        self._elapsed_ms = self._segment_ms
        self._release_backend()
        self._refresh_ui()

    def _fail_playback(self, short: str, detail: str) -> None:
        self._playing = False
        self._elapsed_ms = 0
        self._release_backend()
        self._show_error(short, detail)

    def _begin_fade_in(self) -> None:
        if not animations_enabled():
            self._fade_mode = None
            self._gain = 1.0
            self._fade_timer.stop()
            return
        self._fade_mode = "in"
        self._fade_from_gain = 0.0
        self._gain = 0.0
        self._fade_elapsed_ms = 0
        self._fade_duration_ms = _FADE_MS
        self._fade_timer.start()

    def _begin_fade_out(self) -> None:
        if not animations_enabled():
            self._fade_mode = None
            self._gain = 0.0
            self._release_backend()
            return
        self._fade_mode = "out"
        self._fade_from_gain = self._gain
        self._fade_elapsed_ms = 0
        self._fade_duration_ms = _FADE_MS
        self._apply_volume()
        self._fade_timer.start()

    def _tick_fade(self) -> None:
        mode = self._fade_mode
        if mode is None or self._audio_output is None:
            self._fade_timer.stop()
            return
        self._fade_elapsed_ms += max(1, self._fade_timer.interval())
        progress = min(
            1.0, self._fade_elapsed_ms / max(1, self._fade_duration_ms)
        )
        if mode == "in":
            self._gain = progress
            if progress >= 1.0:
                self._fade_mode = None
                self._fade_timer.stop()
            self._apply_volume()
            return

        self._gain = self._fade_from_gain * (1.0 - progress)
        self._apply_volume()
        if progress >= 1.0:
            self._fade_mode = None
            self._fade_timer.stop()
            self._playing = False
            self._release_backend()

    def _on_volume_changed(self, value: int) -> None:
        self._volume = max(0.0, min(1.0, value / 100.0))
        self.volume_slider.setToolTip(f"试听音量 {value}%")
        self._apply_volume()

    def _apply_volume(self) -> None:
        if self._audio_output is None:
            return
        volume = max(0.0, min(1.0, self._volume * self._gain))
        try:
            self._audio_output.setVolume(volume)
        except Exception:
            pass

    def _release_backend(self) -> None:
        self._fade_timer.stop()
        self._progress_timer.stop()
        self._fade_mode = None
        self._seek_on_playing = False
        player = self._player
        audio_output = self._audio_output
        file_device = self._file
        # 先解除引用，stop() 的同步信号也不会影响下一次快速切换。
        self._player = None
        self._audio_output = None
        self._file = None
        if audio_output is not None:
            try:
                audio_output.setVolume(0.0)
            except Exception:
                pass
        if player is not None:
            try:
                player.stop()
            except Exception:
                pass
        if file_device is not None:
            try:
                file_device.close()
            except Exception:
                pass
        for resource in (file_device, audio_output, player):
            delete_later = getattr(resource, "deleteLater", None)
            if callable(delete_later):
                try:
                    delete_later()
                except Exception:
                    pass
        self._gain = 1.0

    def _show_error(self, short: str, detail: str) -> None:
        self._error_short = short
        self._error_detail = detail
        self._refresh_ui()

    def _clear_error(self) -> None:
        self._error_short = None
        self._error_detail = None

    def _refresh_progress(self) -> None:
        if self._error_short:
            return
        self.progress_bar.setRange(0, max(1, self._segment_ms))
        self.progress_bar.setValue(min(self._segment_ms, self._elapsed_ms))
        self.time_label.setText(
            f"{_format_time(self._elapsed_ms)}/{_format_time(self._segment_ms)}"
        )
        self.time_label.setAccessibleDescription(
            f"试听片段 {_format_time(self._elapsed_ms)} / {_format_time(self._segment_ms)}"
        )

    def _refresh_ui(self) -> None:
        has_track = self._path is not None
        self.play_button.setEnabled(has_track)
        self.play_button.setText("停止" if self._playing else "播放")
        self.play_button.setAccessibleName(
            "停止试听" if self._playing else "播放试听"
        )

        if self._error_short:
            detail = self._error_detail or self._error_short
            self.progress_bar.hide()
            self.time_label.setText(self._error_short)
            self.time_label.setToolTip(detail)
            self.time_label.setAccessibleName(f"试听错误：{self._error_short}")
            self.time_label.setAccessibleDescription(detail)
            self.time_label.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
            self.time_label.setMinimumWidth(0)
            self.time_label.setMaximumWidth(16777215)
            self.time_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            set_tone(self.time_label, "bad")
            self.play_button.setToolTip(detail)
            self.setAccessibleDescription(detail)
            return

        self.progress_bar.show()
        self.time_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.time_label.setMinimumWidth(56)
        self.time_label.setMaximumWidth(96)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_label.setAccessibleName("试听片段用时")
        self.time_label.setToolTip("试听片段进度")
        self.play_button.setToolTip("手动试听已选片段（仅本地音频）")
        self.setAccessibleDescription("")
        set_tone(self.time_label, "muted")
        if not has_track:
            self.progress_bar.setRange(0, max(1, self._segment_ms))
            self.progress_bar.setValue(0)
            self.time_label.setText("未选择曲目")
            self.time_label.setAccessibleDescription("尚未选择本地音频")
            return
        self._refresh_progress()
