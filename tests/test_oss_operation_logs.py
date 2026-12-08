"""验证 build_editor / cook / stage 日志默认落盘到 UUL 目录而不写入 UE 工程仓库。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from plugins.oss_publisher import worker
from plugins.oss_publisher.packer.cooker import (
    BuildRequest,
    CookRequest,
    StageRequest,
    default_operation_log_path,
    run_build_editor,
    run_cook,
    run_stage,
)


class _FakeProcess:
    def __init__(self, lines: list[str], code: int = 0) -> None:
        self._lines = [line.encode("utf-8") for line in lines]
        self._code = code
        self.stdout = self

    def readline(self) -> bytes:
        return self._lines.pop(0) if self._lines else b""

    def close(self) -> None:
        pass

    def wait(self) -> int:
        return self._code


def _make_fake_project_and_engine(base: Path) -> tuple[Path, Path]:
    project_root = base / "WH_DemoProj"
    (project_root / "Source").mkdir(parents=True)
    (project_root / "WH_DemoProj.uproject").write_text('{"EngineAssociation": "5.7"}', encoding="utf-8")
    (project_root / "Source" / "WH_DemoProjEditor.Target.cs").write_text(
        "public class WH_DemoProjEditorTarget : TargetRules { public WH_DemoProjEditorTarget(TargetInfo Target) : base(Target) { Type = TargetType.Editor; } }\n",
        encoding="utf-8",
    )
    engine_dir = base / "UE_5.7"
    (engine_dir / "Engine" / "Build").mkdir(parents=True)
    (engine_dir / "Engine" / "Build" / "Build.version").write_text(
        '{"MajorVersion": 5, "MinorVersion": 7, "PatchVersion": 0}',
        encoding="utf-8",
    )
    uat = engine_dir / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"
    uat.parent.mkdir(parents=True, exist_ok=True)
    uat.write_text("@echo off\n", encoding="utf-8")
    ubt = engine_dir / "Engine" / "Build" / "BatchFiles" / "Build.bat"
    ubt.write_text("@echo off\n", encoding="utf-8")
    ubt_dll = engine_dir / "Engine" / "Binaries" / "DotNET" / "UnrealBuildTool" / "UnrealBuildTool.dll"
    ubt_dll.parent.mkdir(parents=True, exist_ok=True)
    ubt_dll.write_bytes(b"")
    dotnet_exe = engine_dir / "Engine" / "Binaries" / "ThirdParty" / "DotNet" / "8.0" / "win-x64" / "dotnet.exe"
    dotnet_exe.parent.mkdir(parents=True, exist_ok=True)
    dotnet_exe.write_bytes(b"")
    return project_root, engine_dir


class OssOperationLogsTest(unittest.TestCase):
    def test_worker_routes_logs_into_event_writer_log_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            uul_task_dir = base / "uul" / "logs" / "oss_publisher" / "20261208-180000-abcd1234"
            writer = worker.EventWriter({}, log_file=str(uul_task_dir / "worker.log"))
            try:
                project_root = str(base / "UE_Repo")
                with mock.patch("plugins.oss_publisher.worker.run_build_editor") as m_build:
                    m_build.return_value.to_dict.return_value = {"exit_code": 0}
                    worker.execute("build_editor", {"project_root": project_root}, writer, threading.Event())
                    self.assertEqual(Path(m_build.call_args.args[0].log_file), uul_task_dir / "build_editor.log")

                with mock.patch("plugins.oss_publisher.worker.run_cook") as m_cook:
                    m_cook.return_value.to_dict.return_value = {"exit_code": 0}
                    worker.execute("cook", {"project_root": project_root}, writer, threading.Event())
                    self.assertEqual(Path(m_cook.call_args.args[0].log_file), uul_task_dir / "cook.log")

                with mock.patch("plugins.oss_publisher.worker.run_stage") as m_stage:
                    m_stage.return_value.to_dict.return_value = {"exit_code": 0}
                    worker.execute("stage", {"project_root": project_root}, writer, threading.Event())
                    self.assertEqual(Path(m_stage.call_args.args[0].log_file), uul_task_dir / "stage.log")

                # 显式传入 params['log_file'] 时仍优先尊重调用方路径
                custom_log = str(base / "custom" / "my_cook.log")
                with mock.patch("plugins.oss_publisher.worker.run_cook") as m_cook:
                    m_cook.return_value.to_dict.return_value = {"exit_code": 0}
                    worker.execute(
                        "cook",
                        {"project_root": project_root, "log_file": custom_log},
                        writer,
                        threading.Event(),
                    )
                    self.assertEqual(m_cook.call_args.args[0].log_file, custom_log)
            finally:
                writer.close()

    def test_cooker_default_logs_stay_outside_ue_project_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project_root, engine_dir = _make_fake_project_and_engine(base)
            uul_log_root = base / "uul_logs"

            auto_tc = {
                "compiler": "VisualStudio2022",
                "version": "14.44.35228",
                "family": "14.44.35207",
                "path": "C:/VS2022/MSVC/14.44.35207",
                "policy": {"source": "test"},
            }
            with mock.patch.dict(os.environ, {"UUL_OSS_LOG_DIR": str(uul_log_root)}), \
                    mock.patch("plugins.engine_manager.toolchains.select_toolchain", return_value=auto_tc), \
                    mock.patch(
                        "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                        side_effect=lambda *a, **kw: _FakeProcess(["OK\n"], code=0),
                    ):
                build_res = run_build_editor(BuildRequest(project_root=project_root, engine_dir=engine_dir))
                cook_res = run_cook(CookRequest(project_root=project_root, engine_dir=engine_dir))
                stage_res = run_stage(StageRequest(project_root=project_root, engine_dir=engine_dir))

            expected_dir = uul_log_root.resolve() / "standalone" / "WH_DemoProj"
            self.assertEqual(Path(build_res.log_file), expected_dir / "build_editor.log")
            self.assertEqual(Path(cook_res.log_file), expected_dir / "cook.log")
            self.assertEqual(Path(stage_res.log_file), expected_dir / "stage.log")
            self.assertTrue((expected_dir / "build_editor.log").is_file())
            self.assertTrue((expected_dir / "cook.log").is_file())
            self.assertTrue((expected_dir / "stage.log").is_file())

            # 确认 UE 工程根目录下绝对没有生成任何 .log 文件
            self.assertFalse((project_root / "build_editor.log").exists())
            self.assertFalse((project_root / "cook.log").exists())
            self.assertFalse((project_root / "stage.log").exists())

            # 默认未设环境变量时指向 UUL 根目录 logs/oss_publisher
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("UUL_OSS_LOG_DIR", None)
                fallback = default_operation_log_path(project_root, "stage.log")
                uul_root = Path(__file__).resolve().parents[1]
                self.assertTrue(str(fallback).startswith(str(uul_root / "logs" / "oss_publisher")))
                self.assertEqual(fallback.name, "stage.log")


if __name__ == "__main__":
    unittest.main()
