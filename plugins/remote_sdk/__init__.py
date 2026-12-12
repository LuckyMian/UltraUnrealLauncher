"""远程自动化 SDK 插件。"""
import hashlib
import os
from pathlib import Path

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from launcher.plugin_api import LauncherPlugin, PluginInfo

from .commands.pack import repository
from .event_outbox import Outbox
from .service import SDK


class AutomationPlugin(LauncherPlugin):
    info = PluginInfo('remote.sdk', '自动化 SDK', '云天明自动打包与任务回报', version='1.0', order=13)
    sdk = None
    box = None
    lock = None

    def create_widget(self, context):
        self.context = context
        page = QWidget()
        self.page = page
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 20)
        title = QLabel('自动化 SDK')
        title.setObjectName('title')
        layout.addWidget(title)
        self.status = QLabel('正在检查服务')
        layout.addWidget(self.status)
        self.timer = QTimer(page)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.initialize)
        self.timer.start(0)
        return page

    def initialize(self):
        transport = self.context.get_service('remote.transport')
        executor = self.context.get_service('auto_pack.executor')
        if not transport or not hasattr(transport, 'set_hello_fields'):
            self.status.setText('远程通信服务不可用')
            return
        key = hashlib.sha256(os.path.normcase(str(self.context.project_root.resolve())).encode()).hexdigest()[:20]
        folder = Path(os.getenv('LOCALAPPDATA') or Path.home()) / 'UltraUnrealLauncher' / 'remote_sdk' / key
        folder.mkdir(parents=True, exist_ok=True)
        self.lock = QLockFile(str(folder / 'tasks.lock'))
        self.lock.setStaleLockTime(0)
        if not self.lock.tryLock(0):
            self.status.setText('任务库已被其他实例占用')
            return
        self.box = Outbox(folder / 'tasks.sqlite3')
        self.box.db.execute('CREATE TABLE IF NOT EXISTS allowed(url TEXT PRIMARY KEY)')
        allowed = {row[0] for row in self.box.db.execute('SELECT url FROM allowed')}
        self.sdk = SDK(transport, executor, self.box, allowed, self.page)
        if not executor or not executor.available():
            self.status.setText('自动打包依赖未就绪')
            return
        self.status.setText('机器 ID：' + self.box.machine)
        layout = self.page.layout()
        layout.addWidget(QLabel('允许远程打包的 SVN 仓库（每行一个完整地址）'))
        self.urls = QPlainTextEdit()
        self.urls.setPlainText('\n'.join(sorted(allowed)))
        layout.addWidget(self.urls)
        save = QPushButton('保存仓库授权')
        save.clicked.connect(self.save)
        layout.addWidget(save)

    def save(self):
        try:
            urls = {repository(s.strip()) for s in self.urls.toPlainText().splitlines() if s.strip()}
        except ValueError:
            self.status.setText('地址无效，请使用不含凭据的完整 SVN 地址')
            return
        with self.box.db:
            self.box.db.execute('DELETE FROM allowed')
            self.box.db.executemany('INSERT INTO allowed VALUES(?)', [(url,) for url in urls])
        self.sdk.pack.allowed = urls
        self.sdk.refresh()
        self.status.setText(f'已授权 {len(urls)} 个仓库，请重新连接 ERP DEV')

    def shutdown(self):
        self.timer.stop()
        if self.sdk:
            self.sdk.close()
        if self.box:
            self.box.db.close()
        if self.lock and self.lock.isLocked():
            self.lock.unlock()


def create_plugin():
    return AutomationPlugin()
