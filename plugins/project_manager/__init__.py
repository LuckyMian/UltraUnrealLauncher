"""独立工程管理插件：本机发现、手动添加及持久移除。"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from PySide6.QtCore import QProcess, QSize, QStandardPaths, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QMenu, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from launcher.plugin_api import LauncherPlugin, PluginInfo
from .discovery import path_key
from .build_dialog import ProjectBuildDialog


BEIJING_TIME = timezone(timedelta(hours=8))
PROJECT_CONTEXT_MENU_SLOT = "project_manager.project_context_menu"


def format_recent_time(value):
    if not value:
        return "—"
    try:
        # UE 的 LastOpenTime 是 UTC；固定转换到北京时间，不依赖系统时区。
        utc = datetime.strptime(value, "%Y.%m.%d-%H.%M.%S").replace(tzinfo=timezone.utc)
        return utc.astimezone(BEIJING_TIME).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError):
        return value


class ProjectPage(QWidget):
    def __init__(self, context, storage=None, auto_scan=True):
        super().__init__()
        self.context = context
        self.storage = Path(storage) if storage else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.GenericDataLocation)) / "UltraUnrealLauncher/projects.json"
        self.manual = {}
        self.hidden = set()
        self.detected = {}
        self.closing = False
        self.storage_error = False
        self.timed_out = False
        self.build_dialogs = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 32, 36, 32)
        layout.setSpacing(16)
        title = QLabel("工程管理")
        title.setObjectName("title")
        layout.addWidget(title)
        description = QLabel("汇总 UE / Epic 记录及已知目录中的工程。移除仅隐藏列表记录，工程文件保留。")
        description.setObjectName("description")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索工程名称、版本或路径…")
        layout.addWidget(self.search)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["工程", "引擎版本", "最近打开（北京时间）", "工程路径", "来源", "状态"])
        self.table.horizontalHeaderItem(2).setToolTip("北京时间（UTC+8），由 UE 保存的 UTC 时间转换。")
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(60)
        self.table.setIconSize(QSize(48, 48))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        for column, width in enumerate((220, 110, 190, 450, 180, 100)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 1)
        entry = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("输入 .uproject 文件路径或工程目录")
        self.browse_button = QPushButton("浏览…")
        self.add_button = QPushButton("添加工程")
        entry.addWidget(self.path_input, 1)
        entry.addWidget(self.browse_button)
        entry.addWidget(self.add_button)
        layout.addLayout(entry)
        actions = QHBoxLayout()
        self.scan_button = QPushButton("刷新工程")
        self.folder_button = QPushButton("打开目录")
        self.remove_button = QPushButton("从列表移除")
        self.restore_button = QPushButton("恢复已移除")
        for button in (self.scan_button, self.folder_button, self.remove_button, self.restore_button):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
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
        self.restore_button.clicked.connect(self.restore_removed)
        self.folder_button.clicked.connect(self.open_folder)
        self.table.cellDoubleClicked.connect(lambda *_: self.open_folder())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.search.textChanged.connect(self.render)
        self.load()
        self.render()
        if auto_scan:
            QTimer.singleShot(0, self.scan)

    def message(self, text):
        self.state.setText(text)
        self.context.show_status(text)
        self.context.append_log(text, source='工程管理')

    def load(self):
        try:
            if not self.storage.exists():
                return
            data = json.loads(self.storage.read_text(encoding="utf-8"))
            manual, hidden = data["manual_projects"], data["hidden_projects"]
            if (not isinstance(manual, list) or not isinstance(hidden, list)
                    or any(not isinstance(p, str) or not p for p in hidden)
                    or any(not isinstance(row, dict) or not isinstance(row.get("path"), str)
                           or not row["path"] or not isinstance(row.get("added", ""), str) for row in manual)):
                raise ValueError("工程记录格式无效")
            self.manual = {path_key(row["path"]): row for row in manual}
            self.hidden = {path_key(p) for p in hidden}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.storage_error = True
            self.message(f"工程记录读取失败，已保留原文件并暂停记录修改：{exc}")

    def save(self, manual, hidden):
        if self.storage_error:
            self.message(f"请先修复工程记录文件并重启：{self.storage}")
            return False
        try:
            self.storage.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.storage.with_suffix(".tmp")
            temporary.write_text(json.dumps(dict(manual_projects=list(manual.values()),
                                                hidden_projects=sorted(hidden)), ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.storage)
        except OSError as exc:
            self.message(f"工程记录保存失败：{exc}")
            return False
        self.manual, self.hidden = manual, hidden
        return True

    def render(self, *_):
        selected = self.selected_key()
        rows = {key: dict(path=row["path"], name=Path(row["path"]).stem, version="待校验",
                          source="手动添加", warning="待刷新校验", recent="", added=row.get("added", ""))
                for key, row in self.manual.items()}
        rows.update(self.detected)
        query = self.search.text().strip().casefold()
        values = [row for key, row in rows.items() if key not in self.hidden
                  and (not query or query in " ".join(str(v) for v in row.values()).casefold())]
        values.sort(key=lambda r: (r.get("recent", ""), r.get("added", ""), r["name"].casefold()), reverse=True)
        self.table.setRowCount(len(values))
        for index, row in enumerate(values):
            recent = format_recent_time(row.get("recent", ""))
            for column, value in enumerate((row["name"], row["version"], recent or "—", row["path"],
                                            row["source"], "不可用" if row.get("warning") else "可用")):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, path_key(row["path"]))
                item.setToolTip("\n".join(filter(None, [value, row.get("warning", ""),
                                                       row.get("description", ""), row.get("association", "")])))
                if column == 0 and row.get("thumbnail"):
                    reader = QImageReader(row["thumbnail"])
                    reader.setScaledSize(QSize(48, 48))
                    image = reader.read()
                    if not image.isNull():
                        item.setIcon(QIcon(QPixmap.fromImage(image)))
                self.table.setItem(index, column, item)
            if path_key(row["path"]) == selected:
                self.table.selectRow(index)
        self.selection_changed()

    def selected_key(self):
        item = self.table.item(self.table.currentRow(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def selection_changed(self):
        idle = self.process.state() == QProcess.ProcessState.NotRunning and not self.closing
        selected = self.selected_key() is not None
        self.remove_button.setEnabled(idle and selected and not self.storage_error)
        self.folder_button.setEnabled(idle and selected)
        self.restore_button.setEnabled(idle and bool(self.hidden) and not self.storage_error)

    def busy(self, active):
        for widget in (self.scan_button, self.browse_button, self.add_button, self.path_input):
            widget.setEnabled(not active)
        self.selection_changed()
        if active:
            for widget in (self.remove_button, self.restore_button, self.folder_button):
                widget.setEnabled(False)

    def start(self, operation, path=""):
        if self.closing or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.operation = operation
        self.timed_out = False
        self.busy(True)
        self.message("正在发现本机工程…" if operation == "scan" else "正在校验工程…")
        self.process.start(sys.executable, [str(Path(__file__).with_name("worker.py"))])
        self.process.write(json.dumps(dict(operation=operation, path=path,
                                           manual=list(self.manual.values())), ensure_ascii=True).encode("utf-8"))
        self.process.closeWriteChannel()
        self.timeout.start()

    def scan(self):
        self.start("scan")

    def add_path(self):
        path = self.path_input.text().strip().strip('"')
        if path:
            self.start("inspect", path)
        else:
            self.message("请先输入或选择本地工程。")

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择本地 UE 工程", "", "Unreal 工程 (*.uproject)")
        if path:
            self.path_input.setText(path)
            self.add_path()

    def remove_path(self):
        key = self.selected_key()
        if key is None:
            return
        if self.save(dict(self.manual), self.hidden | {key}):
            self.render()
            self.message("已从列表移除，工程文件保留；刷新及重启后仍保持隐藏，可重新添加或恢复。")

    def restore_removed(self):
        if self.save(dict(self.manual), set()):
            self.scan()

    def open_folder(self):
        key = self.selected_key()
        row = self.detected.get(key) or self.manual.get(key)
        if row:
            folder = Path(row["path"]).parent
            if not folder.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self.message("工程目录不存在或无法打开。")

    def project_path(self):
        key = self.selected_key()
        row = self.detected.get(key) or self.manual.get(key)
        return Path(row["path"]) if row else None

    def create_context_menu(self, position):
        item = self.table.itemAt(position)
        if item is None or self.closing:
            return None
        self.table.selectRow(item.row())
        menu = QMenu(self)
        key = self.selected_key()
        row = self.detected.get(key) or self.manual.get(key) or {}
        path = Path(row["path"]) if row.get("path") else None
        idle = self.process.state() == QProcess.ProcessState.NotRunning
        for name, callback, enabled in (
            ("直接打开工程", self.open_project, idle and bool(path and path.is_file())),
            ("编译工程", self.compile_project, idle and bool(path and path.is_file())),
            ("打开目录", self.open_folder, idle and bool(path and path.parent.is_dir())),
            ("移除", self.remove_path, idle and not self.storage_error),
        ):
            action = menu.addAction(name)
            action.setEnabled(enabled)
            action.triggered.connect(callback)
        if hasattr(self.context, "collect_menu_actions"):
            payload = {
                "project_path": str(path) if path else "",
                "project_dir": str(path.parent) if path else "",
                "project_name": row.get("name") or (path.stem if path else ""),
                "project_version": row.get("version", ""),
                "engine_association": row.get("association", ""),
                "idle": idle,
                "parent_widget": self,
            }
            extra_actions = self.context.collect_menu_actions(PROJECT_CONTEXT_MENU_SLOT, payload)
            if extra_actions:
                added_sep = False
                for spec in extra_actions:
                    if spec.separator_before or not added_sep:
                        menu.addSeparator()
                        added_sep = True
                    action = menu.addAction(spec.label)
                    action.setEnabled(bool(spec.enabled))
                    if spec.tooltip:
                        action.setToolTip(spec.tooltip)
                    action.triggered.connect(lambda checked=False, cb=spec.callback: cb())
        return menu

    def context_menu(self, position):
        menu = self.create_context_menu(position)
        if menu is not None:
            menu.exec(self.table.viewport().mapToGlobal(position))
            menu.deleteLater()

    def open_project(self):
        path = self.project_path()
        if path is None:
            return
        if not path.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.message("工程不存在或无法打开，请检查 Windows 的 .uproject 文件关联。")
        else:
            self.message("已请求使用工程关联的 Unreal Engine 打开：" + path.stem)

    def compile_project(self):
        path = self.project_path()
        if path is None or not path.is_file():
            self.message("工程文件不存在，无法编译。")
            return
        key = path_key(path)
        dialog = self.build_dialogs.get(key)
        if dialog is None:
            dialog = ProjectBuildDialog(str(path), self.context.project_root / "logs/project_builds", self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.build_dialogs[key] = dialog
            dialog.finished.connect(lambda _, k=key: self.release_build(k))
            dialog.show()
        else:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()

    def release_build(self, key):
        dialog = self.build_dialogs.pop(key, None)
        if dialog is not None:
            dialog.setParent(None)

    def expired(self):
        self.timed_out = True
        self.process.kill()

    def process_error(self, error):
        if not self.closing and error == QProcess.ProcessError.FailedToStart:
            self.timeout.stop()
            self.busy(False)
            self.message(f"工程扫描进程无法启动：{self.process.errorString()}")

    def finished(self, code, status):
        self.timeout.stop()
        if self.closing:
            return
        self.busy(False)
        stdout = bytes(self.process.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
        stderr = bytes(self.process.readAllStandardError()).decode("utf-8-sig", errors="replace").strip()
        if self.timed_out:
            self.message("工程操作超时（30 秒），保留原列表，请重试。")
            return
        try:
            data = json.loads(stdout)
            if code or status != QProcess.ExitStatus.NormalExit:
                raise ValueError(f"退出码 {code}：{data.get('error') or stderr or '进程异常退出'}")
            if self.operation == "inspect":
                key = path_key(data["path"])
                manual = dict(self.manual)
                added = datetime.now(BEIJING_TIME).isoformat(timespec="seconds")
                manual[key] = dict(path=data["path"], added=added)
                if not self.save(manual, self.hidden - {key}):
                    return
                previous = self.detected.get(key, {})
                self.detected[key] = dict(data, source="手动添加", recent=previous.get("recent", ""), added=added)
                self.message("工程已添加并保存；相同路径自动合并。")
            else:
                self.detected = {path_key(row["path"]): row for row in data["projects"]}
                count = sum(key not in self.hidden for key in self.detected)
                self.message(f"发现 {count} 个工程，已隐藏 {len(self.hidden)} 项。" +
                             (" 部分目录读取失败：" + "；".join(data["errors"]) if data["errors"] else ""))
            self.render()
        except (ValueError, KeyError, TypeError) as exc:
            self.message(f"工程操作失败：{exc}")

    def shutdown(self):
        self.closing = True
        for dialog in list(self.build_dialogs.values()):
            dialog.close()
        self.timeout.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1500)


class ProjectManagerPlugin(LauncherPlugin):
    info = PluginInfo("project.manager", "工程管理", "发现本机 UE 工程、手动添加及管理最近工程", version="1.0", order=6)

    def create_widget(self, context):
        self.page = ProjectPage(context)
        return self.page

    def shutdown(self):
        if hasattr(self, "page"):
            self.page.shutdown()


def create_plugin():
    return ProjectManagerPlugin()
