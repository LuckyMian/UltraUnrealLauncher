"""打包默认版本号三级基准探测（本地存储 → 云端 OSS → 本地 Release）与首次打包提示回归测试。"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.auto_pack.models import NodeStatus, PackMode, PipelineConfig, PipelineContext, StepId
from plugins.auto_pack.orchestrator import _PipelineTask
from plugins.oss_publisher import worker as oss_worker
from plugins.oss_publisher.core.storage import MemStore, PutOptions
from plugins.oss_publisher.packer.versioning import (
    BaselineVersionResult,
    pick_latest_version,
    resolve_baseline_version,
)
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.service import OssPublisherService

ROOT = Path(__file__).resolve().parents[1]
app = QApplication.instance() or QApplication([])


class _FailingStore:
    def list_objects(self, prefix: str):
        raise AssertionError(f"不应调用该方法: list_objects({prefix})")

    def get_bytes(self, key: str):
        raise AssertionError(f"不应调用该方法: get_bytes({key})")


class _ErrorCloudStore:
    def list_objects(self, prefix: str):
        raise OSError("模拟云端网络超时")

    def get_bytes(self, key: str):
        raise OSError("模拟云端网络超时")


def _put_store_json(store: MemStore, key: str, payload: dict) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    store.put_bytes(key, raw, PutOptions("application/json", "no-cache", len(raw)))


def _write_local_fs_version(store_root: Path, prefix: str, version: str, *, write_latest: bool = True, channel: str = "stable") -> None:
    manifests = store_root / prefix / "manifests"
    manifests.mkdir(parents=True, exist_ok=True)
    (manifests / f"{version}.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    (manifests / f"{version}.json.meta.json").write_text("{}", encoding="utf-8")
    if write_latest:
        latest_dir = store_root / prefix / "channels" / channel
        latest_dir.mkdir(parents=True, exist_ok=True)
        (latest_dir / "latest.json").write_text(json.dumps({"version": version}), encoding="utf-8")


class _Context(PluginContext):
    def __init__(self, root: Path, services: dict | None = None):
        super().__init__(root)
        self._services = services or {}

    def get_service(self, service_id: str):
        return self._services.get(service_id)


class _FakeWorkerJob(QObject):
    event_received = Signal(dict)
    completed = Signal(bool)

    def __init__(self, recorder: list[tuple[str, dict]], results: dict[str, dict]) -> None:
        super().__init__()
        self._recorder = recorder
        self._results = results

    def start(self, operation: str, params: dict, launcher_root: str, credentials: dict | None = None) -> None:
        self._recorder.append((operation, dict(params)))
        payload = dict(self._results.get(operation) or {"ok": True})
        ok = bool(payload.pop("ok", True))

        def _deliver() -> None:
            if not ok and payload.get("error"):
                self.event_received.emit({"event": "error", "message": payload["error"]})
            if payload:
                self.event_received.emit({"event": "result", "data": payload})
            self.completed.emit(ok)

        QTimer.singleShot(0, _deliver)

    def shutdown(self) -> None:
        pass


class BaselineVersionProbeTests(unittest.TestCase):
    def test_pick_latest_version_uses_numeric_order(self) -> None:
        self.assertEqual(pick_latest_version(["1.00", "1.09", "1.10", "1.02"]), "1.10")
        self.assertEqual(pick_latest_version(["1.9", "1.10", "2.0"]), "2.00")
        self.assertIsNone(pick_latest_version(["", None]))

    def test_tier1_local_store_hits_and_short_circuits_cloud_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            local_store = root / "R_drive"
            _write_local_fs_version(local_store, "CS_JianFaWangJiang", "1.00")
            _write_local_fs_version(local_store, "CS_JianFaWangJiang", "1.09")
            _write_local_fs_version(local_store, "CS_JianFaWangJiang", "1.10", write_latest=False)

            release_dir = root / "Release"
            release_dir.mkdir()
            (release_dir / "PakManifest.json").write_text(
                json.dumps({"schema": 2, "version": "1.00", "paks": []}),
                encoding="utf-8",
            )

            result = resolve_baseline_version(
                {
                    "prefix": "CS_JianFaWangJiang",
                    "local_store": str(local_store),
                    "release_dir": str(release_dir),
                    "channel": "stable",
                },
                cloud_store_client=_FailingStore(),
                fallback_env_local_store=False,
            )

            self.assertFalse(result.is_first_pack)
            self.assertEqual(result.version, "1.10")
            self.assertEqual(result.source, "local_store")
            self.assertEqual(len(result.steps), 1)
            self.assertTrue(result.steps[0].found)

    def test_tier1_does_not_create_missing_local_store_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            missing_store = Path(temp) / "unmounted_R"
            result = resolve_baseline_version(
                {
                    "prefix": "Demo",
                    "local_store": str(missing_store),
                    "release_dir": str(Path(temp) / "Release"),
                },
                include_cloud=False,
                fallback_env_local_store=False,
            )
            self.assertFalse(missing_store.exists())
            self.assertTrue(result.is_first_pack)
            self.assertIsNone(result.version)

    def test_tier2_cloud_store_hits_and_short_circuits_release(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            empty_local = root / "R_empty"
            empty_local.mkdir()

            cloud = MemStore()
            _put_store_json(cloud, "Demo/manifests/1.00.json", {"version": "1.00"})
            _put_store_json(cloud, "Demo/manifests/2.03.json", {"version": "2.03"})
            _put_store_json(cloud, "Demo/channels/stable/latest.json", {"version": "2.03"})

            release_dir = root / "Release"
            release_dir.mkdir()
            (release_dir / "PakManifest.json").write_text(
                json.dumps({"schema": 2, "version": "1.00", "paks": []}),
                encoding="utf-8",
            )

            result = resolve_baseline_version(
                {
                    "prefix": "Demo",
                    "local_store": str(empty_local),
                    "release_dir": str(release_dir),
                    "bucket": "my-bucket",
                },
                cloud_store_client=cloud,
                fallback_env_local_store=False,
            )

            self.assertFalse(result.is_first_pack)
            self.assertEqual(result.version, "2.03")
            self.assertEqual(result.source, "cloud_store")
            self.assertEqual([s.source for s in result.steps], ["local_store", "cloud_store"])

    def test_tier3_local_release_fallback_when_local_and_cloud_miss_or_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            empty_local = root / "R_empty"
            empty_local.mkdir()
            release_dir = root / "Release"
            release_dir.mkdir()
            (release_dir / "PakManifest.json").write_text(
                json.dumps({"schema": 2, "version": "1.25", "paks": []}),
                encoding="utf-8",
            )

            result = resolve_baseline_version(
                {
                    "prefix": "Demo",
                    "local_store": str(empty_local),
                    "release_dir": str(release_dir),
                    "bucket": "my-bucket",
                },
                cloud_store_client=_ErrorCloudStore(),
                fallback_env_local_store=False,
            )

            self.assertFalse(result.is_first_pack)
            self.assertEqual(result.version, "1.25")
            self.assertEqual(result.source, "local_release")
            self.assertEqual([s.source for s in result.steps], ["local_store", "cloud_store", "local_release"])
            self.assertIn("模拟云端网络超时", result.steps[1].error)

    def test_all_three_miss_marks_first_pack(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            empty_local = root / "R_empty"
            empty_local.mkdir()
            empty_cloud = MemStore()
            release_dir = root / "Release"

            result = resolve_baseline_version(
                {
                    "prefix": "NewProject",
                    "local_store": str(empty_local),
                    "release_dir": str(release_dir),
                    "bucket": "my-bucket",
                },
                cloud_store_client=empty_cloud,
                fallback_env_local_store=False,
            )

            self.assertTrue(result.is_first_pack)
            self.assertIsNone(result.version)
            self.assertIsNone(result.source)
            self.assertEqual([s.source for s in result.steps], ["local_store", "cloud_store", "local_release"])
            msg = result.format_first_pack_message("NewProject")
            self.assertIn("第一次打包", msg)
            self.assertIn("1.00", msg)
            self.assertIn("本地存储", msg)
            self.assertIn("云端 OSS", msg)
            self.assertIn("本地 Release", msg)

    def test_worker_pack_dry_run_advances_to_2_00_after_release_cleared(self) -> None:
        """复现清空本地 Release 但本地存储已有 1.00 时，打包自动进位到 2.00 而不重置为 1.00。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            proj = root / "CS_JianFaWangJiang"
            cooked = proj / "Saved" / "Cooked" / "Windows"
            (cooked / "CS_JianFaWangJiang" / "Content").mkdir(parents=True)
            (proj / "CS_JianFaWangJiang.uproject").write_text(json.dumps({"FileVersion": 3}), encoding="utf-8")
            (cooked / "CS_JianFaWangJiang" / "Content" / "Sample.txt").write_bytes(b"hello-world")
            release_dir = proj / "Release"
            # 故意不创建 Release/PakManifest.json，模拟目录被清空

            local_store = root / "R_store"
            _write_local_fs_version(local_store, "CS_JianFaWangJiang", "1.00")

            events: list[dict] = []
            result = oss_worker.execute(
                "pack_dry_run",
                {
                    "project_root": str(proj),
                    "release_dir": str(release_dir),
                    "project_name": "CS_JianFaWangJiang",
                    "prefix": "CS_JianFaWangJiang",
                    "pack_mode": "pak",
                    "strategy": "patch",
                    "local_store": str(local_store),
                    "enable_local_store": True,
                    "enable_cloud_store": False,
                    "include_cloud": False,
                },
                events.append,
                threading.Event(),
            )

            self.assertEqual(result["effective_strategy"], "full")
            self.assertEqual(result["previous_version"], "1.00")
            self.assertEqual(result["previous_version_source"], "local_store")
            self.assertEqual(result["version"], "2.00")
            self.assertTrue(any("命中本地存储" in str(ev.get("message", "")) for ev in events))

    def test_oss_page_first_pack_prompt_and_version_preview(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            proj = root / "GameX"
            proj.mkdir()
            (proj / "GameX.uproject").write_text(json.dumps({"FileVersion": 3}), encoding="utf-8")
            release_dir = proj / "Release"
            local_store = root / "R_store"
            local_store.mkdir()

            ctx = _Context(ROOT)
            page = OssPublisherPage(ctx, storage=root / "oss_cfg.json")
            self.addCleanup(page.shutdown)
            page.fields["project_root"].setText(str(proj))
            page.fields["release_dir"].setText(str(release_dir))
            page.fields["project_name"].setText("GameX")
            page.fields["prefix"].setText("GameX")
            page.fields["local_store_dir"].setText(str(local_store))
            page.fields["version"].setText("")
            page.local_mode.setChecked(True)
            page.cloud_mode.setChecked(False)

            # 1) 三条均未命中时：弹窗提示首次打包；用户取消则不启动 worker
            with (
                mock.patch.object(page, "_confirm_first_pack", return_value=False) as confirm_mock,
                mock.patch.object(page.job, "start") as start_mock,
            ):
                page.run_operation("pack")
                confirm_mock.assert_called_once()
                start_mock.assert_not_called()

            # 2) 用户点击继续打包：透传 baseline_probe_done=True 启动 worker
            with (
                mock.patch.object(page, "_confirm_first_pack", return_value=True) as confirm_mock,
                mock.patch.object(page.job, "start") as start_mock,
            ):
                page.run_operation("pack")
                confirm_mock.assert_called_once()
                start_mock.assert_called_once()
                called_params = start_mock.call_args.args[1]
                self.assertTrue(called_params["baseline_probe_done"])
                self.assertEqual(called_params["baseline_version"], "")

            # 3) 本地存储写入 1.00 后：版本预览直接显示 1.00（本地存储）-> 2.00，且打包不弹窗
            _write_local_fs_version(local_store, "GameX", "1.00")
            page.refresh_version_preview()
            self.assertIn("1.00（本地存储）", page.version_preview_label.text())
            self.assertIn("2.00", page.version_preview_label.text())

            with (
                mock.patch.object(page, "_confirm_first_pack", side_effect=AssertionError("命中本地存储不应弹窗")),
                mock.patch.object(page.job, "start") as start_mock,
            ):
                page.run_operation("pack")
                start_mock.assert_called_once()
                called_params = start_mock.call_args.args[1]
                self.assertEqual(called_params["baseline_version"], "1.00")
                self.assertEqual(called_params["baseline_version_source"], "local_store")
                self.assertTrue(called_params["baseline_probe_done"])

    def test_auto_pack_orchestrator_probe_prompt_and_unattended(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            proj = root / "GameY"
            proj.mkdir()
            (proj / "GameY.uproject").write_text(json.dumps({"FileVersion": 3}), encoding="utf-8")
            release_dir = proj / "Release"
            local_store = root / "R_store"
            local_store.mkdir()

            def _run_case(probe_payload: dict, *, unattended: bool = False, confirm_return: bool = True):
                recorder: list[tuple[str, dict]] = []
                probe_calls: list[dict] = []
                confirm_calls: list[dict] = []

                def fake_resolve(preset, *, credentials=None, overrides=None, include_cloud=True):
                    probe_calls.append(dict(preset))
                    return dict(probe_payload)

                oss_service = {
                    "inspect_project_state": lambda preset: {
                        "project_root": str(proj),
                        "project_name": "GameY",
                        "root_exists": True,
                        "dir_empty": False,
                        "has_svn": False,
                        "has_uproject": True,
                        "manifest_exists": False,
                        "manifest_valid": False,
                        "manifest": {},
                        "cooked": {"target_exists": True, "has_metadata": True},
                        "editor": {"editor_targets": [], "code_plugins": []},
                        "runtime": {"runtime_ready": True},
                    },
                    "build_operation_params": lambda preset, op, overrides=None: {**preset, **(overrides or {})},
                    "get_active_credentials": lambda preset=None: {},
                    "resolve_baseline_version": fake_resolve,
                    "create_worker_job": lambda parent=None: _FakeWorkerJob(
                        recorder,
                        {
                            "pack_dry_run": {"ok": True, "version": "2.00" if probe_payload.get("version") else "1.00"},
                            "pack": {"ok": True, "version": "2.00" if probe_payload.get("version") else "1.00"},
                        },
                    ),
                }

                enabled = {step: False for step in StepId}
                enabled[StepId.PREVIEW] = True
                enabled[StepId.PACK] = True
                cfg = PipelineConfig(
                    unattended=unattended,
                    pack_mode=PackMode.LOCAL,
                    enabled_steps=enabled,
                )
                preset = {
                    "id": "p-y",
                    "preset_name": "GameY",
                    "project_name": "GameY",
                    "project_root": str(proj),
                    "release_dir": str(release_dir),
                    "local_store_dir": str(local_store),
                    "enable_local_store": True,
                    "enable_cloud_store": False,
                }
                pipeline = PipelineContext(config=cfg, preset=preset)
                done: list[dict] = []

                def confirmer(payload: dict) -> bool:
                    confirm_calls.append(payload)
                    return confirm_return

                task = _PipelineTask(
                    _Context(ROOT, {"oss.publisher": oss_service}),
                    pipeline,
                    diagnostic=False,
                    cancel_event=threading.Event(),
                    first_pack_confirmer=confirmer,
                )
                task.completed.connect(done.append)
                task.run()
                return done[-1], recorder, probe_calls, confirm_calls

            # Case 1: 本地存储命中 1.00 -> 不弹窗，只探测一次，透传 baseline_version='1.00' 给 preview & pack
            res1, rec1, probes1, confirms1 = _run_case(
                {"version": "1.00", "source": "local_store", "source_label": "本地存储", "is_first_pack": False, "steps": []}
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(len(probes1), 1)
            self.assertEqual(len(confirms1), 0)
            self.assertEqual([op for op, _ in rec1], ["pack_dry_run", "pack"])
            self.assertEqual(rec1[0][1]["baseline_version"], "1.00")
            self.assertEqual(rec1[1][1]["baseline_version"], "1.00")
            self.assertTrue(rec1[1][1]["baseline_probe_done"])

            # Case 2: 三条均未命中，交互模式用户点「继续打包」-> 弹窗一次并继续打包
            first_probe = {
                "version": None,
                "source": None,
                "source_label": "",
                "is_first_pack": True,
                "steps": [],
                "first_pack_message": "判定为第一次打包（1.00）",
            }
            res2, rec2, probes2, confirms2 = _run_case(first_probe, confirm_return=True)
            self.assertTrue(res2["ok"])
            self.assertEqual(len(probes2), 1)
            self.assertEqual(len(confirms2), 1)
            self.assertEqual([op for op, _ in rec2], ["pack_dry_run", "pack"])

            # Case 3: 三条均未命中，用户点「取消」-> 暂停中止且不调用打包 worker
            res3, rec3, _, confirms3 = _run_case(first_probe, confirm_return=False)
            self.assertFalse(res3["ok"])
            self.assertEqual(res3["status"], NodeStatus.PAUSED.value)
            self.assertEqual(len(confirms3), 1)
            self.assertEqual(rec3, [])

            # Case 4: 无人值守模式三条均未命中 -> 不弹窗直接继续
            res4, rec4, _, confirms4 = _run_case(first_probe, unattended=True)
            self.assertTrue(res4["ok"])
            self.assertEqual(len(confirms4), 0)
            self.assertEqual([op for op, _ in rec4], ["pack_dry_run", "pack"])

    def test_service_resolve_baseline_version_exposes_first_pack_message(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            service = OssPublisherService(lambda: None, storage=root / "oss.json")
            local_store = root / "R_store"
            local_store.mkdir()
            preset = {
                "id": "p1",
                "project_name": "DemoSvc",
                "prefix": "DemoSvc",
                "project_root": str(root / "DemoSvc"),
                "release_dir": str(root / "DemoSvc" / "Release"),
                "local_store_dir": str(local_store),
                "enable_local_store": True,
                "enable_cloud_store": False,
            }
            first = service.resolve_baseline_version(preset, include_cloud=False)
            self.assertTrue(first["is_first_pack"])
            self.assertIn("第一次打包", first["first_pack_message"])

            _write_local_fs_version(local_store, "DemoSvc", "1.05")
            hit = service.resolve_baseline_version(preset, include_cloud=False)
            self.assertFalse(hit["is_first_pack"])
            self.assertEqual(hit["version"], "1.05")
            self.assertEqual(hit["source"], "local_store")


if __name__ == "__main__":
    unittest.main()
