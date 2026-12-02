"""缺失 SVN / Git 命令行工具时的安装与路径配置弹窗。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .detector import (
    find_git_executable,
    find_svn_executable,
    load_tool_config,
    save_tool_config,
    verify_executable,
)
from .installer import build_winget_install_command, find_winget_executable, refresh_process_path_from_registry
from .log_pane import VcsLogPane
from .runner import CommandResult, CommandRunner


class ToolInstallDialog(QDialog):
    def __init__(
        self,
        tool: str = "svn",
        *,
        tortoise_without_cli: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.tool = tool.lower()
        self.resolved_path = ""
        self.runner = CommandRunner(self)
        self.runner.output_line.connect(self._on_output)

        tool_upper = "SVN" if self.tool == "svn" else "Git"
        exe_name = "svn.exe" if self.tool == "svn" else "git.exe"
        self.setWindowTitle(f"安装或配置 {tool_upper} 命令行客户端")
        self.resize(740, 460)
        self.setMinimumSize(580, 360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title = QLabel(f"未检测到本机 {tool_upper} 命令行工具（{exe_name}）")
        title.setObjectName("title")
        layout.addWidget(title)

        hint_lines = [
            f"版本控制检查需要调用本机 {exe_name}。",
        ]
        if self.tool == "svn" and tortoise_without_cli:
            hint_lines.append(
                "检测到本机已安装 TortoiseSVN，但安装时未勾选“command line client tools”。"
                "推荐直接点击下方“一键安装 SlikSVN”（轻量纯命令行，不与 TortoiseSVN 冲突）。"
            )
        elif self.tool == "svn":
            hint_lines.append("可通过 Windows 自带的 winget 一键安装 SlikSVN 命令行客户端，或手动指定已有 svn.exe 路径。")
        else:
            hint_lines.append("可通过 winget 一键安装 Git for Windows，或手动指定已有 git.exe 路径。")

        desc = QLabel("\n".join(hint_lines))
        desc.setWordWrap(True)
        layout.addWidget(desc)

        install_row = QHBoxLayout()
        has_winget = bool(find_winget_executable())
        install_label = "一键安装 SlikSVN（winget）" if self.tool == "svn" else "一键安装 Git（winget）"
        self.install_button = QPushButton(install_label)
        self.install_button.setEnabled(has_winget)
        if not has_winget:
            self.install_button.setToolTip("当前系统未检测到 winget，请手动安装或指定可执行文件路径。")
        self.cancel_install_button = QPushButton("中止安装")
        self.cancel_install_button.setEnabled(False)
        install_row.addWidget(self.install_button)
        install_row.addWidget(self.cancel_install_button)
        install_row.addStretch()
        layout.addLayout(install_row)

        manual_row = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText(f"或手动指定 {exe_name} 完整路径…")
        self.browse_button = QPushButton("浏览…")
        self.apply_path_button = QPushButton("校验并使用")
        manual_row.addWidget(self.path_input, 1)
        manual_row.addWidget(self.browse_button)
        manual_row.addWidget(self.apply_path_button)
        layout.addLayout(manual_row)

        self.log_pane = VcsLogPane("安装日志", self)
        layout.addWidget(self.log_pane, 1)

        bottom = QHBoxLayout()
        self.status_label = QLabel("就绪" if has_winget else "未检测到 winget，请手动指定可执行文件路径。")
        self.status_label.setWordWrap(True)
        bottom.addWidget(self.status_label, 1)
        self.close_button = QPushButton("取消")
        bottom.addWidget(self.close_button)
        layout.addLayout(bottom)

        self.install_button.clicked.connect(self._start_winget_install)
        self.cancel_install_button.clicked.connect(self.runner.cancel)
        self.browse_button.clicked.connect(self._browse_exe)
        self.apply_path_button.clicked.connect(self._apply_manual_path)
        self.close_button.clicked.connect(self.reject)

    def _on_output(self, text: str, level: str) -> None:
        self.log_pane.append_log(text, level)

    def _set_busy(self, busy: bool) -> None:
        self.install_button.setEnabled((not busy) and bool(find_winget_executable()))
        self.cancel_install_button.setEnabled(busy)
        self.browse_button.setEnabled(not busy)
        self.apply_path_button.setEnabled(not busy)
        self.path_input.setEnabled(not busy)

    def _start_winget_install(self) -> None:
        try:
            program, args = build_winget_install_command(self.tool)
        except (FileNotFoundError, ValueError) as exc:
            QMessageBox.warning(self, "无法自动安装", str(exc))
            return
        self._set_busy(True)
        self.status_label.setText("正在通过 winget 安装，请稍候（可能需要数分钟）…")
        self.log_pane.log_command(program, args)
        self.runner.run(
            program,
            args,
            self._on_install_finished,
            encoding="utf-8",
            timeout_ms=600000,
        )

    def _on_install_finished(self, result: CommandResult) -> None:
        self._set_busy(False)
        if result.cancelled:
            self.status_label.setText("已取消安装。")
            self.log_pane.log_warning("安装已取消。")
            return
        if result.timed_out:
            self.status_label.setText("安装超时，请检查网络或手动安装。")
            self.log_pane.log_error("安装超时。")
            return
        if not result.ok:
            self.status_label.setText(f"安装失败（退出码 {result.exit_code}），可尝试手动指定路径。")
            self.log_pane.log_error(f"安装失败：{result.stderr or result.error_message or result.exit_code}")
            return

        refresh_process_path_from_registry()
        found = find_svn_executable() if self.tool == "svn" else find_git_executable()
        if found:
            ok, info = verify_executable(found)
            if ok:
                self._save_and_accept(found, f"安装并校验成功：{info}")
                return
        self.status_label.setText("安装完成但未自动扫描到可执行文件，请手动浏览选择路径。")
        self.log_pane.log_warning("安装命令已退出，但未自动定位到可执行文件，请通过“浏览…”手动指定。")

    def _browse_exe(self) -> None:
        exe_name = "svn.exe" if self.tool == "svn" else "git.exe"
        selected, _ = QFileDialog.getOpenFileName(
            self,
            f"选择 {exe_name}",
            self.path_input.text().strip(),
            f"可执行文件 ({exe_name});;所有文件 (*.*)",
        )
        if selected:
            self.path_input.setText(selected)

    def _apply_manual_path(self) -> None:
        raw = self.path_input.text().strip().strip('"')
        if not raw:
            QMessageBox.information(self, "提示", "请先输入或浏览选择可执行文件路径。")
            return
        ok, detail = verify_executable(raw)
        if not ok:
            self.log_pane.log_error(f"校验失败：{detail}")
            QMessageBox.warning(self, "校验失败", f"无法运行所选文件：\n{detail}")
            return
        self._save_and_accept(str(Path(raw)), f"校验通过：{detail}")

    def _save_and_accept(self, exe_path: str, notice: str) -> None:
        cfg = load_tool_config()
        key = "svn_path" if self.tool == "svn" else "git_path"
        cfg[key] = exe_path
        save_tool_config(cfg)
        self.resolved_path = exe_path
        self.log_pane.log_info(notice)
        self.status_label.setText(notice)
        self.accept()

    def done(self, result: int) -> None:
        self.runner.shutdown()
        super().done(result)
