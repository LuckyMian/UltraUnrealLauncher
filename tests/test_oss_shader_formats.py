"""测试 OSS 发布管理 SM6 / SM5 着色器格式勾选与命令行透传。"""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from plugins.oss_publisher.cli import parser as cli_parser
from plugins.oss_publisher.config_store import ConfigStore, export_preset_file, import_preset_file
from plugins.oss_publisher.packer.config import PackError
from plugins.oss_publisher.packer.cooker import (
    CookRequest,
    StageRequest,
    normalize_shader_formats,
    run_cook,
    run_stage,
)
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.worker import _normal_params


class _FakeProcess:
    def __init__(self, lines=None, code=0):
        self.stdout = mock.MagicMock()
        self.stdout.readline = mock.MagicMock(side_effect=[*(line.encode("utf-8") for line in (lines or [])), b""])
        self._code = code
        self.pid = 88888

    def wait(self):
        return self._code

    def poll(self):
        return self._code


class _FakeContext:
    def __init__(self, root: Path):
        self.project_root = root
        self.logs = []
        self.statuses = []

    def append_log(self, text, level=None, source=None):
        self.logs.append((level, source, text))

    def show_status(self, text):
        self.statuses.append(text)


class ShaderFormatsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _make_fake_env(self, root: Path):
        project_root = root / "DemoProj"
        project_root.mkdir()
        (project_root / "DemoProj.uproject").write_text("{}", encoding="utf-8")
        engine_dir = root / "UE_5.7"
        run_uat = engine_dir / "Engine/Build/BatchFiles/RunUAT.bat"
        run_uat.parent.mkdir(parents=True)
        run_uat.write_text("@echo off\n", encoding="utf-8")
        return project_root, engine_dir

    def test_normalize_shader_formats(self):
        self.assertEqual(normalize_shader_formats(None), ("SM6",))
        self.assertEqual(normalize_shader_formats(["sm6"]), ("SM6",))
        self.assertEqual(normalize_shader_formats(["sm5", "SM6", "sm5"]), ("SM6", "SM5"))
        self.assertEqual(normalize_shader_formats("SM5"), ("SM5",))
        with self.assertRaises(PackError):
            normalize_shader_formats([])
        with self.assertRaises(PackError):
            normalize_shader_formats(["SM7"])

    def test_run_cook_and_stage_inject_shader_format_ini_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_root, engine_dir = self._make_fake_env(Path(tmp))
            captured = []

            def fake_popen(cmd, **kwargs):
                captured.append(cmd)
                return _FakeProcess(["BuildCookRun OK\n"], code=0)

            with mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", side_effect=fake_popen):
                res_default = run_cook(CookRequest(project_root=project_root, engine_dir=engine_dir))
                res_both = run_cook(CookRequest(project_root=project_root, engine_dir=engine_dir, shader_formats=["SM5", "SM6"]))
                res_sm5 = run_stage(StageRequest(project_root=project_root, engine_dir=engine_dir, skip_cook=False, shader_formats=["SM5"]))
                res_skip = run_stage(StageRequest(project_root=project_root, engine_dir=engine_dir, skip_cook=True, shader_formats=["SM5"]))

            self.assertEqual(res_default.shader_formats, ["SM6"])
            opt_default = next(arg for arg in captured[0] if arg.startswith("-AdditionalCookerOptions="))
            self.assertIn("+D3D12TargetedShaderFormats=PCD3D_SM6", opt_default)
            self.assertIn("!D3D11TargetedShaderFormats=ClearArray", opt_default)
            self.assertNotIn("PCD3D_SM5", opt_default)

            self.assertEqual(res_both.shader_formats, ["SM6", "SM5"])
            opt_both = next(arg for arg in captured[1] if arg.startswith("-AdditionalCookerOptions="))
            self.assertIn("+D3D12TargetedShaderFormats=PCD3D_SM6", opt_both)
            self.assertIn("+D3D12TargetedShaderFormats=PCD3D_SM5", opt_both)
            self.assertIn("+D3D11TargetedShaderFormats=PCD3D_SM5", opt_both)

            self.assertEqual(res_sm5.shader_formats, ["SM5"])
            opt_sm5 = next(arg for arg in captured[2] if arg.startswith("-AdditionalCookerOptions="))
            self.assertIn("+D3D11TargetedShaderFormats=PCD3D_SM5", opt_sm5)
            self.assertNotIn("PCD3D_SM6", opt_sm5)

            self.assertFalse(any(arg.startswith("-AdditionalCookerOptions=") for arg in captured[3]))
            self.assertTrue(res_skip.skip_cook)

    def test_config_store_and_cli_and_worker_params(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root / "oss_publisher.json")
            store.presets = [{"id": "p1", "preset_name": "Demo", "shader_formats": ["sm5", "SM6"]}]
            store.last_preset_id = "p1"
            store.save()

            reloaded = ConfigStore(root / "oss_publisher.json")
            self.assertEqual(reloaded.presets[0]["shader_formats"], ["SM6", "SM5"])

            export_path = root / "preset.json"
            export_preset_file(export_path, reloaded.presets[0])
            imported = import_preset_file(export_path)
            self.assertEqual(imported["shader_formats"], ["SM6", "SM5"])

            with self.assertRaises(ValueError):
                ConfigStore._clean([{"id": "bad", "shader_formats": []}])
            with self.assertRaises(ValueError):
                ConfigStore._clean([{"id": "bad2", "shader_formats": ["VK"]}])

        parsed = cli_parser().parse_args(["cook", "--project-root", "C:/Demo", "--shader-formats", "SM6,SM5"])
        self.assertEqual(parsed.shader_formats, "SM6,SM5")
        norm = _normal_params({"shader_formats": parsed.shader_formats})
        self.assertEqual(norm["shader_formats"], ["SM6", "SM5"])

    def test_page_checkboxes_default_guard_and_preset_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "oss_publisher.json"
            ctx = _FakeContext(root)
            with mock.patch.object(OssPublisherPage, "_refresh_engines", lambda self: None):
                page = OssPublisherPage(ctx, storage=storage)
                try:
                    # 默认只勾选 SM6
                    self.assertTrue(page.shader_sm6.isChecked())
                    self.assertFalse(page.shader_sm5.isChecked())
                    self.assertEqual(page._selected_shader_formats(), ["SM6"])

                    # 尝试取消唯一的 SM6 应被阻止
                    page.shader_sm6.setChecked(False)
                    self.assertTrue(page.shader_sm6.isChecked())

                    # 勾选 SM5 后可取消 SM6
                    page.shader_sm5.setChecked(True)
                    self.assertEqual(page._selected_shader_formats(), ["SM6", "SM5"])
                    page.shader_sm6.setChecked(False)
                    self.assertEqual(page._selected_shader_formats(), ["SM5"])

                    # params() 与预设保存/恢复
                    page.fields["project_root"].setText(str(root))
                    page.fields["preset_name"].setText("SM5Preset")
                    self.assertEqual(page.params()["shader_formats"], ["SM5"])
                    page.save_preset()
                    saved_id = page._preset_id

                    # 切到未保存预设恢复默认 SM6，再切回保存的预设恢复 SM5
                    page._select_preset(0)
                    self.assertTrue(page.shader_sm6.isChecked())
                    self.assertFalse(page.shader_sm5.isChecked())
                    idx = page.presets.findData(saved_id)
                    page._select_preset(idx)
                    self.assertFalse(page.shader_sm6.isChecked())
                    self.assertTrue(page.shader_sm5.isChecked())
                finally:
                    page.shutdown()


if __name__ == "__main__":
    unittest.main()
