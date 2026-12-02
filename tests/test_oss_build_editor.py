"""测试「OSS 发布管理」编译工程 (Editor) 按钮、MSVC 工具链选择与 worker 集成。"""

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from plugins.oss_publisher import worker
from plugins.oss_publisher.config_store import ConfigStore
from plugins.oss_publisher.packer.config import PackError
from plugins.oss_publisher.packer.cooker import BuildRequest, _editor_target, run_build_editor
from plugins.oss_publisher.page import OssPublisherPage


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
    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.logs = []
        self.statuses = []

    def append_log(self, text, level="INFO", source=""):
        self.logs.append((level, source, text))

    def show_status(self, text):
        self.statuses.append(text)


def _make_fake_project_and_engine(base: Path, *, with_editor_target: bool = True, engine_version=(5, 7, 4)):
    project_root = base / "DemoProj"
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "DemoProj.uproject").write_text('{"EngineAssociation": "5.7"}', encoding="utf-8")
    if with_editor_target:
        source = project_root / "Source"
        source.mkdir(parents=True, exist_ok=True)
        (source / "DemoProjEditor.Target.cs").write_text(
            "public class DemoProjEditorTarget : TargetRules {\n"
            "  public DemoProjEditorTarget(TargetInfo Target) : base(Target) {\n"
            "    Type = TargetType.Editor;\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        (source / "DemoProj.Target.cs").write_text(
            "// Type = TargetType.Editor;\n"
            "public class DemoProjTarget : TargetRules {\n"
            "  public DemoProjTarget(TargetInfo Target) : base(Target) {\n"
            "    Type = TargetType.Game;\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )

    engine_dir = base / "UE_5.7"
    (engine_dir / "Engine/Build").mkdir(parents=True, exist_ok=True)
    (engine_dir / "Engine/Build/Build.version").write_text(
        json.dumps({"MajorVersion": engine_version[0], "MinorVersion": engine_version[1], "PatchVersion": engine_version[2]}),
        encoding="utf-8",
    )
    ubt = engine_dir / "Engine/Binaries/DotNET/UnrealBuildTool/UnrealBuildTool.dll"
    ubt.parent.mkdir(parents=True, exist_ok=True)
    ubt.write_bytes(b"ubt")
    dotnet = engine_dir / "Engine/Binaries/ThirdParty/DotNet/8.0.412/win-x64/dotnet.exe"
    dotnet.parent.mkdir(parents=True, exist_ok=True)
    dotnet.write_bytes(b"dotnet")
    return project_root, engine_dir


class BuildEditorBackendTests(unittest.TestCase):
    def test_editor_target_ignores_comments_and_handles_blueprint_or_multiple(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_root, _ = _make_fake_project_and_engine(root, with_editor_target=True)
            self.assertEqual(_editor_target(project_root), "DemoProjEditor")

            # 多个 Editor 目标时提示明确指定
            (project_root / "Source/AltEditor.Target.cs").write_text(
                "public class AltEditorTarget : TargetRules { Type = TargetType.Editor; }",
                encoding="utf-8",
            )
            with self.assertRaises(PackError) as ctx:
                _editor_target(project_root)
            self.assertEqual(ctx.exception.code, "ERR_INVALID_ARGS")
            self.assertEqual(_editor_target(project_root, "AltEditor"), "AltEditor")

            # 纯蓝图工程（无 Source）报错
            bp_root = root / "BlueprintOnly"
            bp_root.mkdir()
            with self.assertRaises(PackError) as bp_ctx:
                _editor_target(bp_root)
            self.assertEqual(bp_ctx.exception.code, "ERR_INVALID_ARGS")

    def test_run_build_editor_auto_and_manual_msvc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_root, engine_dir = _make_fake_project_and_engine(root)
            captured = []
            events = []

            def fake_popen(cmd, **kwargs):
                captured.append(cmd)
                receipt = project_root / "Binaries/Win64/DemoProjEditor.target"
                receipt.parent.mkdir(parents=True, exist_ok=True)
                receipt.write_text("{}", encoding="utf-8")
                return _FakeProcess(["Building DemoProjEditor...\n", "Result: Succeeded\n"], code=0)

            auto_tc = {
                "compiler": "VisualStudio2022",
                "version": "14.44.35228",
                "family": "14.44.35207",
                "path": "C:/VS2022/MSVC/14.44.35207",
                "policy": {"source": "Windows_SDK.json"},
            }
            with mock.patch("plugins.engine_manager.toolchains.select_toolchain", return_value=auto_tc), \
                    mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", side_effect=fake_popen):
                res_auto = run_build_editor(
                    BuildRequest(project_root=project_root, engine_dir=engine_dir),
                    emit=events.append,
                )

            self.assertEqual(res_auto.target, "DemoProjEditor")
            self.assertEqual(res_auto.compiler, "VisualStudio2022")
            self.assertEqual(res_auto.msvc_version, "14.44.35228")
            self.assertTrue(res_auto.target_receipt.endswith("DemoProjEditor.target"))
            self.assertIn("-Compiler=VisualStudio2022", captured[0])
            self.assertIn("-CompilerVersion=14.44.35228", captured[0])
            self.assertIn("-ToolchainVersion=14.44.35228", captured[0])
            self.assertTrue(any(ev.get("event") == "phase" and ev.get("phase") == "build_editor" for ev in events))

            # 手动指定 VS 2026 工具链
            installed = [
                {"compiler": "VisualStudio2022", "version": "14.44.35228", "family": "14.44.35207", "path": "vs2022"},
                {"compiler": "VisualStudio2026", "version": "14.52.37029", "family": "14.52.37025", "path": "vs2026"},
            ]
            with mock.patch("plugins.engine_manager.toolchains.discover_toolchains", return_value=installed), \
                    mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", side_effect=fake_popen):
                res_manual = run_build_editor(
                    BuildRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        msvc_version="VisualStudio2026|14.52.37029",
                    )
                )
            self.assertEqual(res_manual.compiler, "VisualStudio2026")
            self.assertEqual(res_manual.msvc_version, "14.52.37029")
            self.assertIn("-Compiler=VisualStudio2026", captured[1])
            self.assertIn("-CompilerVersion=14.52.37029", captured[1])
            self.assertIn("-ToolchainVersion=14.52.37029", captured[1])

    def test_run_build_editor_failure_and_cancel_and_worker_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_root, engine_dir = _make_fake_project_and_engine(root)
            auto_tc = {
                "compiler": "VisualStudio2022",
                "version": "14.44.35228",
                "family": "14.44.35207",
                "path": "vs2022",
                "policy": {"source": "test"},
            }
            with mock.patch("plugins.engine_manager.toolchains.select_toolchain", return_value=auto_tc), \
                    mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", return_value=_FakeProcess(["ERR\n"], code=6)):
                with self.assertRaises(PackError) as err_ctx:
                    run_build_editor(BuildRequest(project_root=project_root, engine_dir=engine_dir))
            self.assertEqual(err_ctx.exception.code, "ERR_BUILD_FAILED")

            cancel = threading.Event()
            cancel.set()
            with mock.patch("plugins.engine_manager.toolchains.select_toolchain", return_value=auto_tc), \
                    mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", return_value=_FakeProcess(["Line 1\n"], code=0)), \
                    mock.patch("plugins.oss_publisher.packer.cooker._terminate") as term:
                with self.assertRaises(PackError) as cancel_ctx:
                    run_build_editor(BuildRequest(project_root=project_root, engine_dir=engine_dir), cancel_event=cancel)
            self.assertEqual(cancel_ctx.exception.code, "ERR_CANCELLED")
            term.assert_called_once()

            # worker.execute('build_editor', ...) 路由测试
            with mock.patch("plugins.oss_publisher.worker.run_build_editor") as run_mock:
                run_mock.return_value.to_dict.return_value = {"target": "DemoProjEditor", "exit_code": 0}
                out = worker.execute(
                    "build_editor",
                    {"project_root": str(project_root), "msvc_version": "VisualStudio2022|14.44.35228"},
                    lambda _ev: None,
                    threading.Event(),
                )
            self.assertEqual(out["target"], "DemoProjEditor")
            req_passed = run_mock.call_args.args[0]
            self.assertEqual(req_passed.msvc_version, "VisualStudio2022|14.44.35228")


class BuildEditorGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_page_has_build_button_and_msvc_selector_and_preset_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "oss_publisher.json"
            ctx = _FakeContext(root)
            with mock.patch.object(OssPublisherPage, "_refresh_engines", lambda self: None):
                page = OssPublisherPage(ctx, storage=storage)
            try:
                self.assertIn("build_editor", page.actions)
                self.assertEqual(page.actions["build_editor"].text(), "编译工程 (Editor)")
                self.assertEqual(page.msvc_version.currentData(), "")

                # 填充扫描到的工具链（含 VS2026）
                page._set_toolchain_rows([
                    {"compiler": "VisualStudio2026", "version": "14.52.37029", "family": "14.52.37025"},
                    {"compiler": "VisualStudio2022", "version": "14.44.35228", "family": "14.44.35207"},
                ])
                self.assertEqual(page.msvc_version.count(), 3)
                page._select_msvc_value("VisualStudio2022|14.44.35228")
                self.assertEqual(page.msvc_version.currentData(), "VisualStudio2022|14.44.35228")

                # 保存预设后可持久化并重新加载
                page.fields["project_root"].setText(str(root / "DemoProj"))
                page.fields["project_name"].setText("DemoProj")
                page.save_preset()
                store = ConfigStore(storage)
                self.assertEqual(len(store.presets), 1)
                self.assertEqual(store.presets[0]["msvc_version"], "VisualStudio2022|14.44.35228")

                # 点击编译工程按钮下发 build_editor 任务及 msvc_version 参数
                with mock.patch.object(page.job, "start") as start_mock:
                    page.run_operation("build_editor")
                start_mock.assert_called_once()
                op, params, _, _ = start_mock.call_args.args
                self.assertEqual(op, "build_editor")
                self.assertEqual(params["msvc_version"], "VisualStudio2022|14.44.35228")

                # 模拟缺少 Editor.target 的 Cook/Stage 报错引导
                page._missing_editor_target_seen = False
                page._event({
                    "event": "log",
                    "level": "INFO",
                    "message": "System.IO.FileNotFoundException: Could not find file 'E:\\Demo\\Binaries\\Win64\\DemoEditor.target'.",
                })
                page._event({
                    "event": "error",
                    "code": "ERR_STAGE_FAILED",
                    "message": "无头构建运行时 (Build+Stage) 失败，退出码 1",
                })
                self.assertIn("编译工程 (Editor)", page.notice.text())
            finally:
                page.shutdown()
                page.close()


if __name__ == "__main__":
    unittest.main()
