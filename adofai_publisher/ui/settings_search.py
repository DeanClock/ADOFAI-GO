"""只索引固定名称和同义词，不读取输入框、配置值或动态状态文本。"""
from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QWidget

from .theme import tokens
from .interactions import reveal_control


# 分组、控件、显示名称、别名。设置页仍负责所有可用性判断和实际操作。
_FIELDS = (
    ("appearance", "theme_combo", "主题", "深色 浅色 跟随系统 静夜星海 破晓"),
    ("appearance", "text_scale_combo", "文字大小", "字体 字号 缩放"),
    ("appearance", "reduce_motion_check", "减少动态效果", "动画 减少动效"),
    ("appearance", "background_path_input", "静态背景", "背景图片 壁纸"),
    ("appearance", "background_fit_combo", "背景显示方式", "适应 填充"),
    ("appearance", "background_strength_spin", "背景强度", "透明度"),
    ("appearance", "accent_button", "操作强调色", "颜色 主按钮"),
    ("appearance", "blur_spin", "背景模糊", "虚化"),
    ("appearance", "mask_spin", "背景遮罩", "蒙版"),
    ("appearance", "motion_combo", "动态背景", "星空 流星 轨道"),
    ("appearance", "preview_button", "预览外观", "预览主题"),
    ("publishing", "restore_draft", "启动时恢复草稿", "未完成"),
    ("publishing", "partition_combo", "默认分区", "B站"),
    ("publishing", "tags_input", "默认标签", "tag"),
    ("publishing", "title_template", "标题模板", "标题格式"),
    ("publishing", "desc_template", "简介模板", "描述"),
    ("publishing", "snippet_table", "文案词条", "短语 自定义 片段"),
    ("accounts", "channel_combo", "浏览器", "Chrome Edge"),
    ("accounts", "profile_input", "浏览器配置目录", "profile"),
    ("accounts", "login_button", "打开浏览器登录双站", "B站 TUF 登录态"),
    ("accounts", "clear_login_button", "清除登录数据", "退出账号"),
    ("accounts", "diagnostics_button", "复制诊断信息", "账号"),
    ("game", "level_dir_input", "谱面目录", "谱面库 下载路径"),
    ("game", "level_filename_input", "谱面命名模板", "下载文件名"),
    ("game", "organize_levels", "下载时按难度分类存放", "整理"),
    ("game", "auto_extract_levels", "自动解压谱面包", "压缩包 zip rar 7z"),
    ("game", "sav_input", "游戏存档", "sav 严格判定"),
    ("obs", "obs_password_input", "连接密码", "WebSocket"),
    ("obs", "obs_launch_button", "启动 OBS", "录像"),
    ("obs", "obs_test_button", "测试连接", "WebSocket"),
    ("obs", "obs_start_button", "开始录制", "录屏"),
    ("obs", "obs_stop_button", "停止录制", "录屏"),
    ("obs", "obs_host_input", "服务器地址", "高级 WebSocket host"),
    ("obs", "obs_port_input", "连接端口", "高级 OBS端口 port"),
    ("obs", "obs_exe_path_input", "OBS 程序路径", "高级 exe"),
    ("data", "data_backup_preview_button", "预览备份内容", "数据"),
    ("data", "data_backup_export_button", "导出数据备份", "迁移"),
    ("data", "data_restore_button", "预览并恢复备份", "还原 导入"),
    ("data", "data_diagnostics_button", "导出脱敏诊断包", "日志 反馈"),
    ("about", "auto_check_updates_checkbox", "启动时自动检查更新", "升级"),
    ("about", "update_repo_input", "更新仓库", "github cnb"),
    ("about", "update_check_button", "检查更新", "下载 安装 更新说明"),
    ("about", "about_author_links", "版本与作者", "鸣谢"),
    ("about", "disclaimer_button", "免责声明", "许可"),
    ("", "modules_button", "功能与个性化", "启用 模块 首页 侧栏"),
)
_NEEDS = {"publishing": "创作", "accounts": "创作和投稿", "game": "本地或在线谱面", "obs": "创作"}


class _SearchHighlight(QWidget):
    """跟随表单内容滚动，在目标外侧描边，不遮挡光标或接管输入。"""

    def __init__(self, page):
        super().__init__(page)
        self.target = None
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.clear)

    def clear(self):
        self.timer.stop()
        self.hide()
        if self.target is not None:
            self.target.removeEventFilter(self)
            self.target = None

    def mark(self, target, host):
        self.clear()
        self.setParent(host)
        self.target = target
        target.installEventFilter(self)
        self.timer.start(3000)
        self.align()

    def align(self):
        if self.target is None:
            return
        pos = self.target.mapTo(self.parentWidget(), QPoint())
        self.setGeometry(self.target.rect().translated(pos).adjusted(-6, -6, 6, 6))
        self.show()
        self.raise_()

    def eventFilter(self, obj, event):
        if obj is self.target:
            if event.type() == QEvent.Hide:
                self.clear()
            elif event.type() in (QEvent.Move, QEvent.Resize):
                self.align()
        return False

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor(tokens().clay)
        halo = QColor(color)
        halo.setAlpha(64)
        fill = QColor(color)
        fill.setAlpha(38)
        painter.setPen(QPen(halo, 6))
        painter.setBrush(fill)
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        painter.drawRoundedRect(rect, 11, 11)
        painter.setPen(QPen(color, 3))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 10, 10)
        painter.end()


class SettingsSearch(QLineEdit):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setClearButtonEnabled(True)
        self.setAccessibleName("搜索设置")
        self.setPlaceholderText("搜索设置，例如自动解压、OBS 端口、文字大小    Ctrl+F")
        self.results = QListWidget(page)
        self.results.setAccessibleName("设置搜索结果")
        self.results.setFocusPolicy(Qt.NoFocus)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setTextElideMode(Qt.ElideRight)
        self.results.hide()
        self.results.itemClicked.connect(self._choose)
        self.textChanged.connect(self.refresh)
        self.highlight = _SearchHighlight(page)

    def _need(self, section, name):
        if name in ("level_filename_input", "organize_levels") and not self.page._online_settings:
            return "在线谱面"
        if section and not self.page._settings_buttons[section].isEnabled():
            return _NEEDS.get(section, "")
        return ""

    def refresh(self):
        self.results.clear()
        words = self.text().casefold().split()
        if not words or not self.hasFocus():
            self.results.hide()
            return
        matches = []
        for section, name, label, aliases in _FIELDS:
            group = self.page._settings_buttons[section].text() if section else "通用"
            corpus = f"设置 {group} {label} {aliases}".casefold()
            if not all(word in corpus for word in words):
                continue
            need = self._need(section, name)
            title = f"{group}  ·  {label}"
            if need:
                title += f"    需启用{need}"
            elif not getattr(self.page, name).isEnabled():
                title += "    录制中可用" if name == "obs_stop_button" else "    当前不可用"
            matches.append((not all(word in label.casefold() for word in words), title, section, name))
        for _, title, section, name in sorted(matches, key=lambda m: m[0]):
            item = QListWidgetItem(title, self.results)
            item.setData(Qt.UserRole, (section, name))
            item.setToolTip(title)
        if not matches:
            item = QListWidgetItem("未找到对应设置，请换个关键词", self.results)
            item.setFlags(Qt.NoItemFlags)
        self.results.setCurrentRow(0)
        self.position_results()
        self.results.show()
        self.results.raise_()

    def position_results(self):
        pos = self.mapTo(self.page, QPoint(0, self.height() + 4))
        height = max(1, self.results.sizeHintForRow(0)) * min(7, self.results.count()) + 6
        self.results.setGeometry(pos.x(), pos.y(), self.width(), min(height, self.page.height() - pos.y()))

    def _choose(self, item):
        if item is None or not item.data(Qt.UserRole):
            return
        section, name = item.data(Qt.UserRole)
        self.results.hide()
        page = self.page
        if self._need(section, name):
            name = "modules_button"
        elif section:
            if not page.show_tab(section):
                return
            if name in ("obs_host_input", "obs_port_input", "obs_exe_path_input"):
                page.set_obs_advanced_visible(True)
        target = getattr(page, name)
        self.clear()
        target.setFocus(Qt.ShortcutFocusReason)
        host = page if target is page.modules_button else page._scroll_area.widget()
        self.highlight.mark(target, host)
        self._reveal(target)
        QTimer.singleShot(0, self, lambda: self._reveal(target))

    def _reveal(self, target):
        if self.highlight.target is not target:
            return
        if target is not self.page.modules_button:
            reveal_control(self.page._scroll_area, target, 24)
        self.highlight.align()

    def keyPressEvent(self, event):
        if self.results.isVisible():
            key = event.key()
            if key in (Qt.Key_Up, Qt.Key_Down):
                row = self.results.currentRow() + (1 if key == Qt.Key_Down else -1)
                self.results.setCurrentRow(max(0, min(row, self.results.count() - 1)))
                return
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._choose(self.results.currentItem())
                return
            if key == Qt.Key_Escape:
                self.results.hide()
                return
        elif event.key() == Qt.Key_Down and self.text().strip():
            self.refresh()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        self.results.hide()
        super().focusOutEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.results.isVisible():
            self.position_results()
