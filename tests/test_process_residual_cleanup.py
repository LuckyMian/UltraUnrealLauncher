"""残留进程枚举、安全匹配器、防误杀边界与 AutoPack 中断两层清理专项测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from launcher.process_utils import (
    ProcessSnapshot,
    collect_descendant_pids,
    get_ancestor_pids,
    list_processes,
    terminate_matching_processes,
)
from plugins.auto_pack.diagnostics import RunLog
from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
from plugins.auto_pack.orchestrator import _PipelineTask
from plugins.auto_pack.process_cleanup import (
    cleanup_residual_processes,
    evaluate_residual_processes,
    sanitize_cmdline,
)


ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _MockContext(PluginContext):
    def __init__(self, services: dict):
        super().__init__(ROOT)
        self._test_services = services

    def get_service(self, service_id: str):
        return self._test_services.get(service_id)


class ProcessUtilsGenericTests(unittest.TestCase):
    def test_ancestors_and_descendants_handle_cycles(self):
        snaps = [
            ProcessSnapshot(pid=10, ppid=20, name="cycle_a.exe"),
            ProcessSnapshot(pid=20, ppid=10, name="cycle_b.exe"),
            ProcessSnapshot(pid=100, ppid=1, name="root.exe"),
            ProcessSnapshot(pid=200, ppid=100, name="mid.exe"),
            ProcessSnapshot(pid=300, ppid=200, name="leaf.exe"),
        ]
        self.assertEqual(get_ancestor_pids(300, snaps), {300, 200, 100, 1})
        self.assertEqual(get_ancestor_pids(10, snaps), {10, 20})
        self.assertEqual(collect_descendant_pids([100], snaps), {200, 300})
        self.assertEqual(collect_descendant_pids([10], snaps), {20})

    def test_list_processes_windows_cim_fallback(self):
        fake_payload = [
            {
                "ProcessId": 4321,
                "ParentProcessId": 1000,
                "Name": "dotnet.exe",
                "ExecutablePath": r"C:\Program Files\dotnet\dotnet.exe",
                "CommandLine": r'dotnet.exe "D:\UE\UnrealBuildTool.dll" -Project=E:\Proj\Demo.uproject',
            }
        ]
        fake_completed = mock.Mock(returncode=0, stdout=json.dumps(fake_payload), stderr="")
        with mock.patch("launcher.process_utils.psutil", None), \
             mock.patch("launcher.process_utils._IS_WINDOWS", True), \
             mock.patch("launcher.process_utils.subprocess.run", return_value=fake_completed) as run_mock:
            snaps = list_processes(include_cwd=False, timeout_sec=10.0)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0].pid, 4321)
        self.assertEqual(snaps[0].ppid, 1000)
        self.assertEqual(snaps[0].name, "dotnet.exe")
        self.assertIn("UnrealBuildTool.dll", snaps[0].cmdline_text)
        self.assertEqual(run_mock.call_args.kwargs.get("timeout"), 10.0)

    def test_terminate_matching_protects_self_ancestors_and_custom_pids(self):
        my_pid = os.getpid()
        parent_pid = 99991
        snaps = [
            ProcessSnapshot(pid=parent_pid, ppid=1, name="parent.exe"),
            ProcessSnapshot(pid=my_pid, ppid=parent_pid, name="python.exe"),
            ProcessSnapshot(pid=5001, ppid=1, name="protected.exe"),
            ProcessSnapshot(pid=5002, ppid=1, name="target.exe"),
        ]
        killed: list[int] = []

        def fake_terminator(pid: int, _grace: float) -> str:
            killed.append(pid)
            return "terminated"

        report = terminate_matching_processes(
            lambda s: (True, "match_all"),
            snapshots=snaps,
            protected_pids=[5001],
            include_ancestors=True,
            terminator=fake_terminator,
        )
        self.assertEqual(killed, [5002])
        self.assertEqual(report.terminated_pids, [5002])
        self.assertIn(my_pid, report.skipped_protected_pids)
        self.assertIn(parent_pid, report.skipped_protected_pids)
        self.assertIn(5001, report.skipped_protected_pids)


class AutoPackProcessCleanupPolicyTests(unittest.TestCase):
    def test_whitelist_boundary_ue57_dotnet_descendants_and_no_collateral_damage(self):
        uul_pid = 1000
        uul_parent = 900
        project_root = r"E:\Projects\WH_BYBinJiangYuan"
        uproject = r"E:\Projects\WH_BYBinJiangYuan\WH_BYBinJiangYuan.uproject"

        snaps = [
            # 绝对保护：祖先 / 自身 / 系统进程 / TortoiseProc
            ProcessSnapshot(pid=uul_parent, ppid=1, name="explorer.exe"),
            ProcessSnapshot(pid=uul_pid, ppid=uul_parent, name="python.exe"),
            ProcessSnapshot(pid=100, ppid=1, name="svchost.exe"),
            ProcessSnapshot(pid=101, ppid=1, name="TortoiseProc.exe", cmdline_text=rf'TortoiseProc.exe /path:"{project_root}"'),
            # 应精准命中：本工程 UE5.7 dotnet 宿主 + 其后代 ShaderCompileWorker + CrashReportClient
            ProcessSnapshot(
                pid=2001,
                ppid=500,
                name="dotnet.exe",
                cmdline_text=rf'dotnet.exe "D:\UE_5.7\Engine\Binaries\DotNET\UnrealBuildTool\UnrealBuildTool.dll" -Project="{uproject}"',
            ),
            ProcessSnapshot(pid=2002, ppid=2001, name="ShaderCompileWorker.exe", cmdline_text="ShaderCompileWorker.exe 2001"),
            ProcessSnapshot(pid=2003, ppid=2001, name="CrashReportClientEditor.exe", cmdline_text="CrashReportClientEditor.exe"),
            # 应精准命中：本工程 UnrealEditor.exe、UnrealEditor-Cmd.exe、RunUAT.bat
            ProcessSnapshot(pid=2004, ppid=500, name="UnrealEditor.exe", cmdline_text=rf'UnrealEditor.exe "{uproject}"'),
            ProcessSnapshot(pid=2005, ppid=500, name="UnrealEditor-Cmd.exe", cmdline_text=rf'UnrealEditor-Cmd.exe "{uproject}" -run=Cook'),
            ProcessSnapshot(pid=2006, ppid=500, name="cmd.exe", cmdline_text=rf'cmd.exe /c RunUAT.bat BuildCookRun -project="{uproject}"'),
            # 应精准命中：归属本工作副本的 svn.exe 与 UUL 后代 svn.exe
            ProcessSnapshot(pid=2007, ppid=500, name="svn.exe", cmdline_text=rf'svn.exe update "{project_root}"'),
            ProcessSnapshot(pid=2008, ppid=500, name="svn.exe", cmdline_text="svn.exe cleanup", cwd=project_root),
            ProcessSnapshot(pid=2009, ppid=uul_pid, name="svn.exe", cmdline_text="svn.exe status"),
            # 严禁误杀：其他工程、前缀相似工程 WH_BYBinJiangYuan2、无关 dotnet.exe、未知归属 svn.exe、其他工程 ShaderCompileWorker
            ProcessSnapshot(pid=3001, ppid=500, name="UnrealEditor.exe", cmdline_text=r'UnrealEditor.exe "E:\Projects\OtherProj\Other.uproject"'),
            ProcessSnapshot(pid=3002, ppid=500, name="UnrealEditor.exe", cmdline_text=r'UnrealEditor.exe "E:\Projects\WH_BYBinJiangYuan2\Demo.uproject"'),
            ProcessSnapshot(pid=3003, ppid=500, name="dotnet.exe", cmdline_text=r'dotnet.exe "C:\Tools\MyWebApi.dll"'),
            ProcessSnapshot(pid=3004, ppid=500, name="dotnet.exe", cmdline_text=r'dotnet.exe "D:\UE_5.7\UnrealBuildTool.dll" -Project="E:\Projects\OtherProj\Other.uproject"'),
            ProcessSnapshot(pid=3005, ppid=500, name="svn.exe", cmdline_text=""),
            ProcessSnapshot(pid=3006, ppid=500, name="svn.exe", cmdline_text=r'svn.exe update "E:\Projects\OtherRepo"'),
            ProcessSnapshot(pid=3007, ppid=3001, name="ShaderCompileWorker.exe", cmdline_text="ShaderCompileWorker.exe 3001"),
        ]

        # 1. include_gui_editor=True（失败/取消/关闭/cleanup 前）
        matched, warnings, skipped = evaluate_residual_processes(
            snaps,
            project_root=project_root,
            uproject_path=uproject,
            wc_root=project_root,
            include_gui_editor=True,
            current_pid=uul_pid,
        )
        self.assertEqual(set(matched.keys()), {2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008, 2009})
        self.assertNotIn(101, matched)  # TortoiseProc 永不杀
        self.assertIn(101, skipped)
        self.assertTrue(any("TortoiseProc" in w for w in warnings))
        self.assertTrue(any("3005" in w for w in warnings))

        # 2. include_gui_editor=False（PAUSED 态）：保留 GUI UnrealEditor.exe (2004)，仍清理构建工具与 svn.exe
        matched_paused, warnings_paused, _ = evaluate_residual_processes(
            snaps,
            project_root=project_root,
            uproject_path=uproject,
            wc_root=project_root,
            include_gui_editor=False,
            current_pid=uul_pid,
        )
        self.assertNotIn(2004, matched_paused)
        self.assertEqual(set(matched_paused.keys()), {2001, 2002, 2003, 2005, 2006, 2007, 2008, 2009})
        self.assertTrue(any("2004" in w for w in warnings_paused))

    def test_cleanup_residual_writes_sanitized_audit_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = RunLog(tmp, "run-audit")
            snaps = [
                ProcessSnapshot(
                    pid=7777,
                    ppid=1,
                    name="svn.exe",
                    cmdline_text=r'svn.exe update https://user:secret@svn.example.com/repo --password=topsecret "E:\Demo"',
                )
            ]
            summary = cleanup_residual_processes(
                trigger="unit_test",
                project_root=r"E:\Demo",
                wc_root=r"E:\Demo",
                include_gui_editor=True,
                journal=journal,
                snapshots=snaps,
                terminator=lambda _pid, _grace: "terminated",
            )
            self.assertEqual(summary["terminated_pids"], [7777])
            log_file = Path(tmp) / "logs" / "auto_pack" / "run-audit" / "process_cleanup.jsonl"
            self.assertTrue(log_file.is_file())
            content = log_file.read_text(encoding="utf-8")
            self.assertNotIn("topsecret", content)
            self.assertNotIn("svn.example.com", content)
            self.assertIn("<URL>", content)
            self.assertIn("password=***", sanitize_cmdline("svn --password=abc"))

    def test_pipeline_finish_cleanup_policy_diagnostic_paused_failed(self):
        calls: list[dict] = []

        def fake_cleanup(**kwargs):
            calls.append(kwargs)
            return {"trigger": kwargs.get("trigger"), "terminated_pids": [], "warnings": []}

        with mock.patch("plugins.auto_pack.orchestrator.cleanup_residual_processes", side_effect=fake_cleanup):
            ctx = _MockContext({})
            preset = {"id": "p1", "project_root": r"E:\Demo"}

            # 1) diagnostic=True 不得强杀外部进程
            task_diag = _PipelineTask(ctx, PipelineContext(preset=preset, config=PipelineConfig()), diagnostic=True, cancel_event=threading.Event())
            task_diag._finish(False, NodeStatus.FAILED, "诊断失败", interrupted_step=StepId.PROJECT_SYNC)
            self.assertEqual(calls, [])

            # 2) PAUSED（非取消）：include_gui_editor=False
            task_paused = _PipelineTask(ctx, PipelineContext(preset=preset, config=PipelineConfig()), diagnostic=False, cancel_event=threading.Event())
            task_paused._finish(False, NodeStatus.PAUSED, "待人工处理", interrupted_step=StepId.PROJECT_SYNC)
            self.assertEqual(len(calls), 1)
            self.assertFalse(calls[0]["include_gui_editor"])

            # 3) FAILED：include_gui_editor=True
            task_failed = _PipelineTask(ctx, PipelineContext(preset=preset, config=PipelineConfig()), diagnostic=False, cancel_event=threading.Event())
            task_failed._finish(False, NodeStatus.FAILED, "步骤失败", interrupted_step=StepId.COOK)
            self.assertEqual(len(calls), 2)
            self.assertTrue(calls[1]["include_gui_editor"])

            # 4) 取消导致的 PAUSED：include_gui_editor=True
            cancel_ev = threading.Event()
            cancel_ev.set()
            task_cancel = _PipelineTask(ctx, PipelineContext(preset=preset, config=PipelineConfig()), diagnostic=False, cancel_event=cancel_ev)
            task_cancel._finish(False, NodeStatus.PAUSED, "任务已取消", interrupted_step=StepId.COOK)
            self.assertEqual(len(calls), 3)
            self.assertTrue(calls[2]["include_gui_editor"])


if __name__ == "__main__":
    unittest.main()
