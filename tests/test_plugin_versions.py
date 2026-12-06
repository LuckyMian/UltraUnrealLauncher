"""验证每个插件均维护 README.md，且版本号、插件 ID 与更新日志保持一致。"""

from pathlib import Path
import inspect
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from launcher.plugin_api import PluginContext, PluginInfo
from launcher.plugin_manager import PluginManager
from launcher.plugin_readme import PluginReadmeDialog, _find_direct_box_layout

ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = ROOT / "plugins"
app = QApplication.instance() or QApplication([])

VERSION_LINE_RE = re.compile(r"^\s*-\s*\*\*当前版本\*\*[：:]\s*`([^`]+)`\s*$", re.MULTILINE)
PLUGIN_ID_LINE_RE = re.compile(r"^\s*-\s*\*\*插件\s*ID\*\*[：:]\s*`([^`]+)`\s*$", re.MULTILINE)
VERSION_FORMAT_RE = re.compile(r"^\d+\.\d+$")


class PluginVersionTests(unittest.TestCase):
    def test_every_plugin_has_valid_readme_and_matching_version(self):
        plugin_dirs = sorted(
            p for p in PLUGINS_DIR.iterdir()
            if p.is_dir() and not p.name.startswith("_") and (p / "__init__.py").is_file()
        )
        self.assertGreaterEqual(len(plugin_dirs), 9)

        manager = PluginManager(PLUGINS_DIR, PluginContext(ROOT))
        manager.load()
        self.addCleanup(manager.shutdown)
        self.assertFalse(manager.errors, f"插件加载存在错误：{manager.errors}")

        loaded_by_dir: dict[str, object] = {}
        for loaded in manager.loaded:
            source_file = Path(inspect.getfile(loaded.instance.__class__)).resolve()
            rel = source_file.relative_to(PLUGINS_DIR.resolve())
            loaded_by_dir[rel.parts[0]] = loaded

        for plugin_dir in plugin_dirs:
            readme = plugin_dir / "README.md"
            self.assertTrue(readme.is_file(), f"插件目录缺少 README.md：{plugin_dir}")

            text = readme.read_text(encoding="utf-8")
            ver_match = VERSION_LINE_RE.search(text)
            self.assertIsNotNone(ver_match, f"{readme} 缺少「- **当前版本**：`X.Y`」字段")
            readme_version = ver_match.group(1).strip()
            self.assertRegex(
                readme_version,
                VERSION_FORMAT_RE,
                f"{readme} 版本号格式应为 X.Y（如 1.0），实际为：{readme_version}",
            )

            changelog_heading = re.compile(
                rf"^###\s+v{re.escape(readme_version)}(?:\b|（|\()",
                re.MULTILINE,
            )
            self.assertRegex(
                text,
                changelog_heading,
                f"{readme} 更新日志缺少当前版本条目 ### v{readme_version}",
            )

            id_match = PLUGIN_ID_LINE_RE.search(text)
            self.assertIsNotNone(id_match, f"{readme} 缺少「- **插件 ID**：`<id>`」字段")
            readme_id = id_match.group(1).strip()

            self.assertIn(plugin_dir.name, loaded_by_dir, f"插件未能通过 PluginManager 加载：{plugin_dir.name}")
            loaded = loaded_by_dir[plugin_dir.name]
            self.assertEqual(
                loaded.info.id,
                readme_id,
                f"{plugin_dir.name} 的 PluginInfo.id ({loaded.info.id}) 与 README.md ({readme_id}) 不一致",
            )
            self.assertEqual(
                loaded.info.version,
                readme_version,
                f"{plugin_dir.name} 的 PluginInfo.version ({loaded.info.version}) 与 README.md ({readme_version}) 不一致",
            )

    def test_every_plugin_page_shows_clickable_version_under_title(self):
        manager = PluginManager(PLUGINS_DIR, PluginContext(ROOT))
        manager.load()
        self.addCleanup(manager.shutdown)
        self.assertFalse(manager.errors)

        for loaded in manager.loaded:
            title_labels = loaded.widget.findChildren(QLabel, "title")
            self.assertTrue(title_labels, f"插件 {loaded.info.id} 页面缺少 title 标题")
            title_label = title_labels[0]

            version_btn = loaded.widget.findChild(QPushButton, "pluginVersionLink")
            self.assertIsNotNone(version_btn, f"插件 {loaded.info.id} 标题下方缺少可点击版本号链接")
            self.assertIn(f"v{loaded.info.version}", version_btn.text())

            version_bar = version_btn.parentWidget()
            owner = title_label.parentWidget() or loaded.widget
            title_pos = _find_direct_box_layout(owner.layout(), title_label)
            bar_pos = _find_direct_box_layout(owner.layout(), version_bar)
            self.assertIsNotNone(title_pos, f"插件 {loaded.info.id} 无法定位 title 所在布局")
            self.assertIsNotNone(bar_pos, f"插件 {loaded.info.id} 无法定位版本号栏所在布局")
            self.assertIs(title_pos[0], bar_pos[0], f"插件 {loaded.info.id} 版本号栏与标题不在同一布局中")
            self.assertEqual(
                bar_pos[1],
                title_pos[1] + 1,
                f"插件 {loaded.info.id} 版本号栏未紧跟在标题正下方",
            )

        # 验证点击版本号链接会触发打开 README 弹窗
        sample = manager.loaded[0]
        sample_btn = sample.widget.findChild(QPushButton, "pluginVersionLink")
        with patch("launcher.plugin_readme.open_plugin_readme") as mocked_open:
            sample_btn.click()
            mocked_open.assert_called_once()
            args, _ = mocked_open.call_args
            self.assertEqual(args[0].id, sample.info.id)
            self.assertEqual(args[1], sample.directory)

    def test_readme_dialog_renders_markdown_and_handles_missing_readme(self):
        oss_dir = PLUGINS_DIR / "oss_publisher"
        info = PluginInfo("oss.publisher", "OSS 发布管理", "测试描述", version="1.0")
        dialog = PluginReadmeDialog(info, oss_dir)
        self.addCleanup(dialog.close)
        self.assertIn("OSS 发布管理", dialog.windowTitle())
        self.assertIn("v1.0", dialog.windowTitle())
        self.assertTrue(dialog.open_file_btn.isEnabled())
        self.assertTrue(dialog.open_dir_btn.isEnabled())
        self.assertIn("更新日志", dialog.viewer.toPlainText())

        with TemporaryDirectory() as tmp:
            empty_dir = Path(tmp)
            fallback_info = PluginInfo("demo.plugin", "示例插件", "无文档兜底测试", version="1.2")
            fallback = PluginReadmeDialog(fallback_info, empty_dir)
            self.addCleanup(fallback.close)
            self.assertFalse(fallback.open_file_btn.isEnabled())
            self.assertTrue(fallback.open_dir_btn.isEnabled())
            self.assertIn("暂未提供", fallback.viewer.toPlainText())


if __name__ == "__main__":
    unittest.main()
