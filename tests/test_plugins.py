"""验证真实插件集成，以及坏插件和重复标识的隔离。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton
from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from launcher.window import LauncherWindow

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class PluginTests(unittest.TestCase):
    def test_navigation_and_plugin_interaction(self):
        window = LauncherWindow(ROOT)
        self.addCleanup(window.close)
        window.show()
        app.processEvents()
        self.assertFalse(window.manager.errors)
        self.assertEqual(
            [p.info.id for p in window.manager.loaded],
            ["hardware.info", "engine.manager", "project.manager", "auto.pack", "oss.publisher", "appearance.settings",
             "vcs.manager", "debug.info", "remote.bridge", "remote.sdk", "debug.actions"],
        )
        self.assertEqual(window.menu.count(), 11)
        self.assertIs(window.pages.currentWidget(), window.home)
        self.assertEqual(window.menu.currentRow(), -1)
        for index, plugin in enumerate(window.manager.loaded):
            if plugin.info.id in ('remote.sdk', 'remote.bridge', 'auto.pack'):
                window.menu.setCurrentRow(index)
                app.processEvents()
                self.assertIs(window.pages.currentWidget(), plugin.widget)
        window.home_button.click()
        self.assertTrue(window.grab().save(str(ROOT / "logs" / "home-window.png")))
        debug_index = next(i for i, plugin in enumerate(window.manager.loaded) if plugin.info.id == "debug.actions")
        window.home.module_buttons[debug_index].click()
        self.assertIs(window.pages.currentWidget(), window.manager.loaded[debug_index].widget)
        window.home_button.click()
        self.assertIs(window.pages.currentWidget(), window.home)
        self.assertEqual(window.menu.currentRow(), -1)
        window.menu.setCurrentRow(debug_index)
        page = window.pages.currentWidget()
        message = page.findChild(QLineEdit, "message_input")
        result = page.findChild(QLabel, "result_label")
        send = page.findChild(QPushButton, "send_button")
        send.click()
        self.assertIn("请先输入", result.text())
        message.setText("测试消息")
        send.click()
        self.assertEqual(result.text(), "第 1 次发送：测试消息")
        self.assertIn("已发送 1 条", window.statusBar().currentMessage())
        info_index = next(i for i, plugin in enumerate(window.manager.loaded) if plugin.info.id == "debug.info")
        window.menu.setCurrentRow(info_index)
        window.pages.currentWidget().findChild(QPushButton, "refresh_button").click()
        self.assertEqual(window.statusBar().currentMessage(), "运行信息已刷新")
        window.menu.setCurrentRow(debug_index)
        self.assertIs(window.pages.currentWidget(), page)
        self.assertEqual(result.text(), "第 1 次发送：测试消息")
        page.findChild(QPushButton, "reset_button").click()
        self.assertEqual(message.text(), "")
        self.assertEqual(result.text(), "尚未发送测试消息")
        window.menu.setCurrentRow(info_index)
        app.processEvents()
        (ROOT / "logs").mkdir(exist_ok=True)
        self.assertTrue(window.grab().save(str(ROOT / "logs" / "plugin-window.png")))

    def test_fault_isolation_duplicates_relative_import_and_shutdown(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            good = directory / "a_good"
            good.mkdir()
            (good / "helper.py").write_text("NAME = '测试插件'", encoding="utf-8")
            source = '''from .helper import NAME
from PySide6.QtWidgets import QWidget
from launcher.plugin_api import LauncherPlugin, PluginInfo
class Plugin(LauncherPlugin):
    info = PluginInfo("test.same", NAME)
    stopped = False
    def create_widget(self, context):
        return QWidget()
    def shutdown(self):
        self.stopped = True
def create_plugin():
    return Plugin()
'''
            (good / "__init__.py").write_text(source, encoding="utf-8")
            duplicate = directory / "b_duplicate"
            duplicate.mkdir()
            (duplicate / "helper.py").write_text("NAME = '重复插件'", encoding="utf-8")
            (duplicate / "__init__.py").write_text(source, encoding="utf-8")
            broken = directory / "c_broken"
            broken.mkdir()
            (broken / "__init__.py").write_text("raise RuntimeError('故障测试')", encoding="utf-8")
            manager = PluginManager(directory, PluginContext(ROOT))
            with self.assertLogs("launcher.plugin_manager", level="ERROR"):
                manager.load()
            self.assertEqual(len(manager.loaded), 1)
            self.assertEqual(len(manager.errors), 2)
            self.assertIn("ID 重复", manager.errors[0])
            self.assertIn("故障测试", manager.errors[1])
            instance = manager.loaded[0].instance
            manager.shutdown()
            self.assertTrue(instance.stopped)
            self.assertEqual(manager.loaded, [])

    def test_missing_plugin_directory(self):
        with TemporaryDirectory() as temporary:
            window = LauncherWindow(Path(temporary))
            self.addCleanup(window.close)
            self.assertEqual(window.menu.count(), 0)
            self.assertEqual(len(window.manager.errors), 1)
            self.assertIsNotNone(window.pages.currentWidget())
            self.assertIs(window.pages.currentWidget(), window.home)


if __name__ == "__main__":
    unittest.main()
