"""验证每个插件均维护 README.md，且版本号、插件 ID 与更新日志保持一致。"""

from pathlib import Path
import inspect
import re
import unittest

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager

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


if __name__ == "__main__":
    unittest.main()
