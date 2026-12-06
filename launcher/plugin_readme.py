"""通用插件版本号栏与 README.md 查看弹窗。

由主程序在插件加载时自动挂载到每个插件页面标题正下方，
不硬编码任何具体插件，新增插件自动生效。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from launcher.plugin_api import PluginInfo


def find_plugin_readme(plugin_dir: Path | None) -> Path | None:
    """在插件目录中定位 README.md（兼容大小写）。"""
    if plugin_dir is None or not plugin_dir.is_dir():
        return None
    direct = plugin_dir / "README.md"
    if direct.is_file():
        return direct
    for candidate in ("readme.md", "ReadMe.md", "read.me"):
        path = plugin_dir / candidate
        if path.is_file():
            return path
    return None


class PluginReadmeDialog(QDialog):
    """内置 Markdown 阅读弹窗，用于查看插件 README.md 与版本更新日志。"""

    def __init__(
        self,
        info: PluginInfo,
        plugin_dir: Path | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.info = info
        self.plugin_dir = plugin_dir
        self.readme_path = find_plugin_readme(plugin_dir)

        self.setWindowTitle(f"{info.name} · v{info.version} · README")
        self.resize(740, 560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        header = QLabel(f"{info.name}（v{info.version}）", self)
        header.setObjectName("title")
        layout.addWidget(header)

        path_text = str(self.readme_path) if self.readme_path else "未找到 README.md"
        self.path_label = QLabel(f"文档路径：{path_text}", self)
        self.path_label.setObjectName("description")
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)

        self.viewer = QTextBrowser(self)
        self.viewer.setObjectName("pluginReadmeViewer")
        self.viewer.setOpenExternalLinks(True)
        self.viewer.setReadOnly(True)
        self.viewer.setMarkdown(self._load_markdown())
        layout.addWidget(self.viewer, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.open_file_btn = QPushButton("用默认程序打开", self)
        self.open_file_btn.setEnabled(self.readme_path is not None)
        self.open_file_btn.clicked.connect(self._open_readme_file)
        btn_row.addWidget(self.open_file_btn)

        self.open_dir_btn = QPushButton("打开插件目录", self)
        self.open_dir_btn.setEnabled(plugin_dir is not None and plugin_dir.is_dir())
        self.open_dir_btn.clicked.connect(self._open_plugin_dir)
        btn_row.addWidget(self.open_dir_btn)

        btn_row.addStretch(1)

        self.close_btn = QPushButton("关闭", self)
        self.close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

    def _load_markdown(self) -> str:
        if self.readme_path is not None:
            try:
                return self.readme_path.read_text(encoding="utf-8")
            except OSError as exc:
                return f"# 读取失败\n\n无法读取 `{self.readme_path}`：{exc}"
        desc = self.info.description or "暂无说明"
        return (
            f"# {self.info.name}\n\n"
            f"- **插件 ID**：`{self.info.id}`\n"
            f"- **当前版本**：`{self.info.version}`\n\n"
            f"该插件目录暂未提供 `README.md` 文档。\n\n"
            f"## 简介\n\n{desc}\n"
        )

    def _open_readme_file(self) -> None:
        if self.readme_path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.readme_path)))

    def _open_plugin_dir(self) -> None:
        if self.plugin_dir is not None and self.plugin_dir.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.plugin_dir)))


def open_plugin_readme(
    info: PluginInfo,
    plugin_dir: Path | None,
    parent: QWidget | None = None,
) -> PluginReadmeDialog:
    dialog = PluginReadmeDialog(info, plugin_dir, parent=parent)
    dialog.exec()
    return dialog


def _find_direct_box_layout(root_layout: QLayout | None, target: QWidget) -> tuple[QBoxLayout, int] | None:
    """递归查找直接持有 target 控件的 QBoxLayout 及其索引。"""
    if root_layout is None:
        return None
    if isinstance(root_layout, QBoxLayout):
        idx = root_layout.indexOf(target)
        if idx >= 0:
            return root_layout, idx
    for i in range(root_layout.count()):
        item = root_layout.itemAt(i)
        if item is None:
            continue
        child_layout = item.layout()
        if child_layout is not None:
            found = _find_direct_box_layout(child_layout, target)
            if found is not None:
                return found
    return None


def _build_version_bar(info: PluginInfo, plugin_dir: Path | None, parent: QWidget) -> QWidget:
    bar = QWidget(parent)
    bar.setObjectName("pluginVersionBar")
    row = QHBoxLayout(bar)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)

    readme_path = find_plugin_readme(plugin_dir)
    btn = QPushButton(f"版本 v{info.version} · 查看 README.md", bar)
    btn.setObjectName("pluginVersionLink")
    btn.setFlat(True)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    tip = (
        f"点击查看 {info.name} 的版本说明与更新日志（{readme_path.name}）"
        if readme_path is not None
        else f"点击查看 {info.name}（v{info.version}）版本信息"
    )
    btn.setToolTip(tip)
    btn.clicked.connect(
        lambda checked=False, i=info, d=plugin_dir, p=parent: open_plugin_readme(
            i, d, parent=p.window() if p is not None else None
        )
    )
    row.addWidget(btn)
    row.addStretch(1)
    return bar


def attach_plugin_version_bar(
    widget: QWidget,
    info: PluginInfo,
    plugin_dir: Path | None,
) -> QPushButton | None:
    """将可点击版本号链接自动挂载到插件页面标题正下方。"""
    if widget.findChild(QPushButton, "pluginVersionLink") is not None:
        return widget.findChild(QPushButton, "pluginVersionLink")

    title_labels = widget.findChildren(QLabel, "title")
    if title_labels:
        title_label = title_labels[0]
        owner = title_label.parentWidget() or widget
        found = _find_direct_box_layout(owner.layout(), title_label)
        if found is not None:
            box_layout, idx = found
            bar = _build_version_bar(info, plugin_dir, owner)
            if box_layout.direction() in (QBoxLayout.Direction.TopToBottom, QBoxLayout.Direction.BottomToTop):
                box_layout.insertWidget(idx + 1, bar)
            else:
                box_layout.insertWidget(idx + 1, bar)
            return bar.findChild(QPushButton, "pluginVersionLink")

    # 若插件页面本身未放置 title 标签（例如 auto_pack），自动在其顶层垂直布局顶部补齐标题与版本号栏
    top_layout = widget.layout()
    if isinstance(top_layout, QBoxLayout) and top_layout.direction() in (
        QBoxLayout.Direction.TopToBottom,
        QBoxLayout.Direction.BottomToTop,
    ):
        title = QLabel(info.name, widget)
        title.setObjectName("title")
        bar = _build_version_bar(info, plugin_dir, widget)
        top_layout.insertWidget(0, title)
        top_layout.insertWidget(1, bar)
        return bar.findChild(QPushButton, "pluginVersionLink")

    return None
