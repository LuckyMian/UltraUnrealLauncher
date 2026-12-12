"""冷 DDC 检测与自动热复 Cook（锁定确定性基线）单元测试。"""

from __future__ import annotations

import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from plugins.oss_publisher import cli, worker
from plugins.oss_publisher.config_store import ConfigStore, LOCAL_PACK_DEFAULTS, clean_reference_preset
from plugins.oss_publisher.packer.cooker import (
    CookDdcStats,
    CookRequest,
    StageRequest,
    run_cook,
    run_stage,
)
from plugins.oss_publisher.service import OssPublisherService

_COLD_DDC_LINES = [
    "LogCook: Display: Packages Cooked: 22086, Packages Incrementally Skipped: 0, Packages Skipped by Platform: 10, Total Packages: 22096",
    "LogCookStats: Display: TotalGetHits    =     71372",
    "LogCookStats: Display: TotalGetMisses  =     78736",
    "LogCookStats: Display: TotalGets       =    150108",
    "LogCookStats: Display: TotalGetHitPct  =  0.475471",
    "LogCookStats: Display: TotalPuts       =     83144",
    "LogCookStats: Display: StaticMesh                                   5366.88                   0.77          6719       4321.42",
    "LogCookStats: Display: MaterialShader                                 15.71                  17.62          3520        201.43",
    "LogCookStats: Display: Shader                                         11.13                   0.00         30632        429.97",
]

_WARM_DDC_LINES = [
    "LogCook: Display: Packages Cooked: 22086, Packages Incrementally Skipped: 0, Packages Skipped by Platform: 10, Total Packages: 22096",
    "LogCookStats: Display: TotalGetHits    =     72165",
    "LogCookStats: Display: TotalGetMisses  =       205",
    "LogCookStats: Display: TotalGets       =     72370",
    "LogCookStats: Display: TotalGetHitPct  =  0.997167",
    "LogCookStats: Display: TotalPuts       =         1",
    "LogCookStats: Display: StaticMesh                                      0.18                   0.13             0       5362.52",
    "LogCookStats: Display: MaterialShader                                  0.09                   5.55             0        933.36",
]


class _FakePopen:
    def __init__(self, command, lines=None, returncode=0):
        self.command = command
        self.pid = 4321
        self._returncode = returncode
        payload = "".join(f"{line}\n" for line in (lines or ["LogCook: Display: Done"])).encode("utf-8")
        self.stdout = io.BytesIO(payload)

    def poll(self):
        return self._returncode

    def wait(self, timeout=None):
        return self._returncode


def _make_fake_project(tmp: Path) -> tuple[Path, Path]:
    project_root = tmp / "DemoProject"
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "DemoProject.uproject").write_text("{}", encoding="utf-8")
    engine_dir = tmp / "UE_5.7"
    run_uat = engine_dir / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"
    run_uat.parent.mkdir(parents=True, exist_ok=True)
    run_uat.write_text("@echo off\n", encoding="utf-8")
    return project_root, engine_dir


class TestWarmDdcRecook(unittest.TestCase):
    def test_ddc_stats_parser_distinguishes_cold_and_warm(self):
        cold = CookDdcStats()
        for line in _COLD_DDC_LINES:
            cold.feed_line(line)
        self.assertTrue(cold.is_cold())
        self.assertEqual(cold.static_mesh_built, 6719)
        self.assertEqual(cold.total_shader_built, 3520 + 30632)
        self.assertEqual(cold.total_puts, 83144)
        self.assertAlmostEqual(cold.hit_pct or 0.0, 0.475471, places=6)
        self.assertIn("StaticMesh 现场构建 6719 个", cold.cold_reason())
        self.assertIn("Shader 现场编译 34152 个", cold.cold_reason())

        warm = CookDdcStats()
        for line in _WARM_DDC_LINES:
            warm.feed_line(line)
        self.assertFalse(warm.is_cold())
        self.assertEqual(warm.cold_reason(), "")
        self.assertEqual(warm.static_mesh_built, 0)
        self.assertEqual(warm.total_puts, 1)

        fallback_cold = CookDdcStats()
        for line in (
            "LogCookStats: Display: TotalGets = 1000",
            "LogCookStats: Display: TotalGetHitPct = 0.800000",
            "LogCookStats: Display: TotalPuts = 200",
        ):
            fallback_cold.feed_line(line)
        self.assertTrue(fallback_cold.is_cold())
        self.assertIn("DDC 命中率偏低", fallback_cold.cold_reason())

    def test_stage_with_cold_ddc_triggers_single_warm_recook_skipping_build(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))
            log_file = Path(tmp_name) / "stage.log"
            commands: list[list[str]] = []
            events: list[dict] = []

            def _spawn(cmd, **kw):
                commands.append(list(cmd))
                lines = _COLD_DDC_LINES if len(commands) == 1 else _WARM_DDC_LINES
                return _FakePopen(cmd, lines=lines)

            with mock.patch("plugins.oss_publisher.packer.cooker.subprocess.Popen", side_effect=_spawn):
                res = run_stage(
                    StageRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        skip_cook=False,
                        shader_formats=("SM6",),
                        log_file=log_file,
                        recook_after_cold_ddc=True,
                    ),
                    emit=events.append,
                )

            self.assertEqual(len(commands), 2)
            self.assertIn("-build", commands[0])
            self.assertIn("-cook", commands[0])
            self.assertNotIn("-build", commands[1])
            self.assertIn("-skipbuild", commands[1])
            self.assertIn("-cook", commands[1])
            self.assertIn("-stage", commands[1])
            self.assertIn("-iostore", commands[1])
            self.assertTrue(any("PCD3D_SM6" in arg for arg in commands[1]))
            self.assertTrue(res.cold_ddc_detected)
            self.assertTrue(res.warm_recook_performed)
            self.assertIn("StaticMesh", res.cold_ddc_reason)
            self.assertEqual(res.ddc_stats["static_mesh_built"], 6719)
            self.assertTrue(any(ev.get("phase") == "stage_warm_recook" for ev in events))
            log_text = log_file.read_text(encoding="utf-8")
            self.assertIn("[Warm DDC Recook]", log_text)
            self.assertIn("TotalPuts       =     83144", log_text)
            self.assertIn("TotalPuts       =         1", log_text)

    def test_stage_with_warm_ddc_or_disabled_flag_runs_once(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))

            # 1) 热 DDC 时只执行一次
            warm_cmds: list[list[str]] = []
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: (warm_cmds.append(list(cmd)), _FakePopen(cmd, lines=_WARM_DDC_LINES))[1],
            ):
                res_warm = run_stage(
                    StageRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        skip_cook=False,
                        log_file=Path(tmp_name) / "stage_warm.log",
                        recook_after_cold_ddc=True,
                    )
                )
            self.assertEqual(len(warm_cmds), 1)
            self.assertFalse(res_warm.cold_ddc_detected)
            self.assertFalse(res_warm.warm_recook_performed)

            # 2) 冷 DDC 但关闭开关时只执行一次
            disabled_cmds: list[list[str]] = []
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: (disabled_cmds.append(list(cmd)), _FakePopen(cmd, lines=_COLD_DDC_LINES))[1],
            ):
                res_disabled = run_stage(
                    StageRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        skip_cook=False,
                        log_file=Path(tmp_name) / "stage_disabled.log",
                        recook_after_cold_ddc=False,
                    )
                )
            self.assertEqual(len(disabled_cmds), 1)
            self.assertTrue(res_disabled.cold_ddc_detected)
            self.assertFalse(res_disabled.warm_recook_performed)

            # 3) skip_cook=True 时不触发复 Cook
            skip_cmds: list[list[str]] = []
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: (skip_cmds.append(list(cmd)), _FakePopen(cmd, lines=_COLD_DDC_LINES))[1],
            ):
                res_skip = run_stage(
                    StageRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        skip_cook=True,
                        log_file=Path(tmp_name) / "stage_skip.log",
                        recook_after_cold_ddc=True,
                    )
                )
            self.assertEqual(len(skip_cmds), 1)
            self.assertFalse(res_skip.cold_ddc_detected)
            self.assertFalse(res_skip.warm_recook_performed)

    def test_cook_full_and_fallback_full_trigger_warm_recook_but_incremental_does_not(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            project_root, engine_dir = _make_fake_project(Path(tmp_name))

            # 1) 全量 Cook + 冷 DDC -> 触发一次热复 Cook（第二遍不带 -iterate / -forcerecook）
            full_cmds: list[list[str]] = []
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: (
                    full_cmds.append(list(cmd)),
                    _FakePopen(cmd, lines=_COLD_DDC_LINES if len(full_cmds) == 1 else _WARM_DDC_LINES),
                )[1],
            ):
                res_full = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        strategy="full",
                        iterate=False,
                        shader_formats=("SM6",),
                        log_file=Path(tmp_name) / "cook_full.log",
                        recook_after_cold_ddc=True,
                    )
                )
            self.assertEqual(len(full_cmds), 2)
            self.assertTrue(any("-forcerecook" in arg for arg in full_cmds[0]))
            self.assertFalse(any("-forcerecook" in arg for arg in full_cmds[1]))
            self.assertNotIn("-iterate", full_cmds[1])
            self.assertIn("-iostore", full_cmds[1])
            self.assertTrue(res_full.cold_ddc_detected)
            self.assertTrue(res_full.warm_recook_performed)

            # 2) 增量 Cook 但 UE 转为 FULL COOK + 冷 DDC -> 同样触发热复 Cook
            fallback_lines = ["LogCook: Display: FULL COOK: ini changed"] + _COLD_DDC_LINES
            fb_cmds: list[list[str]] = []
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: (
                    fb_cmds.append(list(cmd)),
                    _FakePopen(cmd, lines=fallback_lines if len(fb_cmds) == 1 else _WARM_DDC_LINES),
                )[1],
            ):
                res_fb = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        strategy="patch",
                        iterate=True,
                        log_file=Path(tmp_name) / "cook_fb.log",
                        recook_after_cold_ddc=True,
                    )
                )
            self.assertEqual(len(fb_cmds), 2)
            self.assertEqual(res_fb.effective_mode, "full")
            self.assertTrue(res_fb.warm_recook_performed)

            # 3) 正常增量 Cook（未转全量）即便有少量现场构建 -> 不触发全量热复 Cook
            inc_cmds: list[list[str]] = []
            with mock.patch(
                "plugins.oss_publisher.packer.cooker.subprocess.Popen",
                side_effect=lambda cmd, **kw: (inc_cmds.append(list(cmd)), _FakePopen(cmd, lines=_COLD_DDC_LINES))[1],
            ):
                res_inc = run_cook(
                    CookRequest(
                        project_root=project_root,
                        engine_dir=engine_dir,
                        strategy="patch",
                        iterate=True,
                        log_file=Path(tmp_name) / "cook_inc.log",
                        recook_after_cold_ddc=True,
                    )
                )
            self.assertEqual(len(inc_cmds), 1)
            self.assertEqual(res_inc.effective_mode, "incremental")
            self.assertFalse(res_inc.warm_recook_performed)

    def test_config_service_worker_and_cli_wiring(self):
        self.assertTrue(LOCAL_PACK_DEFAULTS["recook_after_cold_ddc"])
        ref = clean_reference_preset({"recook_after_cold_ddc": False})
        self.assertFalse(ref["recook_after_cold_ddc"])

        with tempfile.TemporaryDirectory() as tmp_name:
            store = ConfigStore(Path(tmp_name) / "oss_publisher.json")
            preset = {
                "id": "p1",
                "preset_name": "Demo",
                "project_root": tmp_name,
                "recook_after_cold_ddc": False,
            }
            store.presets = [preset]
            store.last_preset_id = "p1"
            store.save()
            reloaded = ConfigStore(Path(tmp_name) / "oss_publisher.json")
            self.assertFalse(reloaded.presets[0]["recook_after_cold_ddc"])

            with self.assertRaises(ValueError):
                ConfigStore._clean([{"id": "bad", "recook_after_cold_ddc": "yes"}])

            svc = OssPublisherService(lambda: None)
            params = svc.build_operation_params(reloaded.presets[0], "stage")
            self.assertFalse(params["recook_after_cold_ddc"])
            params_default = svc.build_operation_params({"project_root": tmp_name}, "cook")
            self.assertTrue(params_default["recook_after_cold_ddc"])

        # CLI 解析默认 True，并支持 --no-recook-after-cold-ddc
        args_stage = cli.parser().parse_args(["stage", "--project-root", "E:/Demo"])
        self.assertTrue(args_stage.recook_after_cold_ddc)
        args_stage_off = cli.parser().parse_args(["stage", "--project-root", "E:/Demo", "--no-recook-after-cold-ddc"])
        self.assertFalse(args_stage_off.recook_after_cold_ddc)
        args_cook_off = cli.parser().parse_args(["cook", "--project-root", "E:/Demo", "--no-recook-after-cold-ddc"])
        self.assertFalse(args_cook_off.recook_after_cold_ddc)

        # Worker 透传 recook_after_cold_ddc
        captured = {}
        with mock.patch("plugins.oss_publisher.worker.run_stage") as mock_stage:
            mock_stage.return_value.to_dict.return_value = {"exit_code": 0}
            worker.execute("stage", {"project_root": "E:/Demo", "recook_after_cold_ddc": False}, lambda _ev: None, None)
            captured["stage_req"] = mock_stage.call_args[0][0]
        self.assertFalse(captured["stage_req"].recook_after_cold_ddc)

        with mock.patch("plugins.oss_publisher.worker.run_cook") as mock_cook:
            mock_cook.return_value.to_dict.return_value = {"exit_code": 0}
            worker.execute("cook", {"project_root": "E:/Demo", "recook_after_cold_ddc": False}, lambda _ev: None, None)
            captured["cook_req"] = mock_cook.call_args[0][0]
        self.assertFalse(captured["cook_req"].recook_after_cold_ddc)

    def test_page_checkbox_persistence_and_notice_text(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from launcher.plugin_api import PluginContext
        from plugins.oss_publisher.page import OssPublisherPage

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp_name:
            ctx = PluginContext(project_root=Path(tmp_name))
            with mock.patch(
                "plugins.oss_publisher.page.ConfigStore",
                side_effect=lambda *a, **kw: ConfigStore(Path(tmp_name) / "oss_publisher.json"),
            ):
                page = OssPublisherPage(ctx)
                try:
                    self.assertTrue(page.recook_after_cold_ddc.isChecked())
                    page.fields["project_root"].setText(tmp_name)
                    page.recook_after_cold_ddc.setChecked(False)
                    self.assertFalse(page.params()["recook_after_cold_ddc"])
                    self.assertFalse(page._current_preset()["recook_after_cold_ddc"])

                    page._event({
                        "event": "result",
                        "operation": "stage",
                        "ok": True,
                        "data": {
                            "cook_config": "Shipping",
                            "staged_dir": tmp_name,
                            "duration_sec": 210.5,
                            "warm_recook_performed": True,
                            "warm_recook_duration_sec": 182.3,
                        },
                    })
                    self.assertIn("已自动热 DDC 复 Cook (182.3s)", page.notice.text())

                    page._event({
                        "event": "result",
                        "operation": "cook",
                        "ok": True,
                        "data": {
                            "cook_config": "Shipping",
                            "iterate": False,
                            "effective_mode": "full",
                            "duration_sec": 195.0,
                            "warm_recook_performed": True,
                            "warm_recook_duration_sec": 170.2,
                        },
                    })
                    self.assertIn("已自动热 DDC 复 Cook (170.2s)", page.notice.text())
                finally:
                    page.shutdown()
                    page.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
