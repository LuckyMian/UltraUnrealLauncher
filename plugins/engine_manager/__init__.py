"""独立引擎管理插件，后台发现安装与本机手动路径持久化。"""

import json
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, QStandardPaths, QTimer, Qt
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from launcher.plugin_api import LauncherPlugin, MenuActionSpec, PluginContext, PluginInfo
from .binary_status import binary_status, editor_manifest
from .discovery import inspect_engine, path_key, scan_engines
from .installed_plugins import read_descriptor, resolve_project_engine
from .plugin_dialog import EnginePluginsDialog
from .toolchains import discover_toolchains, select_toolchain

PROJECT_CONTEXT_MENU_SLOT = "project_manager.project_context_menu"


class EnginePage(QWidget):
    def __init__(self, context: PluginContext, storage: Path | None = None, auto_scan=True):
        super().__init__()
        self.context = context
        self.storage = storage or (Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.GenericDataLocation)) / "UltraUnrealLauncher/engines.json")
        self.manual = {}
        self.detected = {}
        self.closing = False
        self.operation = ""
        self.timed_out = False
        self.plugin_dialogs = {}
        self.project_plugin_dialogs = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(16)
        title = QLabel("引擎管理")
        title.setObjectName("title")
        layout.addWidget(title)
        description = QLabel("扫描本机引擎或手动添加自定义路径。双击引擎行可查看额外安装的插件。")
        description.setObjectName("description")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["引擎版本", "安装路径", "状态"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(48)
        header.setToolTip("拖动列边界调整列宽，双击列边界按内容适配。")
        for column, width in enumerate((100, 560, 100)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)
        entry = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText(r"引擎根目录，例如 F:\Program Files\Epic Games\UE_5.7")
        self.browse_button = QPushButton("浏览…")
        self.add_button = QPushButton("添加路径")
        entry.addWidget(self.path_input, 1)
        entry.addWidget(self.browse_button)
        entry.addWidget(self.add_button)
        layout.addLayout(entry)
        buttons = QHBoxLayout()
        self.scan_button = QPushButton("重新扫描")
        self.remove_button = QPushButton("移除手动路径")
        self.remove_button.setEnabled(False)
        buttons.addWidget(self.scan_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.state = QLabel("尚未扫描")
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        self.process = QProcess(self)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(30000)
        self.timeout.timeout.connect(self.expired)
        self.scan_button.clicked.connect(self.scan)
        self.add_button.clicked.connect(self.add_path)
        self.path_input.returnPressed.connect(self.add_path)
        self.browse_button.clicked.connect(self.browse)
        self.remove_button.clicked.connect(self.remove_path)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.cellDoubleClicked.connect(self.open_plugins)
        self.load_paths()
        self.render()
        if auto_scan:
            QTimer.singleShot(0, self.scan)

    def message(self, text):
        self.state.setText(text)
        self.context.show_status(text)
        self.context.append_log(text, source='引擎管理')

    def open_plugins(self, row, column=0):
        if self.closing:
            return
        path_item = self.table.item(row, 1)
        if path_item is None:
            return
        key = path_item.data(Qt.ItemDataRole.UserRole)
        dialog = self.plugin_dialogs.get(key)
        if dialog is None:
            dialog = EnginePluginsDialog(path_item.text(), self.table.item(row, 0).text(), self,
                                         project_root=self.context.project_root, context=self.context)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.plugin_dialogs[key] = dialog
            dialog.finished.connect(lambda result, engine_key=key: self.release_dialog(engine_key))
            dialog.show()
        else:
            dialog.raise_()
            dialog.activateWindow()

    def release_dialog(self, key):
        dialog = self.plugin_dialogs.pop(key, None)
        if dialog is not None:
            # 关闭后的窗口交由 WA_DeleteOnClose 延迟释放，避免父页面先析构。
            dialog.setParent(None)

    def open_project_plugins(self, project_path: str, project_name: str = "", parent=None):
        if self.closing or not project_path:
            return None
        key = path_key(project_path)
        dialog = self.project_plugin_dialogs.get(key)
        if dialog is None:
            dialog = EnginePluginsDialog(
                "",
                "",
                parent or self,
                project_root=self.context.project_root,
                scope="project",
                project_path=project_path,
                project_name=project_name or Path(project_path).stem,
                context=self.context,
            )
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.project_plugin_dialogs[key] = dialog
            dialog.finished.connect(lambda result, project_key=key: self.release_project_dialog(project_key))
            dialog.show()
        else:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
        return dialog

    def release_project_dialog(self, key):
        dialog = self.project_plugin_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def load_paths(self):
        try:
            if self.storage.is_file():
                data = json.loads(self.storage.read_text(encoding="utf-8"))
                rows = data["manual_engines"]
                if not isinstance(rows, list) or any(not isinstance(row, dict) or
                        not isinstance(row.get("path"), str) or not row["path"] or
                        not isinstance(row.get("version"), str) for row in rows):
                    raise ValueError("手动路径配置格式无效")
                self.manual = {path_key(row["path"]): row for row in rows}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.message(f"手动路径读取失败：{exc}")

    def save_paths(self, rows):
        try:
            self.storage.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.storage.with_suffix(".tmp")
            temporary.write_text(json.dumps({"manual_engines": list(rows.values())},
                                            ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.storage)
        except OSError as exc:
            self.message(f"路径保存失败：{exc}")
            return False
        self.manual = rows
        return True

    def render(self):
        rows = {key: {**row, "source": "手动添加（待校验）", "warning": "待校验"}
                for key, row in self.manual.items()}
        rows.update(self.detected)
        self.table.setRowCount(len(rows))
        for index, (key, row) in enumerate(sorted(rows.items(), key=lambda pair: pair[0])):
            for column, value in enumerate((row["version"], row["path"], row.get("warning") or "可用")):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                item.setData(Qt.ItemDataRole.UserRole, key)
                self.table.setItem(index, column, item)
        self.selection_changed()

    def selection_changed(self):
        item = self.table.item(self.table.currentRow(), 0)
        self.remove_button.setEnabled(self.process.state() == QProcess.ProcessState.NotRunning and
                                      item is not None and item.data(Qt.ItemDataRole.UserRole) in self.manual)

    def busy(self, active):
        for widget in (self.scan_button, self.add_button, self.browse_button, self.path_input):
            widget.setEnabled(not active)
        self.selection_changed()
        if active:
            self.remove_button.setEnabled(False)

    def start(self, operation, path=""):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.operation = operation
        self.timed_out = False
        self.busy(True)
        self.message("正在扫描本机引擎…" if operation == "scan" else "正在校验引擎路径…")
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py")), operation, path,
                                          json.dumps(list(self.manual.values()), ensure_ascii=True)])
        self.timeout.start()

    def scan(self):
        self.start("scan")

    def add_path(self):
        path = self.path_input.text().strip().strip('"')
        if path:
            self.start("inspect", path)
        else:
            self.message("请先输入或浏览选择引擎根目录。")

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "选择引擎根目录", self.path_input.text())
        if path:
            self.path_input.setText(path)
            self.add_path()

    def remove_path(self):
        item = self.table.item(self.table.currentRow(), 0)
        if item is None:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        if key in self.manual:
            rows = dict(self.manual)
            del rows[key]
            if self.save_paths(rows):
                if self.detected.get(key, {}).get("source") == "手动添加":
                    self.detected.pop(key)
                self.render()
                self.message("已移除手动记录（磁盘文件保留；自动发现的引擎仍会显示）。")

    def expired(self):
        self.timed_out = True
        self.process.kill()

    def process_error(self, error):
        if not self.closing and error == QProcess.ProcessError.FailedToStart:
            self.timeout.stop()
            self.busy(False)
            self.message(f"扫描进程无法启动：{self.process.errorString()}")

    def finished(self, code, status):
        self.timeout.stop()
        if self.closing:
            return
        self.busy(False)
        stdout = bytes(self.process.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
        stderr = bytes(self.process.readAllStandardError()).decode("utf-8-sig", errors="replace").strip()
        if self.timed_out:
            self.message("引擎扫描或路径校验超时（30 秒），请重试。")
            return
        try:
            data = json.loads(stdout)
            if code or status != QProcess.ExitStatus.NormalExit:
                raise ValueError(f"退出码 {code}：{data.get('error') or stderr or '进程异常退出'}")
            if self.operation == "inspect":
                key = path_key(data["path"])
                rows = dict(self.manual)
                duplicate = key in rows
                rows[key] = data
                if not self.save_paths(rows):
                    return
                source = self.detected.get(key, {}).get("source", "手动添加")
                self.detected[key] = {**data, "source": source}
                self.render()
                self.message("该路径已添加，已更新校验结果。" if duplicate else "已添加引擎路径并保存。")
            else:
                self.detected = {path_key(row["path"]): row for row in data["engines"]}
                self.render()
                errors = data["errors"]
                self.message(f"扫描完成，共 {self.table.rowCount()} 个引擎。" +
                             (" 部分路径不可用：" + "；".join(errors) if errors else
                              " 未发现引擎时可手动添加。" if not self.table.rowCount() else ""))
        except (ValueError, KeyError, TypeError) as exc:
            self.message(f"引擎操作失败：{exc}")

    def shutdown(self):
        self.closing = True
        for dialog in list(self.plugin_dialogs.values()):
            dialog.close()
        for dialog in list(self.project_plugin_dialogs.values()):
            dialog.close()
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1500)


class EngineManagerPlugin(LauncherPlugin):
    info = PluginInfo("engine.manager", "引擎管理", "扫描本机 Unreal Engine 版本并管理手动路径", version="1.0", order=5)

    def create_widget(self, context):
        self.context = context
        self.page = EnginePage(context)
        self._register_extensions(context)
        return self.page

    def _register_extensions(self, context: PluginContext) -> None:
        owner = self.info.id
        context.register_service(
            "engine.discovery",
            {
                "scan_engines": scan_engines,
                "inspect_engine": inspect_engine,
                "path_key": path_key,
                "resolve_project_engine": resolve_project_engine,
            },
            owner_id=owner,
        )
        context.register_service(
            "engine.toolchains",
            {
                "select_toolchain": select_toolchain,
                "discover_toolchains": discover_toolchains,
            },
            owner_id=owner,
        )
        context.register_service(
            "engine.binary_status",
            {
                "binary_status": binary_status,
                "editor_manifest": editor_manifest,
                "read_descriptor": read_descriptor,
            },
            owner_id=owner,
        )
        context.register_menu_contributor(
            PROJECT_CONTEXT_MENU_SLOT,
            self._contribute_project_context_menu,
            owner_id=owner,
        )

    def _contribute_project_context_menu(self, payload: dict) -> list[MenuActionSpec]:
        project_path = str(payload.get("project_path") or "")
        project_name = str(payload.get("project_name") or "")
        idle = bool(payload.get("idle", True))
        parent = payload.get("parent_widget")
        valid = bool(project_path and Path(project_path).is_file())
        return [
            MenuActionSpec(
                label="管理工程插件…",
                callback=lambda p=project_path, n=project_name, w=parent: self.page.open_project_plugins(p, n, w),
                enabled=idle and valid,
                tooltip="查看、添加、移除、备份、还原和编译当前工程的插件",
                order=50,
                separator_before=True,
            )
        ]

    def shutdown(self):
        if hasattr(self, "context"):
            self.context.unregister_owner(self.info.id)
        if hasattr(self, "page"):
            self.page.shutdown()


def create_plugin():
    return EngineManagerPlugin()
