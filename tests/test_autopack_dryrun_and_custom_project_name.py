"""回归测试：pack_dry_run worker 支持、自定义工程名/真实工程名打包兼容与 AutoPack 预览失败拦截。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.oss_publisher import worker
from plugins.oss_publisher.packer.pipeline import PackRequest, run_pack_pipeline


def _make_ue_project_fixture(root: Path, dir_name: str = "ReleaseTEST1", ue_name: str = "BJ_JiuKeShu") -> Path:
    project_root = root / dir_name
    cooked = project_root / "Saved" / "Cooked" / "Windows"
    build_dir = project_root / "Windows"
    (project_root / "Config").mkdir(parents=True, exist_ok=True)
    (project_root / "Plugins" / "DemoPlugin").mkdir(parents=True, exist_ok=True)
    (project_root / "Intermediate" / "Staging" / "Win64").mkdir(parents=True, exist_ok=True)
    (cooked / ue_name / "Content").mkdir(parents=True, exist_ok=True)
    (cooked / ue_name / "Metadata").mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)

    (project_root / f"{ue_name}.uproject").write_text(
        json.dumps({"FileVersion": 3, "Plugins": [{"Name": "DemoPlugin", "Enabled": True}]}),
        encoding="utf-8",
    )
    (project_root / "Config" / "DefaultEngine.ini").write_text("[/Script/Engine.Engine]\n", encoding="utf-8")
    (project_root / "Plugins" / "DemoPlugin" / "DemoPlugin.uplugin").write_text(
        json.dumps({"FileVersion": 3, "FriendlyName": "DemoPlugin"}),
        encoding="utf-8",
    )
    (project_root / "Intermediate" / "Staging" / "Win64" / f"{ue_name}.upluginmanifest").write_text(
        json.dumps({"Contents": [{"File": f"../../../{ue_name}/Plugins/DemoPlugin/DemoPlugin.uplugin"}]}),
        encoding="utf-8",
    )
    (cooked / ue_name / "Content" / "TestAsset.uasset").write_bytes(b"uasset-data-1")
    (cooked / ue_name / "AssetRegistry.bin").write_bytes(b"asset-registry")

    ufs_lines = [
        f"{ue_name}/{ue_name}.uproject",
        f"{ue_name}/Config/DefaultEngine.ini",
        f"{ue_name}/Plugins/DemoPlugin/DemoPlugin.uplugin",
        f"{ue_name}/Plugins/{ue_name}.upluginmanifest",
        f"{ue_name}/Content/TestAsset.uasset",
        f"{ue_name}/AssetRegistry.bin",
    ]
    (build_dir / "Manifest_UFSFiles_Win64.txt").write_text("\n".join(ufs_lines) + "\n", encoding="utf-8")
    return project_root


def _make_fake_unrealpak(root: Path) -> Path:
    fake_exe = root / "UnrealPak.exe"
    fake_exe.write_bytes(b"fake")
    return fake_exe


def _fake_build_plan(plan, sources, *, unrealpak, out_root, cooked_root, project_name, **kwargs):
    from plugins.oss_publisher.packer.unrealpak import BuildOutput

    pak_dir = Path(out_root) / project_name / "Content" / "Paks"
    pak_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, list[Path]] = {}
    for entry in plan.manifest.paks:
        built: list[Path] = []
        for rel in entry.artifacts:
            target = Path(out_root) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f"pak:{entry.id}".encode("utf-8"))
            built.append(target)
        artifacts[entry.id] = built
    return BuildOutput(artifacts=artifacts)


class AutoPackDryRunAndCustomProjectNameTest(unittest.TestCase):
    def test_worker_supports_pack_dry_run_with_custom_project_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_root = _make_ue_project_fixture(root, dir_name="ReleaseTEST1", ue_name="BJ_JiuKeShu")
            events: list[dict] = []
            result = worker.execute(
                "pack_dry_run",
                {
                    "project_root": str(project_root),
                    "project_name": "ReleaseTEST1",
                    "pack_mode": "pak",
                    "strategy": "full",
                },
                emit=events.append,
                cancel_event=threading.Event(),
            )
            self.assertTrue(result["dry_run"])
            self.assertEqual(result["project_name"], "BJ_JiuKeShu")
            self.assertEqual(result["effective_strategy"], "full")
            self.assertFalse((project_root / "Release" / "PakManifest.json").exists())
            self.assertTrue(
                any("与 UE 真实工程名 'BJ_JiuKeShu' 不同" in str(ev.get("message") or "") for ev in events)
            )

    def test_both_real_and_custom_project_name_can_pack_full(self) -> None:
        for preset_project_name in ("BJ_JiuKeShu", "ReleaseTEST1", "自定义显示名_测试"):
            with self.subTest(preset_project_name=preset_project_name):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    project_root = _make_ue_project_fixture(root, dir_name="ReleaseTEST1", ue_name="BJ_JiuKeShu")
                    fake_unrealpak = _make_fake_unrealpak(root)
                    with mock.patch("plugins.oss_publisher.packer.pipeline.build_plan", side_effect=_fake_build_plan):
                        result = run_pack_pipeline(
                            PackRequest(
                                project_root=project_root,
                                project_name=preset_project_name,
                                unrealpak=fake_unrealpak,
                                pack_mode="pak",
                                strategy="full",
                                dry_run=False,
                            )
                        )
                    self.assertEqual(result.project_name, "BJ_JiuKeShu")
                    self.assertTrue((project_root / "Release" / "PakManifest.json").is_file())
                    paks_dir = project_root / "Release" / "BJ_JiuKeShu" / "Content" / "Paks"
                    self.assertTrue(paks_dir.is_dir())
                    self.assertTrue(any(paks_dir.glob("*.pak")))

    def test_orchestrator_stops_when_preview_fails(self) -> None:
        from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
        from plugins.auto_pack.orchestrator import _PipelineTask

        class _FakeContext:
            project_root = str(ROOT)

            def __init__(self, oss_service):
                self._services = {
                    "oss.publisher": oss_service,
                    "engine.toolchains": {"discover_toolchains": lambda: [{"version": "14.38", "installed": True}]},
                }

            def get_service(self, name: str):
                return self._services.get(name)

            def append_log(self, *_args, **_kwargs):
                pass

        oss_service = {
            "inspect_project_state": lambda _preset: {
                "project_root": "F:/UnrealProject/ReleaseTEST1",
                "project_name": "BJ_JiuKeShu",
                "root_exists": True,
                "dir_empty": False,
                "has_svn": False,
                "has_uproject": True,
                "uproject_path": "F:/UnrealProject/ReleaseTEST1/BJ_JiuKeShu.uproject",
                "engine": {"path": "F:/UE_5.7", "version": "5.7"},
                "manifest_exists": False,
                "manifest_valid": False,
                "cooked": {"target_exists": True, "has_metadata": True, "shader_mismatch": False},
                "editor": {"editor_targets": [], "receipt_exists": True, "modules_valid": True, "newest_source_mtime": 0.0, "code_plugins": []},
                "runtime": {"staged_exists": True, "runtime_ready": True, "has_non_ufs_manifest": True, "has_ufs_manifest": True},
            },
        }
        pipeline = PipelineContext(
            config=PipelineConfig(preset_id="p1", pack_mode=PackMode.LOCAL, auto_continue_after_preview=True),
            preset={"id": "p1", "project_root": "F:/UnrealProject/ReleaseTEST1", "project_name": "ReleaseTEST1"},
        )
        task = _PipelineTask(_FakeContext(oss_service), pipeline, diagnostic=False, cancel_event=threading.Event())
        called_ops: list[str] = []

        def fake_run_worker(operation: str, overrides=None):
            called_ops.append(operation)
            if operation == "cook":
                return {"ok": True}
            if operation == "pack_dry_run":
                return {"ok": False, "error": "模拟预览失败"}
            return {"ok": True}

        finished: list[dict] = []
        task.completed.connect(finished.append)
        fake_disk = (1000 * 1024**3, 400 * 1024**3, 600 * 1024**3)
        with (
            mock.patch("plugins.auto_pack.pre_check.shutil.disk_usage", return_value=fake_disk),
            mock.patch.object(task, "_run_worker", side_effect=fake_run_worker),
        ):
            task._execute()

        self.assertIn("pack_dry_run", called_ops)
        self.assertNotIn("pack", called_ops)
        self.assertEqual(pipeline.step_states[StepId.PREVIEW].status, NodeStatus.FAILED)
        self.assertIn("模拟预览失败", pipeline.step_states[StepId.PREVIEW].message)
        self.assertEqual(len(finished), 1)
        self.assertFalse(finished[0]["ok"])
        self.assertEqual(finished[0]["interrupted_step"], int(StepId.PREVIEW))

    def test_shader_mismatch_allows_extra_unselected_sm5_when_sm6_present(self) -> None:
        from plugins.oss_publisher.service import _inspect_cooked_shader_mismatch

        with tempfile.TemporaryDirectory() as tmp:
            cooked = Path(tmp) / "Windows"
            (cooked / "Engine").mkdir(parents=True)
            (cooked / "Game" / "Metadata" / "ShaderLibrarySource").mkdir(parents=True)
            (cooked / "Engine" / "GlobalShaderCache-PCD3D_SM5.bin").write_bytes(b"sm5")
            (cooked / "Game" / "Metadata" / "ShaderLibrarySource" / "ShaderArchive-Game-PCD3D_SM5.ushaderbytecode").write_bytes(b"meta")

            # 仅有 SM5 缺少 SM6：仍应判定为不匹配（需要重烘）
            mismatch, reason = _inspect_cooked_shader_mismatch(cooked, ("SM6",))
            self.assertTrue(mismatch)
            self.assertIn("缺少已勾选的 SM6", reason)

            # 补齐 SM6 后，即使额外存在未勾选的 SM5（如 DefaultEngine.ini 启用 DX11 SM5），不再反复强制全量 Cook
            (cooked / "Engine" / "GlobalShaderCache-PCD3D_SM6.bin").write_bytes(b"sm6")
            mismatch2, reason2 = _inspect_cooked_shader_mismatch(cooked, ("SM6",))
            self.assertFalse(mismatch2)
            self.assertEqual(reason2, "")

    def test_orchestrator_auto_falls_back_to_compact_on_sensitive_delete(self) -> None:
        from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
        from plugins.auto_pack.orchestrator import _PipelineTask

        class _FakeContext:
            project_root = str(ROOT)

            def __init__(self, oss_service):
                self._services = {
                    "oss.publisher": oss_service,
                    "engine.toolchains": {"discover_toolchains": lambda: [{"version": "14.38", "installed": True}]},
                }

            def get_service(self, name: str):
                return self._services.get(name)

            def append_log(self, *_args, **_kwargs):
                pass

        oss_service = {
            "inspect_project_state": lambda _preset: {
                "project_root": "F:/UnrealProject/ReleaseTEST1",
                "project_name": "BJ_JiuKeShu",
                "root_exists": True,
                "dir_empty": False,
                "has_svn": False,
                "has_uproject": True,
                "uproject_path": "F:/UnrealProject/ReleaseTEST1/BJ_JiuKeShu.uproject",
                "engine": {"path": "F:/UE_5.7", "version": "5.7"},
                "manifest_exists": True,
                "manifest_valid": True,
                "manifest": {"mode": "io", "split_size_mb": 256, "io_response_version": 2, "version": "1.0.0"},
                "cooked": {"target_exists": True, "has_metadata": True, "shader_mismatch": False},
                "editor": {"editor_targets": [], "receipt_exists": True, "modules_valid": True, "newest_source_mtime": 0.0, "code_plugins": []},
                "runtime": {"staged_exists": True, "runtime_ready": True, "has_non_ufs_manifest": True, "has_ufs_manifest": True},
            },
        }
        pipeline = PipelineContext(
            config=PipelineConfig(preset_id="p1", pack_mode=PackMode.LOCAL, auto_continue_after_preview=True),
            preset={"id": "p1", "project_root": "F:/UnrealProject/ReleaseTEST1", "project_name": "ReleaseTEST1", "pack_mode": "io", "split_pak_size_mb": 256},
        )
        task = _PipelineTask(_FakeContext(oss_service), pipeline, diagnostic=False, cancel_event=threading.Event())
        calls: list[tuple[str, dict | None]] = []

        def fake_run_worker(operation: str, overrides=None):
            calls.append((operation, overrides))
            if operation == "cook":
                return {"ok": True}
            if operation == "pack_dry_run" and (overrides or {}).get("strategy") == "patch":
                return {"ok": False, "code": "ERR_SHADOWED_SENSITIVE_DELETE", "error": "检测到敏感非资产删除，建议改用 compact"}
            if operation == "pack_dry_run" and (overrides or {}).get("strategy") == "compact":
                return {"ok": True, "effective_strategy": "compact", "version": "1.1.0"}
            if operation == "pack":
                return {"ok": True, "version": "1.1.0"}
            return {"ok": True}

        finished: list[dict] = []
        task.completed.connect(finished.append)
        fake_disk = (1000 * 1024**3, 400 * 1024**3, 600 * 1024**3)
        with (
            mock.patch("plugins.auto_pack.pre_check.shutil.disk_usage", return_value=fake_disk),
            mock.patch.object(task, "_run_worker", side_effect=fake_run_worker),
        ):
            task._execute()

        self.assertIn(("pack_dry_run", {"strategy": "patch"}), calls)
        self.assertIn(("pack_dry_run", {"strategy": "compact"}), calls)
        self.assertIn(("pack", {"strategy": "compact"}), calls)
        self.assertEqual(pipeline.effective_strategy, "compact")
        self.assertEqual(pipeline.step_states[StepId.PREVIEW].status, NodeStatus.SUCCESS)
        self.assertEqual(pipeline.step_states[StepId.PACK].status, NodeStatus.SUCCESS)
        self.assertEqual(len(finished), 1)
        self.assertTrue(finished[0]["ok"])


if __name__ == "__main__":
    unittest.main()
