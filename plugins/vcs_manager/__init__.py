"""独立版本控制插件：提供 SVN 仓库检查、冲突解决、过滤规则管理与插件批量检查服务。"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from launcher.plugin_api import LauncherPlugin, MenuActionSpec, PluginContext, PluginInfo

from .batch_plugins_dialog import BatchPluginsVcsDialog
from .detector import (
    RepoDetectionResult,
    detect_repo,
    find_git_executable,
    find_svn_executable,
    has_tortoise_svn_gui,
    load_tool_config,
    save_tool_config,
    verify_executable,
)
from .ignore_rules import resolve_ignore_bat_path
from .svn_panel import SvnRepoDialog
from .tool_install_dialog import ToolInstallDialog


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


class VcsCheckerService:
    """暴露给工程管理与引擎管理的版本控制检查服务。"""

    def __init__(self, context: PluginContext) -> None:
        self.context = context
        self._svn_dialogs: dict[str, SvnRepoDialog] = {}
        self._batch_dialogs: dict[str, BatchPluginsVcsDialog] = {}

    def detect_repo(self, target_path: str, *, allow_parent_search: bool = True) -> RepoDetectionResult:
        return detect_repo(target_path, allow_parent_search=allow_parent_search)

    def ensure_svn_cli(
        self,
        *,
        tortoise_without_cli: bool = False,
        parent: QWidget | None = None,
    ) -> str:
        cfg = load_tool_config()
        exe = find_svn_executable(cfg.get("svn_path", ""))
        if exe:
            return exe
        dialog = ToolInstallDialog(
            "svn",
            tortoise_without_cli=tortoise_without_cli or has_tortoise_svn_gui(),
            parent=parent,
        )
        if dialog.exec() == ToolInstallDialog.DialogCode.Accepted and dialog.resolved_path:
            return dialog.resolved_path
        return ""

    def open_repo_checker(
        self,
        target_path: str,
        display_name: str = "",
        *,
        allow_parent_search: bool = True,
        parent: QWidget | None = None,
    ) -> SvnRepoDialog | None:
        result = self.detect_repo(target_path, allow_parent_search=allow_parent_search)
        if result.vcs_type == "none":
            QMessageBox.information(
                parent,
                "未检测到版本控制",
                f"当前项目没有版本控制（未检测到 SVN 或 Git 仓库）：\n\n{target_path}",
            )
            return None
        if result.vcs_type == "git":
            QMessageBox.information(
                parent,
                "Git 检查开发中",
                f"检测到当前项目为 Git 仓库：\n{result.root_path}\n\nGit 检查面板正在开发中，敬请期待。",
            )
            return None

        # SVN 分支
        svn_exe = result.cli_path
        if not svn_exe:
            svn_exe = self.ensure_svn_cli(
                tortoise_without_cli=result.tortoise_without_cli,
                parent=parent,
            )
            if not svn_exe:
                return None

        wc_root = result.root_path or result.target_path
        key = _path_key(wc_root)
        existing = self._svn_dialogs.get(key)
        if existing is not None:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return existing

        dialog = SvnRepoDialog(
            wc_root,
            display_name or Path(wc_root).name,
            svn_exe,
            project_root=self.context.project_root,
            parent=parent,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._svn_dialogs[key] = dialog
        dialog.finished.connect(lambda _res, k=key: self._release_svn_dialog(k))
        dialog.show()
        return dialog

    def open_batch_plugin_checker(
        self,
        plugins: list[dict],
        scope_title: str,
        *,
        parent: QWidget | None = None,
    ) -> BatchPluginsVcsDialog | None:
        if not plugins:
            QMessageBox.information(parent, "提示", "当前没有可检查的已安装插件。")
            return None
        key = scope_title.strip() or "default"
        existing = self._batch_dialogs.get(key)
        if existing is not None:
            existing.close()

        dialog = BatchPluginsVcsDialog(
            plugins,
            scope_title,
            ensure_svn_cli=self.ensure_svn_cli,
            open_single_panel=self.open_repo_checker,
            project_root=self.context.project_root,
            parent=parent,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._batch_dialogs[key] = dialog
        dialog.finished.connect(lambda _res, k=key: self._release_batch_dialog(k))
        dialog.show()
        return dialog

    def _release_svn_dialog(self, key: str) -> None:
        dialog = self._svn_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def _release_batch_dialog(self, key: str) -> None:
        dialog = self._batch_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def shutdown(self) -> None:
        for dialog in list(self._svn_dialogs.values()):
            dialog.close()
        self._svn_dialogs.clear()
        for dialog in list(self._batch_dialogs.values()):
            dialog.close()
        self._batch_dialogs.clear()


class VcsSettingsPage(QWidget):
    """版本控制工具环境状态与设置页。"""

    def __init__(self, context: PluginContext, service: VcsCheckerService) -> None:
        super().__init__()
        self.context = context
        self.service = service

        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(16)

        title = QLabel("版本控制（SVN / Git）")
        title.setObjectName("title")
        layout.addWidget(title)

        desc = QLabel(
            "管理本机 SVN / Git 命令行工具及 UE SVN 过滤规则脚本。"
            "可在「工程管理」右键点击「检查项目…」，或在「引擎管理 → 已安装插件」点击「检查插件状态…」使用完整检查功能。"
        )
        desc.setObjectName("description")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        svn_group = QGroupBox("SVN 命令行客户端（svn.exe）")
        svn_layout = QVBoxLayout(svn_group)
        self.svn_status = QLabel()
        self.svn_status.setWordWrap(True)
        svn_layout.addWidget(self.svn_status)
        svn_row = QHBoxLayout()
        self.svn_input = QLineEdit()
        self.svn_input.setPlaceholderText("留空自动探测，或手动指定 svn.exe 路径")
        self.svn_browse_btn = QPushButton("浏览…")
        self.svn_save_btn = QPushButton("保存并校验")
        self.svn_install_btn = QPushButton("安装 / 配置向导…")
        for w in (self.svn_input, self.svn_browse_btn, self.svn_save_btn, self.svn_install_btn):
            svn_row.addWidget(w, 1 if w is self.svn_input else 0)
        svn_layout.addLayout(svn_row)
        layout.addWidget(svn_group)

        git_group = QGroupBox("Git 命令行客户端（git.exe · 检查面板开发中）")
        git_layout = QVBoxLayout(git_group)
        self.git_status = QLabel()
        self.git_status.setWordWrap(True)
        git_layout.addWidget(self.git_status)
        layout.addWidget(git_group)

        bat_group = QGroupBox("UE SVN 过滤规则初始化脚本")
        bat_layout = QVBoxLayout(bat_group)
        self.bat_status = QLabel()
        self.bat_status.setWordWrap(True)
        bat_layout.addWidget(self.bat_status)
        layout.addWidget(bat_group)

        bottom = QHBoxLayout()
        self.refresh_btn = QPushButton("重新检测环境")
        bottom.addWidget(self.refresh_btn)
        bottom.addStretch()
        layout.addLayout(bottom)
        layout.addStretch()

        self.svn_browse_btn.clicked.connect(self._browse_svn)
        self.svn_save_btn.clicked.connect(self._save_svn_path)
        self.svn_install_btn.clicked.connect(self._open_install_wizard)
        self.refresh_btn.clicked.connect(self.refresh_status)

        self.refresh_status()

    def refresh_status(self) -> None:
        cfg = load_tool_config()
        self.svn_input.setText(cfg.get("svn_path", ""))
        svn_exe = find_svn_executable(cfg.get("svn_path", ""))
        if svn_exe:
            self.svn_status.setText(f"状态：已就绪（{svn_exe}）")
        elif has_tortoise_svn_gui():
            self.svn_status.setText(
                "状态：未找到 svn.exe（检测到 TortoiseSVN 但缺少命令行工具，可点击“安装 / 配置向导…”一键安装 SlikSVN）。"
            )
        else:
            self.svn_status.setText("状态：未安装（可点击“安装 / 配置向导…”自动安装或指定路径）。")

        git_exe = find_git_executable(cfg.get("git_path", ""))
        self.git_status.setText(
            f"状态：已检测到 {git_exe}（Git 检查面板正在开发中）" if git_exe else "状态：未检测到 git.exe（Git 检查面板正在开发中）"
        )

        bat = resolve_ignore_bat_path(self.context.project_root)
        self.bat_status.setText(
            f"已就绪：{bat}" if bat else "未在工作区根目录找到 ue_svn_ignore_v1.1.bat。"
        )

    def _browse_svn(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, "选择 svn.exe", self.svn_input.text().strip(), "svn.exe (svn.exe);;所有文件 (*.*)")
        if selected:
            self.svn_input.setText(selected)

    def _save_svn_path(self) -> None:
        raw = self.svn_input.text().strip().strip('"')
        cfg = load_tool_config()
        if raw:
            ok, detail = verify_executable(raw)
            if not ok:
                QMessageBox.warning(self, "校验失败", f"所选 svn.exe 无法运行：\n{detail}")
                return
            cfg["svn_path"] = str(Path(raw))
        else:
            cfg["svn_path"] = ""
        save_tool_config(cfg)
        self.refresh_status()
        self.context.show_status("已保存 SVN 工具路径配置。")

    def _open_install_wizard(self) -> None:
        dialog = ToolInstallDialog("svn", tortoise_without_cli=has_tortoise_svn_gui(), parent=self)
        dialog.exec()
        self.refresh_status()


class VcsManagerPlugin(LauncherPlugin):
    info = PluginInfo(
        "vcs.manager",
        "版本控制",
        "SVN / Git 仓库检查、冲突解决、过滤规则初始化与插件批量检查",
        order=8,
    )

    def create_widget(self, context: PluginContext) -> QWidget:
        self.context = context
        self.service = VcsCheckerService(context)
        context.register_service("vcs.checker", self.service, owner_id=self.info.id)
        context.register_menu_contributor(
            "project_manager.project_context_menu",
            self._contribute_project_menu,
            owner_id=self.info.id,
        )
        self.page = VcsSettingsPage(context, self.service)
        return self.page

    def _contribute_project_menu(self, payload: dict) -> list[MenuActionSpec]:
        project_dir = str(payload.get("project_dir") or "").strip()
        project_path = str(payload.get("project_path") or "").strip()
        target = project_dir or (str(Path(project_path).parent) if project_path else "")
        project_name = str(payload.get("project_name") or "").strip()
        idle = bool(payload.get("idle", True))
        parent = payload.get("parent_widget")
        valid = bool(target and Path(target).is_dir())
        return [
            MenuActionSpec(
                label="检查项目…",
                callback=lambda t=target, n=project_name, p=parent: self.service.open_repo_checker(
                    t, n, allow_parent_search=True, parent=p
                ),
                enabled=idle and valid,
                tooltip="检查当前工程的 SVN / Git 仓库状态、清理、提交、拉取更新及过滤规则",
                order=60,
                separator_before=True,
            )
        ]

    def shutdown(self) -> None:
        if hasattr(self, "service"):
            self.service.shutdown()


def create_plugin() -> LauncherPlugin:
    return VcsManagerPlugin()
