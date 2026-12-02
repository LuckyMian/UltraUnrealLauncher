"""测试 OSS 发布管理引擎发现脚本独立运行、编码兼容性及页面自动匹配。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.oss_publisher import engine_resolver
from plugins.oss_publisher.page import OssPublisherPage


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESOLVER_SCRIPT = PROJECT_ROOT / "plugins" / "oss_publisher" / "engine_resolver.py"


def _make_fake_engine(base: Path, name: str, version: tuple[int, int, int]) -> Path:
    root = base / name
    (root / "Engine" / "Build").mkdir(parents=True, exist_ok=True)
    (root / "Engine" / "Build" / "Build.version").write_text(
        json.dumps({"MajorVersion": version[0], "MinorVersion": version[1], "PatchVersion": version[2]}),
        encoding="utf-8",
    )
    return root


class OssEngineResolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_discover_script_runs_standalone_from_external_cwd_without_pythonpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            engine_dir = _make_fake_engine(tmp_path, "中文路径_UE_5.7", (5, 7, 4))
            storage = tmp_path / "engines.json"
            storage.write_text(
                json.dumps({"manual_engines": [{"path": str(engine_dir), "version": "5.7.4"}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONUTF8")}
            env["PYTHONUTF8"] = "0"
            proc = subprocess.run(
                [sys.executable, str(RESOLVER_SCRIPT), "discover", str(storage)],
                cwd=str(tmp_path),
                env=env,
                capture_output=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            # 确认 stdout 严格按 UTF-8（ASCII 安全 JSON）解码，不依赖本地 GBK 编码
            payload = json.loads(proc.stdout.decode("utf-8"))
            self.assertIsInstance(payload, dict)
            errors = payload.get("errors", [])
            self.assertFalse(
                any("No module named 'plugins'" in str(err) for err in errors),
                msg=f"子进程仍无法导入 plugins 包：{errors}",
            )
            paths = {os.path.normcase(row["path"]) for row in payload.get("engines", [])}
            self.assertIn(os.path.normcase(str(engine_dir.resolve())), paths)

    def test_match_engine_for_project_matches_minor_version_without_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project_dir = tmp_path / "HN_HaiShangYuanZi"
            project_dir.mkdir()
            (project_dir / "HN_HaiShangYuanZi.uproject").write_text(
                json.dumps({"FileVersion": 3, "EngineAssociation": "5.7"}),
                encoding="utf-8",
            )
            engines = [{"path": r"C:\Program Files\Epic Games\UE_5.7", "version": "5.7.4", "source": "安装目录扫描"}]
            with patch.object(engine_resolver, "_registered_engine", return_value=None):
                matched = engine_resolver.match_engine_for_project(project_dir, engines)
            self.assertIsNotNone(matched.engine)
            self.assertEqual(matched.engine["path"], r"C:\Program Files\Epic Games\UE_5.7")
            self.assertEqual(matched.association, "5.7")

    def test_page_populates_discovered_engines_and_preserves_discovery_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project_dir = tmp_path / "DemoProj"
            project_dir.mkdir()
            (project_dir / "DemoProj.uproject").write_text(
                json.dumps({"FileVersion": 3, "EngineAssociation": "5.7"}),
                encoding="utf-8",
            )
            context = PluginContext(project_root=PROJECT_ROOT)
            with patch.object(OssPublisherPage, "_refresh_engines", lambda self: None):
                page = OssPublisherPage(context, storage=tmp_path / "oss_config.json")
            try:
                page.fields["project_root"].setText(str(project_dir))
                with patch.object(engine_resolver, "_registered_engine", return_value=None):
                    # 1) 扫描出错且无引擎时，保留错误提示而不被“未匹配”覆盖
                    page._engine_rows = []
                    page._engine_buffer = json.dumps(
                        {"engines": [], "errors": ["模拟扫描失败"]}, ensure_ascii=True
                    ).encode("utf-8")
                    page._engine_discovery_finished(0, QProcess.ExitStatus.NormalExit)
                    self.assertIn("模拟扫描失败", page.engine_status.text())

                    # 2) 扫描发现 UE 5.7.4（含中文来源）后，下拉框填充并自动匹配 5.7 工程
                    page._engine_buffer = json.dumps(
                        {
                            "engines": [
                                {
                                    "path": r"C:\Program Files\Epic Games\UE_5.7",
                                    "version": "5.7.4",
                                    "source": "安装目录扫描",
                                }
                            ],
                            "errors": [],
                        },
                        ensure_ascii=True,
                    ).encode("utf-8")
                    page._engine_discovery_finished(0, QProcess.ExitStatus.NormalExit)
                    self.assertEqual(page.fields["engine_dir"].count(), 1)
                    self.assertEqual(page.fields["engine_dir"].text(), r"C:\Program Files\Epic Games\UE_5.7")
                    self.assertIn("自动匹配", page.engine_status.text())
            finally:
                page.shutdown()
                page.deleteLater()


if __name__ == "__main__":
    unittest.main()
