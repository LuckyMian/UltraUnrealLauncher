"""阶段 1 服务契约与 SVN 地址兼容性回归测试。"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.oss_publisher.config_store import ConfigStore
from plugins.oss_publisher.service import OssPublisherService
from plugins.vcs_manager import VcsCheckerService, VcsProfileService


app = QApplication.instance() or QApplication([])


class OssSvnUrlAndServicesTests(unittest.TestCase):
    def test_svn_url_round_trip_and_legacy_preset(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "oss_publisher.json"
            path.write_text(json.dumps({"schema_version": 1, "presets": [{"id": "legacy", "preset_name": "旧配置", "project_root": temp}], "last_preset_id": "legacy"}, ensure_ascii=False), encoding="utf-8")
            store = ConfigStore(path)
            self.assertEqual(store.presets[0].get("svn_url", ""), "")
            store.presets = [{"id": "legacy", "preset_name": "旧配置", "project_root": temp, "svn_url": "https://svn.example/game"}]
            store.last_preset_id = "legacy"
            store.save()
            self.assertEqual(ConfigStore(path).presets[0]["svn_url"], "https://svn.example/game")

    def test_oss_service_contract_and_slim_record_fallback(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "oss_publisher.json"
            path.write_text(json.dumps({"schema_version": 1, "presets": [{"id": "p1", "project_root": temp, "svn_url": "svn://example/game"}], "last_preset_id": "p1"}), encoding="utf-8")
            service = OssPublisherService(lambda: None, path)
            preset = service.get_preset("p1")
            self.assertEqual(service.get_last_preset_id(), "p1")
            self.assertEqual(service.build_operation_params(preset, "slim_restore")["svn_url"], "svn://example/game")
            self.assertIsNone(service.get_slim_record(str(Path(temp) / "missing")))
            state = service.inspect_project_state(preset)
            self.assertTrue(state["root_exists"])
            self.assertEqual(state["svn_url"], "svn://example/game")

    def test_vcs_and_engine_services_are_available_without_import_coupling(self):
        context = PluginContext(Path.cwd())
        checker = VcsCheckerService(context)
        profiles = VcsProfileService(checker)
        self.assertTrue(callable(checker.inspect_svn_repo))
        self.assertTrue(callable(checker.cleanup_svn_repo))
        self.assertTrue(callable(profiles.list_profiles))
        self.assertTrue(callable(profiles.sync_profile_repos))

    def test_slim_state_keeps_manifest_as_service_read_model(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            release = root / "Release"
            release.mkdir()
            manifest = release / "PakManifest.json"
            manifest.write_text(json.dumps({"schema": 2, "version": "1.00"}), encoding="utf-8")
            preset_path = root / "oss.json"
            preset_path.write_text(json.dumps({"schema_version": 1, "presets": [{"id": "p", "project_root": str(root), "release_dir": str(release)}], "last_preset_id": "p"}), encoding="utf-8")
            state = OssPublisherService(lambda: None, preset_path).inspect_project_state({"id": "p", "project_root": str(root), "release_dir": str(release)})
            self.assertTrue(manifest.is_file())
            self.assertEqual(state["release_dir"], str(release))


if __name__ == "__main__":
    unittest.main()


