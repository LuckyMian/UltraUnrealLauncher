"""AutoPack 分阶段计时、独立耗时日志、双模式估算与双时间进度条测试。"""
from __future__ import annotations

import csv
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.auto_pack.flowchart_widget import FlowchartWidget, STATUS_DOT_COLORS
from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, StepId, StepState
from plugins.auto_pack.orchestrator import AutoPackOrchestrator
from plugins.auto_pack.page import AutoPackPage
from plugins.auto_pack.timing_estimator import (
    EstimateParams,
    PipelineTimingPlan,
    StepTimingPlan,
    aggregate_history_seconds,
    compute_live_progress,
    count_project_cook_assets,
    estimate_pipeline_plan,
    format_duration,
    measure_svn_pristine_bytes,
)
from plugins.auto_pack.timing_progress_widget import TimingProgressWidget
from plugins.auto_pack.timing_store import TimingLogStore


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _FakeWorkerJob(QObject):
    event_received = Signal(dict)
    completed = Signal(bool)

    def __init__(self, handler) -> None:
        super().__init__()
        self._handler = handler

    def start(self, operation: str, params: dict, launcher_root: str, credentials: dict | None = None) -> None:
        def _run() -> None:
            events, ok = self._handler(operation, params)
            for ev in events:
                self.event_received.emit(ev)
            self.completed.emit(ok)

        QTimer.singleShot(0, _run)

    def shutdown(self) -> None:
        pass


class AutoPackTimingTests(unittest.TestCase):
    def test_aggregate_history_trimmed_weighted_average(self) -> None:
        self.assertIsNone(aggregate_history_seconds([]))
        self.assertEqual(aggregate_history_seconds([120.0]), 120.0)
        # 4 个以上样本剔除最高/最低异常值（10 与 9999）后仅剩 [100, 110]
        val = aggregate_history_seconds([10.0, 100.0, 9999.0, 110.0], decay=0.5)
        # (100 * 0.5 + 110 * 1.0) / 1.5 = 106.67
        self.assertAlmostEqual(val, 106.67, places=2)

    def test_timing_store_append_query_diagnostic_skip_and_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "timing.jsonl"
            store = TimingLogStore(log_path)

            # 诊断模式不落盘
            self.assertFalse(store.append_run({"run_id": "diag", "diagnostic": True, "steps": []}))
            self.assertEqual(store.load_runs(), [])

            # 写入 2 次正式运行（含成功与失败步骤，以及步骤 5 不同 sub_mode）
            store.append_run(
                {
                    "run_id": "r1",
                    "started_at": "2026-12-09T00:00:00+08:00",
                    "finished_at": "2026-12-09T00:10:00+08:00",
                    "overall_status": "success",
                    "ok": True,
                    "diagnostic": False,
                    "preset_id": "p1",
                    "preset_name": "Demo",
                    "project_name": "MyGame",
                    "pack_mode": "publish",
                    "effective_strategy": "full",
                    "version": "1.00",
                    "estimate_source": "heuristic",
                    "planned_total_sec": 600.0,
                    "actual_total_sec": 580.0,
                    "steps": [
                        {"step_id": 5, "step_code": "5", "step_name": "构建运行时", "enabled": True, "status": "success", "sub_mode": "stage_with_cook", "planned_sec": 500.0, "actual_sec": 480.0, "metrics": {}},
                        {"step_id": 6, "step_code": "6", "step_name": "自动 Cook", "enabled": True, "status": "failed", "sub_mode": "full_cook", "planned_sec": 300.0, "actual_sec": 12.0, "metrics": {}},
                    ],
                }
            )
            store.append_run(
                {
                    "run_id": "r2",
                    "started_at": "2026-12-09T01:00:00+08:00",
                    "finished_at": "2026-12-09T01:05:00+08:00",
                    "overall_status": "success",
                    "ok": True,
                    "diagnostic": False,
                    "preset_id": "p1",
                    "preset_name": "Demo",
                    "project_name": "MyGame",
                    "pack_mode": "publish",
                    "effective_strategy": "patch",
                    "version": "1.01",
                    "estimate_source": "history",
                    "planned_total_sec": 200.0,
                    "actual_total_sec": 190.0,
                    "steps": [
                        {"step_id": 5, "step_code": "5", "step_name": "构建运行时", "enabled": True, "status": "success", "sub_mode": "stage_skip_cook", "planned_sec": 120.0, "actual_sec": 115.0, "metrics": {}},
                        {"step_id": 6, "step_code": "6", "step_name": "自动 Cook", "enabled": True, "status": "success", "sub_mode": "incremental_cook", "planned_sec": 90.0, "actual_sec": 65.0, "metrics": {"cooked_packages": 12}},
                    ],
                }
            )

            # 损坏行容错
            with log_path.open("a", encoding="utf-8") as fp:
                fp.write("{bad json line\n")

            runs = store.load_runs()
            self.assertEqual(len(runs), 2)

            # 步骤 5 严格按 sub_mode 隔离，不会串台
            s5_skip = store.query_step_samples(preset_id="p1", project_name="MyGame", step_id=5, sub_mode="stage_skip_cook")
            self.assertEqual([x["actual_sec"] for x in s5_skip], [115.0])
            s5_cook = store.query_step_samples(preset_id="p1", project_name="MyGame", step_id=5, sub_mode="stage_with_cook")
            self.assertEqual([x["actual_sec"] for x in s5_cook], [480.0])

            # 步骤 6 的 failed 样本（12s）绝不参与查询结果
            s6 = store.query_step_samples(preset_id="p1", project_name="MyGame", step_id=6, sub_mode="incremental_cook")
            self.assertEqual([x["actual_sec"] for x in s6], [65.0])

            # CSV 导出
            csv_path = Path(tmp) / "export.csv"
            row_count = store.export_csv(csv_path)
            self.assertEqual(row_count, 4)
            with csv_path.open("r", encoding="utf-8-sig", newline="") as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["run_id"], "r1")
            self.assertEqual(rows[3]["step_actual_sec"], "65.0")

    def test_first_pack_heuristic_assets_pristine_and_stage_cook_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "GameProj"
            (root / "Content" / "Maps").mkdir(parents=True)
            (root / "Content" / "Developers" / "Temp").mkdir(parents=True)
            (root / "Plugins" / "MyPlug" / "Content").mkdir(parents=True)
            (root / ".svn" / "pristine" / "ab").mkdir(parents=True)

            # 有效资产：3 个 .uasset + 1 个 .umap = 4 个（Developers 下跳过）
            (root / "Content" / "A.uasset").write_bytes(b"x")
            (root / "Content" / "B.uasset").write_bytes(b"x")
            (root / "Content" / "Maps" / "Main.umap").write_bytes(b"x")
            (root / "Plugins" / "MyPlug" / "Content" / "P.uasset").write_bytes(b"x")
            (root / "Content" / "Developers" / "Temp" / "Ignored.uasset").write_bytes(b"x")
            (root / ".svn" / "pristine" / "ab" / "blob").write_bytes(b"0" * (1024 * 1024))

            self.assertEqual(count_project_cook_assets(root), 4)
            self.assertEqual(measure_svn_pristine_bytes(root), 1024 * 1024)

            # 无 Cooked 目录 + 含 C++ Editor 目标 -> 步骤 5 合并全量 Cook，步骤 6 自动计划为 0s
            cfg = PipelineConfig(preset_id="p-new", pack_mode=PackMode.LOCAL)
            state = {
                "project_root": str(root),
                "project_name": "GameProj",
                "root_exists": True,
                "has_svn": True,
                "has_uproject": False,
                "editor": {"editor_targets": ["GameProjEditor"], "receipt_exists": False},
                "cooked": {"target_exists": False},
            }
            params = EstimateParams(cook_base_sec=60.0, cook_sec_per_asset=1.0, runtime_stage_sec=100.0)
            plan = estimate_pipeline_plan(cfg, {"id": "p-new", "project_root": str(root)}, state, params=params)

            self.assertEqual(plan.estimate_source, "heuristic")
            self.assertEqual(plan.cook_asset_count, 4)
            self.assertEqual(plan.step_plan(StepId.PROJECT_SYNC).sub_mode, "revert_and_update")
            self.assertEqual(plan.step_plan(StepId.RUNTIME_BUILD).sub_mode, "stage_with_cook")
            # 100 (stage) + 60 (cook base) + 4 * 1.0 = 164.0
            self.assertAlmostEqual(plan.step_plan(StepId.RUNTIME_BUILD).planned_sec, 164.0, places=1)
            self.assertEqual(plan.step_plan(StepId.COOK).planned_sec, 0.0)
            self.assertEqual(plan.step_plan(StepId.COOK).source, "skip")
            self.assertEqual(plan.step_plan(StepId.PUBLISH).planned_sec, 0.0)

    def test_live_progress_dynamic_skip_overtime_and_sub_calibration(self) -> None:
        plan = PipelineTimingPlan(
            steps={
                StepId.PRE_CHECK: StepTimingPlan(StepId.PRE_CHECK, True, "disk", 10.0, "history"),
                StepId.COOK: StepTimingPlan(StepId.COOK, True, "full_cook", 100.0, "history"),
                StepId.PACK: StepTimingPlan(StepId.PACK, True, "patch", 50.0, "history"),
            },
            planned_total_sec=160.0,
            estimate_source="history",
        )
        states = {step: StepState(step) for step in StepId}
        states[StepId.PRE_CHECK].status = NodeStatus.SUCCESS
        states[StepId.PRE_CHECK].elapsed_seconds = 2.0
        states[StepId.COOK].status = NodeStatus.RUNNING
        states[StepId.PACK].status = NodeStatus.SKIPPED  # 动态跳过，应从总计划扣除 50s

        # 正常推进：有效总计划 = 110s，当前 Cook 已跑 50s -> (10 + 50) / 110 = 54.5%
        snap = compute_live_progress(plan, states, current_step=StepId.COOK, current_elapsed_sec=50.0)
        self.assertAlmostEqual(snap.effective_planned_total_sec, 110.0, places=1)
        self.assertFalse(snap.is_overtime)
        self.assertAlmostEqual(snap.progress_ratio, 60.0 / 110.0, places=3)

        # 超时态：Cook 已跑 140s（超过 100s，且总实际 142s > 110s），进度钳制在 0.99
        over_snap = compute_live_progress(plan, states, current_step=StepId.COOK, current_elapsed_sec=140.0)
        self.assertTrue(over_snap.is_overtime)
        self.assertEqual(over_snap.progress_ratio, 0.99)
        self.assertAlmostEqual(over_snap.overtime_sec, 32.0, places=1)
        self.assertAlmostEqual(over_snap.current_step_overtime_sec, 40.0, places=1)

        # 子进度动态校准：Cook 已跑 20s 完成 50/100 包 -> 反推 Cook 计划 40s
        cal_snap = compute_live_progress(
            plan,
            states,
            current_step=StepId.COOK,
            current_elapsed_sec=20.0,
            current_sub_progress={"completed": 50, "total": 100},
        )
        self.assertTrue(cal_snap.sub_progress_calibrated)
        self.assertAlmostEqual(cal_snap.current_step_planned_sec, 40.0, places=1)
        self.assertAlmostEqual(cal_snap.remaining_sec, 20.0, places=1)

        # 格式化工具检查
        self.assertEqual(format_duration(65), "01:05")
        self.assertEqual(format_duration(3665), "1:01:05")
        self.assertEqual(format_duration(None), "--:--")

    def test_orchestrator_records_timing_and_progress_widget_renders_overtime(self) -> None:
        _ensure_app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Proj"
            (root / "Content").mkdir(parents=True)
            (root / "Content" / "Hero.uasset").write_bytes(b"1")
            timing_path = Path(tmp) / "auto_pack_timing.jsonl"
            timing_store = TimingLogStore(timing_path)

            context = PluginContext(Path(tmp))

            class _FakeOss:
                def inspect_project_state(self, preset):
                    return {
                        "project_root": str(root),
                        "project_name": "Proj",
                        "root_exists": True,
                        "has_svn": False,
                        "has_uproject": True,
                        "editor": {"editor_targets": [], "code_plugins": []},
                        "cooked": {"target_exists": True, "has_metadata": True},
                        "manifest_exists": True,
                        "manifest_valid": True,
                        "manifest": {"mode": "io", "split_size_mb": 256, "io_response_version": 2, "version": "1.00"},
                    }

                def build_operation_params(self, preset, operation, overrides=None):
                    return {"operation": operation, **(overrides or {})}

                def get_active_credentials(self, preset):
                    return {}

                def create_worker_job(self, parent=None):
                    def _handle(op, _params):
                        if op == "cook":
                            return (
                                [
                                    {"event": "progress", "phase": "cook", "completed": 5, "total": 10},
                                    {"event": "result", "data": {"effective_mode": "incremental", "cooked_packages": 10}},
                                ],
                                True,
                            )
                        if op == "pack_dry_run":
                            return ([{"event": "result", "data": {"ok": True, "version": "1.01", "added_count": 1}}], True)
                        if op == "pack":
                            return ([{"event": "result", "data": {"ok": True, "version": "1.01", "pak_count": 1}}], True)
                        return ([{"event": "result", "data": {"ok": True}}], True)

                    return _FakeWorkerJob(_handle)

            class _FakeEngine:
                def inspect_engine(self, path):
                    return {"path": path, "version": "5.5.0"}

                def scan_engines(self):
                    return {"engines": [{"path": "C:/UE", "version": "5.5.0"}]}

            class _FakeToolchains:
                def discover_toolchains(self):
                    return [{"version": "14.38", "family": "VS2022"}]

            context.register_service("oss.publisher", _FakeOss(), owner_id="test")
            context.register_service("engine.discovery", _FakeEngine(), owner_id="test")
            context.register_service("engine.toolchains", _FakeToolchains(), owner_id="test")

            orch = AutoPackOrchestrator(context, timing_store=timing_store)
            progress_events: list[tuple[int, dict]] = []
            plan_events: list[dict] = []
            done_payloads: list[dict] = []
            loop = QEventLoop()

            orch.step_progress.connect(lambda sid, ev: progress_events.append((sid, ev)))
            orch.plan_updated.connect(lambda p: plan_events.append(p))

            def _on_done(res: dict) -> None:
                done_payloads.append(res)
                loop.quit()

            orch.completed.connect(_on_done)
            cfg = PipelineConfig(preset_id="p-demo", pack_mode=PackMode.LOCAL, min_free_disk_gb=0)
            preset = {"id": "p-demo", "preset_name": "Demo", "project_root": str(root), "engine_dir": "C:/UE", "enable_local_store": False, "enable_cloud_store": False}
            self.assertTrue(orch.start(preset, cfg))
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            orch.shutdown()

            self.assertEqual(len(done_payloads), 1)
            self.assertTrue(done_payloads[0]["ok"])
            self.assertTrue(len(plan_events) >= 1)
            self.assertTrue(any(sid == int(StepId.COOK) and ev.get("completed") == 5 for sid, ev in progress_events))

            # 验证独立 JSONL 日志已追加记录
            runs = timing_store.load_runs()
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["preset_id"], "p-demo")
            cook_row = next(r for r in runs[0]["steps"] if r["step_id"] == int(StepId.COOK))
            self.assertEqual(cook_row["status"], "success")
            self.assertEqual(cook_row["sub_mode"], "incremental_cook")
            self.assertEqual(cook_row["metrics"].get("cooked_packages"), 10)
            self.assertIsNotNone(cook_row["actual_sec"])

            # 验证双时间进度条控件超时与完成展示
            widget = TimingProgressWidget()
            widget.apply_completed(True, 120.0, 150.0)
            self.assertIn("提前", widget.summary_label.text())
            self.assertEqual(widget.progress_bar.value(), 1000)

            # 验证页面集成且兼容 page.progress
            page = AutoPackPage(context, storage=Path(tmp) / "auto_pack.json")
            self.assertIs(page.progress, page.timing_widget.progress_bar)
            page.shutdown()

    def test_speedrun_flowchart_countdown_green_red_delta_and_total_timer(self):
        _ensure_app()
        widget = FlowchartWidget()
        self.addCleanup(widget.deleteLater)

        plan = {
            "planned_total_sec": 190.0,
            "estimate_source": "history",
            "steps": {
                int(StepId.EDITOR_BUILD): {"enabled": True, "planned_sec": 20.0},
                int(StepId.RUNTIME_BUILD): {"enabled": True, "planned_sec": 20.0},
                int(StepId.COOK): {"enabled": True, "planned_sec": 76.0},
                int(StepId.PACK): {"enabled": True, "planned_sec": 10.0},
            },
        }
        widget.apply_timing_plan(plan)
        self.assertEqual(widget._nodes[StepId.COOK].time_text(), "1:16")
        self.assertEqual(widget.footer_planned_label.text(), "3:10")

        # 预计时间内完成 -> 绿色 + 负差值（-多少秒）
        widget.set_node_status(StepId.RUNTIME_BUILD, NodeStatus.SUCCESS, "完成", elapsed=9.0, planned=20.0)
        runtime_node = widget._nodes[StepId.RUNTIME_BUILD]
        self.assertFalse(runtime_node.is_overtime())
        self.assertEqual(widget.dot_color(StepId.RUNTIME_BUILD), STATUS_DOT_COLORS[NodeStatus.SUCCESS])
        self.assertIn("-11.0s", runtime_node.delta_text())
        self.assertEqual(runtime_node.time_text(), "0:09.0")

        # 超时完成 -> 红色 + 正超时秒数
        widget.set_node_status(StepId.EDITOR_BUILD, NodeStatus.SUCCESS, "完成", elapsed=32.0, planned=20.0)
        editor_node = widget._nodes[StepId.EDITOR_BUILD]
        self.assertTrue(editor_node.is_overtime())
        self.assertEqual(widget.dot_color(StepId.EDITOR_BUILD), STATUS_DOT_COLORS[NodeStatus.FAILED])
        self.assertIn("+12.0s", editor_node.delta_text())
        self.assertEqual(editor_node.time_text(), "0:32.0")

        # 运行中倒计时
        widget.set_node_status(StepId.COOK, NodeStatus.RUNNING, "烘焙中", elapsed=6.0, planned=76.0)
        cook_node = widget._nodes[StepId.COOK]
        self.assertFalse(cook_node.is_overtime())
        self.assertIn("倒计", cook_node.delta_text())
        self.assertIn("1:10", cook_node.delta_text())

        # 运行中超时 -> 立即转红并标明超时秒数
        widget.set_node_status(StepId.PACK, NodeStatus.RUNNING, "打包中", elapsed=15.5, planned=10.0)
        pack_node = widget._nodes[StepId.PACK]
        self.assertTrue(pack_node.is_overtime())
        self.assertEqual(widget.dot_color(StepId.PACK), STATUS_DOT_COLORS[NodeStatus.FAILED])
        self.assertIn("+5.5s", pack_node.delta_text())

        # 底部总耗时大号时钟与预计总耗时
        widget.update_total_timing(48.8, 190.0, current_step_remaining_sec=70.0, source_key="history")
        self.assertEqual(widget._total_clock_text, "00:48.8")
        self.assertEqual(widget.footer_planned_label.text(), "3:10")
        self.assertIn("倒计 1:10", widget.footer_left_label.text())

        # 已移除冗余顶栏（AUTO PACK · 速通计时）与进度条多余角标/手动导出 CSV 按钮
        self.assertFalse(hasattr(widget, "header_title_label"))
        tp_widget = TimingProgressWidget()
        self.addCleanup(tp_widget.deleteLater)
        self.assertFalse(hasattr(tp_widget, "export_csv_button"))
        self.assertFalse(hasattr(tp_widget, "source_badge"))
        self.assertFalse(hasattr(tp_widget, "current_step_label"))


if __name__ == "__main__":
    unittest.main()
