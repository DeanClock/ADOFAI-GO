"""ADOFAI GO 的设计 token 层。

这里只放纯数据：语义色、尺寸、间距、字号、动效时长。
不导入 Qt，不依赖任何运行环境，方便测试与其他 UI 模块直接引用。

配色方向：静夜星海与破晓、暖色主要操作、紫色选择与焦点、
粗字重标题、1px 细边框、大留白。浅色与深色各一套。
"""

from __future__ import annotations

from dataclasses import dataclass

# 字体族：QSS 片段与 QFont 共用的字符串。
SANS_FAMILY = '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif'
# 标题字族：标题需要更强的字重。系统自带微软雅黑 Bold（msyhbd.ttc），
# 不打包字体文件、不新增依赖；正文仍用 SANS_FAMILY。
TITLE_FAMILY = '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif'
# 旧衬线标题字族保留导出，避免外部脚本导入失败；主题已不再使用。
SERIF_FAMILY = '"Georgia", "Noto Serif SC", "Microsoft YaHei UI"'
MONO_FAMILY = '"Cascadia Mono", "Consolas", "JetBrains Mono", monospace'

# 标题字重：与微软雅黑 Bold 面一致。
TITLE_WEIGHT = 700


@dataclass(frozen=True)
class ThemeTokens:
    """一套主题的语义色。字段名描述用途，不描述色相。"""

    name: str

    # 纸底：窗口背景的垂直渐变两端
    paper_top: str
    paper_bottom: str

    # 侧边栏与表面
    sidebar: str
    surface: str
    surface_hover: str

    # 输入框/列表底，比 surface 略浅（浅色）或略深（深色）
    field: str

    # 1px 边框
    line: str
    line_soft: str

    # 文字：主 / 次 / 弱
    ink: str
    ink_muted: str
    ink_faint: str

    # 暖色主要操作（字段名保留兼容）
    clay: str
    clay_hover: str
    clay_pressed: str
    on_accent: str
    accent_soft: str

    # 紫色选择与焦点；实心选择文字使用独立对比色
    selection: str
    on_selection: str
    selection_soft: str
    data: str

    # 状态色与对应的浅背景
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    danger: str
    danger_soft: str

    # 曲绘占位渐变（QSS 颜色串，允许 rgba）
    cover_top: str
    cover_mid: str
    cover_bottom: str

    # 阴影色（旧调色板的 shadow 键）
    shadow: str


@dataclass(frozen=True)
class Metrics:
    """尺寸与间距为逻辑像素，字号为点，动效时长为毫秒。"""

    # 外壳
    sidebar_width: int = 216
    sidebar_compact_width: int = 64
    sidebar_breakpoint: int = 1180
    nav_item_height: int = 40
    topbar_height: int = 56

    # 圆角
    radius_sheet: int = 14
    radius_card: int = 12
    radius_control: int = 8

    # 间距刻度 4–32
    space_4: int = 4
    space_8: int = 8
    space_12: int = 12
    space_16: int = 16
    space_24: int = 24
    space_32: int = 32

    # 页面留白：(左右, 上下)
    page_pad: tuple[int, int] = (28, 20)

    # 字号
    font_caption: int = 10
    font_small: int = 10
    font_body: int = 11
    font_subtitle: int = 10
    font_card_title: int = 12
    font_page_title: int = 16
    font_heading: int = 20
    font_display: int = 20

    # 标题字重（正文保持 QSS 默认 400，不在这里改）
    title_weight: int = TITLE_WEIGHT

    # 动效时长（毫秒）
    motion_fast: int = 120
    motion_base: int = 160
    motion_slow: int = 220

    @property
    def spacing_scale(self) -> tuple[int, ...]:
        """有序间距刻度，供后续布局代码循环取用。"""
        return (
            self.space_4,
            self.space_8,
            self.space_12,
            self.space_16,
            self.space_24,
            self.space_32,
        )

    @property
    def page_pad_x(self) -> int:
        return self.page_pad[0]

    @property
    def page_pad_y(self) -> int:
        return self.page_pad[1]


LIGHT_TOKENS = ThemeTokens(
    name="light",
    paper_top="#F8F8FF",
    paper_bottom="#EFF1FA",
    sidebar="#F8F8FF",
    surface="#FFFFFF",
    surface_hover="#EEEBFE",
    field="#F5F7FE",
    line="#D6DBEF",
    line_soft="#E4E7F5",
    ink="#19213E",
    ink_muted="#556386",
    ink_faint="#647194",
    clay="#AA461D",
    clay_hover="#903613",
    clay_pressed="#7E300F",
    on_accent="#FFFFFF",
    accent_soft="rgba(170, 70, 29, 0.10)",
    selection="#6754AD",
    on_selection="#FFFFFF",
    selection_soft="#EEEBFE",
    data="#215F9A",
    success="#3F7D58",
    success_soft="rgba(63, 125, 88, 0.12)",
    warning="#8B5B1C",
    warning_soft="rgba(166, 106, 31, 0.12)",
    danger="#B23A32",
    danger_soft="rgba(178, 58, 50, 0.12)",
    cover_top="rgba(103, 84, 173, 0.24)",
    cover_mid="rgba(33, 95, 154, 0.12)",
    cover_bottom="rgba(239, 241, 250, 0.95)",
    shadow="#CCD3EB",
)

DARK_TOKENS = ThemeTokens(
    name="dark",
    paper_top="#101529",
    paper_bottom="#0B1022",
    sidebar="#101529",
    surface="#161E36",
    surface_hover="#292E53",
    field="#0E152B",
    line="#303B5B",
    line_soft="#242E48",
    ink="#F4F5FF",
    ink_muted="#AFBBDB",
    ink_faint="#97A6CD",
    clay="#FFBC85",
    clay_hover="#FFCEA6",
    clay_pressed="#F4A66D",
    on_accent="#331D18",
    accent_soft="rgba(255, 188, 133, 0.16)",
    selection="#C1B5FF",
    on_selection="#0B1022",
    selection_soft="#292E53",
    data="#8EDAFF",
    success="#7FBF9A",
    success_soft="rgba(127, 191, 154, 0.14)",
    warning="#E0B36A",
    warning_soft="rgba(224, 179, 106, 0.14)",
    danger="#E08A82",
    danger_soft="rgba(224, 138, 130, 0.14)",
    cover_top="rgba(193, 181, 255, 0.32)",
    cover_mid="rgba(142, 218, 255, 0.16)",
    cover_bottom="rgba(11, 16, 34, 0.95)",
    shadow="#060A17",
)

TOKENS: dict[str, ThemeTokens] = {"light": LIGHT_TOKENS, "dark": DARK_TOKENS}

METRICS = Metrics()


@dataclass(frozen=True)
class StudioTokens:
    """已验收的星轨语义色，供全应用与发布作品区共用。"""

    canvas: str
    bar: str
    surface: str
    field: str
    line: str
    ink: str
    muted: str
    accent: str
    on_accent: str
    hover: str
    pressed: str
    violet: str
    tint: str
    ice: str


STUDIO = {
    "dark": StudioTokens(
        "#0B1022", "#101529", "#161E36", "#0E152B", "#303B5B",
        "#F4F5FF", "#AFBBDB", "#FFBC85", "#331D18", "#FFCEA6",
        "#F4A66D", "#C1B5FF", "#292E53", "#8EDAFF",
    ),
    "light": StudioTokens(
        "#EFF1FA", "#F8F8FF", "#FFFFFF", "#F5F7FE", "#D6DBEF",
        "#19213E", "#556386", "#AA461D", "#FFFFFF", "#903613",
        "#7E300F", "#6754AD", "#EEEBFE", "#215F9A",
    ),
}


def tokens_for(theme: str | None) -> ThemeTokens:
    """按主题名取 token；除 ``"light"`` 外一律回退到深色，与旧 palette 行为一致。"""
    return LIGHT_TOKENS if theme == "light" else DARK_TOKENS
