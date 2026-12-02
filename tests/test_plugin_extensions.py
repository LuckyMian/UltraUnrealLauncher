"""跨插件服务注册表、菜单扩展点插槽及可选依赖降级集成测试。"""

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import MenuActionSpec, PluginContext
from launcher.plugin_manager import PluginManager


class PluginExtensionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_service_registry_and_owner_cleanup(self):
        context = PluginContext(Path.cwd())
        service = {"version": 1}
        context.register_service("demo.service", service, owner_id="demo.owner")
        self.assertTrue(context.has_service("demo.service"))
        self.assertIs(context.get_service("demo.service"), service)

        context.unregister_owner("demo.owner")
        self.assertFalse(context.has_service("demo.service"))
        self.assertIsNone(context.get_service("demo.service"))

    def test_menu_contributor_ordering_and_exception_isolation(self):
        context = PluginContext(Path.cwd())
        called = []

        def broken_contributor(_payload):
            raise RuntimeError("模拟扩展异常")

        def late_contributor(payload):
            return [MenuActionSpec(label="后置项", callback=lambda: called.append(payload["id"]), order=200)]

        def early_contributor(payload):
            return [MenuActionSpec(label="前置项", callback=lambda: called.append("early"), order=10)]

        context.register_menu_contributor("demo.slot", broken_contributor, owner_id="bad")
        context.register_menu_contributor("demo.slot", late_contributor, owner_id="late")
        context.register_menu_contributor("demo.slot", early_contributor, owner_id="early")

        actions = context.collect_menu_actions("demo.slot", {"id": 42})
        self.assertEqual([a.label for a in actions], ["前置项", "后置项"])
        actions[0].callback()
        actions[1].callback()
        self.assertEqual(called, ["early", 42])

        context.unregister_owner("early")
        actions_after = context.collect_menu_actions("demo.slot", {"id": 42})
        self.assertEqual([a.label for a in actions_after], ["后置项"])

    def _make_fake_project(self, base: Path) -> Path:
        project_dir = base / "DemoGame"
        project_dir.mkdir(parents=True)
        uproject = project_dir / "DemoGame.uproject"
        uproject.write_text(json.dumps({"FileVersion": 3, "EngineAssociation": "5.8"}), encoding="utf-8")
        return uproject

    def test_project_context_menu_without_engine_manager(self):
        """仅有 project_manager、无 engine_manager 时，加载不报错且右键菜单不显示管理工程插件按钮。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugins_dir = root / "plugins"
            plugins_dir.mkdir()
            shutil.copytree(Path("plugins/project_manager"), plugins_dir / "project_manager")
            uproject = self._make_fake_project(root)

            context = PluginContext(root)
            manager = PluginManager(plugins_dir, context)
            try:
                manager.load()
                self.assertEqual(manager.errors, [])
                self.assertEqual([p.info.id for p in manager.loaded], ["project.manager"])
                page = manager.loaded[0].widget
                page.detected = {
                    os.path.normcase(str(uproject.resolve())): {
                        "name": "DemoGame",
                        "version": "5.8",
                        "path": str(uproject.resolve()),
                        "source": "手动添加",
                        "association": "5.8",
                    }
                }
                page.render()
                rect = page.table.visualRect(page.table.model().index(0, 0))
                menu = page.create_context_menu(rect.center())
                self.assertIsNotNone(menu)
                labels = [a.text() for a in menu.actions() if not a.isSeparator()]
                self.assertIn("直接打开工程", labels)
                self.assertNotIn("管理工程插件…", labels)
                menu.deleteLater()
            finally:
                manager.shutdown()

    def test_project_context_menu_with_engine_manager_regardless_of_load_order(self):
        """即使 project_manager 先于 engine_manager 加载，右键菜单仍能动态注入管理工程插件按钮。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugins_dir = root / "plugins"
            plugins_dir.mkdir()
            # 用目录名强制 project_manager 排在 engine_manager 之前加载，验证加载顺序无关。
            shutil.copytree(Path("plugins/project_manager"), plugins_dir / "a_project_manager")
            shutil.copytree(Path("plugins/engine_manager"), plugins_dir / "z_engine_manager")
            uproject = self._make_fake_project(root)

            context = PluginContext(root)
            manager = PluginManager(plugins_dir, context)
            try:
                manager.load()
                self.assertEqual(manager.errors, [])
                self.assertTrue(context.has_service("engine.discovery"))
                project_plugin = next(p for p in manager.loaded if p.info.id == "project.manager")
                page = project_plugin.widget
                page.detected = {
                    os.path.normcase(str(uproject.resolve())): {
                        "name": "DemoGame",
                        "version": "5.8",
                        "path": str(uproject.resolve()),
                        "source": "手动添加",
                        "association": "5.8",
                    }
                }
                page.render()
                rect = page.table.visualRect(page.table.model().index(0, 0))
                menu = page.create_context_menu(rect.center())
                self.assertIsNotNone(menu)
                labels = [a.text() for a in menu.actions() if not a.isSeparator()]
                self.assertIn("管理工程插件…", labels)
                action = next(a for a in menu.actions() if a.text() == "管理工程插件…")
                self.assertTrue(action.isEnabled())
                menu.deleteLater()
            finally:
                manager.shutdown()
                self.assertFalse(context.has_service("engine.discovery"))
                self.assertEqual(context.collect_menu_actions("project_manager.project_context_menu", {}), [])


if __name__ == "__main__":
    unittest.main()
