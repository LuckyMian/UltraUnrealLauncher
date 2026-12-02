"""PyDracula 主题引擎、皮肤注册表与外观设置插件测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from launcher.theme import ThemeConfig, ThemeManager, build_stylesheet
from launcher.themes import DEFAULT_SKIN_ID, SkinRegistry
from launcher.window import LauncherWindow
from plugins.appearance_settings import AppearanceSettingsPlugin

ROOT = Path(__file__).resolve().parents[1]
APP = QApplication.instance() or QApplication([])


class ThemeAndAppearanceTests(unittest.TestCase):
    def test_all_builtin_pydracula_skins_generate_complete_qss(self):
        registry = SkinRegistry()
        skins = registry.list_skins()
        skin_ids = [skin.id for skin in skins]
        for expected in (
            "py_dracula_dark",
            "py_dracula_light",
            "py_dracula_cyberpunk",
            "py_dracula_unreal",
            "py_dracula_nord",
            "py_dracula_emerald",
        ):
            self.assertIn(expected, skin_ids)

        for skin in skins:
            stylesheet = build_stylesheet(
                ThemeConfig(skin_id=skin.id, font_family="Segoe UI", font_size=16),
                registry=registry,
            )
            self.assertNotIn("{{ICON_DIR}}", stylesheet)
            self.assertIn("QFrame#bgApp", stylesheet)
            self.assertIn("QFrame#leftMenuBg", stylesheet)
            self.assertIn("QFrame#contentTopBg", stylesheet)
            self.assertIn("QScrollBar:vertical", stylesheet)
            self.assertIn("QCheckBox::indicator", stylesheet)
            self.assertIn("QTableWidget", stylesheet)
            self.assertIn("font-size: 16px", stylesheet)
            self.assertIn("QPlainTextEdit#cmdLogView", stylesheet)
            self.assertIn("background-color: #0f131a", stylesheet)
            self.assertIn("font-family: 'Consolas'", stylesheet)

        self.assertEqual(ThemeConfig(font_size=1).font_size, 10)
        self.assertEqual(ThemeConfig(font_size=99).font_size, 22)

    def test_legacy_config_migration_and_corrupt_fallback(self):
        with TemporaryDirectory() as temporary:
            storage = Path(temporary) / "appearance.json"
            user_skins = Path(temporary) / "skins"

            # 旧版 daylight 预设应平滑迁移到 py_dracula_light
            storage.write_text(
                json.dumps({"preset": "daylight", "font_family": "Segoe UI", "font_size": 15, "background_color": "#ffffff"}),
                encoding="utf-8",
            )
            migrated = ThemeManager(storage=storage, user_skins_dir=user_skins)
            self.assertEqual(migrated.config.skin_id, "py_dracula_light")
            self.assertEqual(migrated.config.font_family, "Segoe UI")
            self.assertEqual(migrated.config.font_size, 15)

            # 旧版 nord 预设应迁移到 py_dracula_nord
            storage.write_text(json.dumps({"preset": "nord"}), encoding="utf-8")
            migrated_nord = ThemeManager(storage=storage, user_skins_dir=user_skins)
            self.assertEqual(migrated_nord.config.skin_id, "py_dracula_nord")

            # 保存与重读
            saved = ThemeConfig("py_dracula_cyberpunk", "Segoe UI", 17, False)
            migrated_nord.save(saved)
            reloaded = ThemeManager(storage=storage, user_skins_dir=user_skins)
            self.assertEqual(reloaded.config, saved)

            # 损坏 JSON 安全回退
            storage.write_text("{broken", encoding="utf-8")
            fallback = ThemeManager(storage=storage, user_skins_dir=user_skins)
            self.assertEqual(fallback.config, ThemeConfig())

    def test_custom_user_qss_skin_discovery_and_upstream_icon_rewrite(self):
        with TemporaryDirectory() as temporary:
            storage = Path(temporary) / "appearance.json"
            user_skins = Path(temporary) / "skins"
            user_skins.mkdir()
            custom_qss = user_skins / "my_dracula_custom.qss"
            custom_qss.write_text(
                "QMainWindow { background-color: #121212; color: #eeeeee; }\n"
                "QCheckBox::indicator:checked { image: url(:/icons/images/icons/cil-check-alt.png); }\n",
                encoding="utf-8",
            )
            manager = ThemeManager(storage=storage, user_skins_dir=user_skins)
            ids = [skin.id for skin in manager.list_skins()]
            self.assertIn("my_dracula_custom", ids)

            qss = build_stylesheet(ThemeConfig(skin_id="my_dracula_custom"), registry=manager.registry)
            self.assertIn("background-color: #121212", qss)
            self.assertNotIn(":/icons/images/icons/cil-check-alt.png", qss)
            self.assertIn("check_light.svg", qss)
            self.assertIn("QPlainTextEdit#cmdLogView", qss)

    def test_appearance_plugin_skin_cards_switch_save_and_reset(self):
        with TemporaryDirectory() as temporary:
            storage = Path(temporary) / "appearance.json"
            user_skins = Path(temporary) / "skins"
            manager = ThemeManager(storage=storage, user_skins_dir=user_skins)
            context = PluginContext(ROOT, manager)
            plugin = AppearanceSettingsPlugin()
            page = plugin.create_widget(context)
            self.addCleanup(page.deleteLater)

            self.assertEqual(plugin.info.id, "appearance.settings")
            self.assertEqual(plugin.info.name, "外观设置")
            self.assertGreaterEqual(len(page.skin_cards), 6)
            self.assertIn("py_dracula_light", page.skin_cards)

            changed = []
            manager.changed.connect(changed.append)
            page.skin_cards["py_dracula_light"].apply_button.click()
            APP.processEvents()
            self.assertEqual(manager.config.skin_id, "py_dracula_light")
            self.assertTrue(changed)

            page.font_size_spin.setValue(16)
            page.custom_titlebar_check.setChecked(False)
            page.save_button.click()
            reloaded = ThemeManager(storage=storage, user_skins_dir=user_skins)
            self.assertEqual(reloaded.config.skin_id, "py_dracula_light")
            self.assertEqual(reloaded.config.font_size, 16)
            self.assertFalse(reloaded.config.use_custom_titlebar)

            page.reset_button.click()
            self.assertEqual(manager.config.skin_id, DEFAULT_SKIN_ID)
            self.assertTrue(manager.config.use_custom_titlebar)

    def test_pydracula_window_shell_sidebar_and_titlebar_toggle(self):
        with TemporaryDirectory() as temporary:
            manager = ThemeManager(
                storage=Path(temporary) / "appearance.json",
                user_skins_dir=Path(temporary) / "skins",
            )
            window = LauncherWindow(ROOT, theme_manager=manager)
            self.addCleanup(window.close)
            self.assertEqual(manager.config.skin_id, DEFAULT_SKIN_ID)
            self.assertTrue(window.uses_custom_titlebar())

            manager.apply(ThemeConfig(skin_id="py_dracula_light", use_custom_titlebar=False), save=False)
            APP.processEvents()
            self.assertEqual(manager.config.skin_id, "py_dracula_light")
            self.assertFalse(window.uses_custom_titlebar())

            window.toggle_sidebar()
            self.assertFalse(window._sidebar_expanded)
            window.toggle_sidebar()
            self.assertTrue(window._sidebar_expanded)

    def test_plugin_manager_discovers_appearance_plugin(self):
        with TemporaryDirectory() as temporary:
            manager = ThemeManager(
                storage=Path(temporary) / "appearance.json",
                user_skins_dir=Path(temporary) / "skins",
            )
            context = PluginContext(ROOT, manager)
            plugin_manager = PluginManager(ROOT / "plugins", context)
            plugin_manager.load()
            self.addCleanup(plugin_manager.shutdown)
            self.assertIn("appearance.settings", [item.info.id for item in plugin_manager.loaded])
            self.assertFalse(plugin_manager.errors)


if __name__ == "__main__":
    unittest.main()
