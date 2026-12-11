"""AutoPack 8+1 步纯函数决策测试。"""
from __future__ import annotations

from collections import namedtuple
import tempfile
import unittest
from pathlib import Path

from plugins.auto_pack.decision import (
    decide_cook,
    decide_editor_build,
    decide_environment,
    decide_fallback_pack_strategy,
    decide_pack_strategy,
    decide_pre_check,
    decide_pre_publish,
    decide_project_sync,
    decide_publish,
    decide_runtime_build,
    decide_slim,
    validate_pipeline_steps,
)
from plugins.auto_pack.models import (
    DEFAULT_MIN_FREE_DISK_GB,
    DEFAULT_SLIM_MODE,
    NodeStatus,
    PackMode,
    SlimMode,
    StepId,
    default_enabled_steps,
    normalize_enabled_steps,
)
from plugins.auto_pack.pre_check import BYTES_PER_GB, PreCheckItem, check_disk_space, run_pre_checks

_DiskUsage = namedtuple("_DiskUsage", ("total", "used", "free"))


class AutoPackDecisionTests(unittest.TestCase):
    def test_environment_manual_engine_and_msvc(self):
        result = decide_environment(
            {"engine_dir": "C:/UE", "msvc_version": "14.38"},
            {"engine": {"version": "5.4.0"}, "has_uproject": True, "engine_association": "5.4"},
            toolchains=[{"version": "14.38.33130", "family": "14.38"}],
        )
        self.assertTrue(result.ok)
        self.assertIn("MSVC", result.reason)
        bad = decide_environment({"engine_dir": "C:/UE", "msvc_version": "14.29"}, {"engine": {"version": "5.4.0"}, "has_uproject": True}, toolchains=[])
        self.assertFalse(bad.ok)

    def test_environment_empty_project_requires_engine(self):
        result = decide_environment({}, {"has_uproject": False, "requires_compiler": True}, engines=[])
        self.assertFalse(result.ok)
        self.assertIn("没有可用", result.reason)

    def test_project_sync_initial_slim_and_svn_branches(self):
        self.assertEqual(decide_project_sync({"root_exists": False, "svn_url": "svn://game"}).action, "slim_restore")
        missing = decide_project_sync({"root_exists": False})
        self.assertFalse(missing.ok)
        self.assertEqual(missing.action, "missing_svn_url")
        self.assertEqual(decide_project_sync({"root_exists": True, "has_svn": True, "has_uproject": False}).action, "revert_and_update")
        paused = decide_project_sync({"root_exists": True, "has_svn": True, "has_uproject": True, "local_changes": ["a.cpp"]})
        self.assertEqual(paused.status, NodeStatus.PAUSED)
        self.assertEqual(decide_project_sync({"root_exists": True, "has_svn": True, "has_uproject": True}).action, "ready")

        # 开启「项目仓库仅拉取不提交」时，有本地改动且有远端更新直接 update，无远端更新直接 ready，但冲突仍暂停
        pull_update = decide_project_sync(
            {"root_exists": True, "has_svn": True, "has_uproject": True, "local_changes": ["a.cpp"], "remote_updates": ["b.cpp"]},
            pull_only=True,
        )
        self.assertTrue(pull_update.ok)
        self.assertEqual(pull_update.action, "update")
        pull_ready = decide_project_sync(
            {"root_exists": True, "has_svn": True, "has_uproject": True, "local_changes": ["a.cpp"], "remote_updates": []},
            pull_only=True,
        )
        self.assertTrue(pull_ready.ok)
        self.assertEqual(pull_ready.action, "ready")
        self.assertEqual(pull_ready.status, NodeStatus.SUCCESS)
        pull_conflict = decide_project_sync(
            {"root_exists": True, "has_svn": True, "has_uproject": True, "local_changes": ["a.cpp"], "conflicts": ["c.cpp"]},
            pull_only=True,
        )
        self.assertFalse(pull_conflict.ok)
        self.assertEqual(pull_conflict.status, NodeStatus.PAUSED)

    def test_editor_build_blueprint_and_forced_rebuild_branches(self):
        self.assertEqual(decide_editor_build({}).action, "skip")
        build = decide_editor_build({"editor_targets": ["GameEditor"], "receipt_exists": False, "modules_valid": False, "source_newer": True})
        self.assertEqual(build.action, "build_editor")
        # 即使二进制已就绪，自动打包也强制重新编译
        ready_forced = decide_editor_build({"editor_targets": ["GameEditor"], "receipt_exists": True, "modules_valid": True, "build_id_match": True, "source_newer": False})
        self.assertEqual(ready_forced.action, "build_editor")
        self.assertTrue(ready_forced.details.get("forced"))

    def test_runtime_build_always_forced_branches(self):
        # 无论 runtime_ready 是否为 True，自动打包均强制重新构建运行时
        ready_with_cooked = decide_runtime_build({"runtime_ready": True}, did_build_editor=False, cooked_exists=True)
        self.assertEqual(ready_with_cooked.action, "stage_skip_cook")
        self.assertFalse(ready_with_cooked.details["full_cook_done_in_stage"])
        self.assertTrue(ready_with_cooked.details.get("forced"))

        missing_with_cooked = decide_runtime_build({"runtime_ready": False}, cooked_exists=True)
        self.assertEqual(missing_with_cooked.action, "stage_skip_cook")

        no_cooked = decide_runtime_build({"runtime_ready": True}, did_build_editor=False, cooked_exists=False)
        self.assertEqual(no_cooked.action, "stage_with_cook")
        self.assertTrue(no_cooked.details["full_cook_done_in_stage"])

    def test_cook_full_incremental_and_stage_skip(self):
        skipped = decide_cook({}, {}, full_cook_done_in_stage=True)
        self.assertEqual(skipped.action, "skip")
        full = decide_cook({"cooked_target_exists": False, "has_metadata": False, "manifest_exists": False}, {})
        self.assertEqual(full.action, "full_cook")
        incremental = decide_cook({"cooked_target_exists": True, "has_metadata": True, "manifest_exists": True, "manifest_valid": True, "manifest": {"mode": "io", "split_size_mb": 256, "io_response_version": 2}}, {"pack_mode": "io", "split_pak_size_mb": 256})
        self.assertEqual(incremental.action, "incremental_cook")
        mismatch = decide_cook({"cooked_target_exists": True, "has_metadata": True, "manifest_exists": True, "manifest_valid": True, "manifest": {"mode": "pak", "split_size_mb": 256}}, {"pack_mode": "io", "split_pak_size_mb": 256})
        self.assertEqual(mismatch.action, "full_cook")

    def _baseline(self):
        return {"manifest_exists": True, "manifest_valid": True, "manifest": {"mode": "io", "split_size_mb": 256, "io_response_version": 2}}

    def test_pack_full_patch_compact_and_no_changes(self):
        full = decide_pack_strategy({"manifest_exists": False}, {})
        self.assertEqual(full.action, "full")
        no_change = decide_pack_strategy(self._baseline(), {"no_changes": True})
        self.assertEqual(no_change.status, NodeStatus.PAUSED)
        compact = decide_pack_strategy(self._baseline(), {"bloat_stats": {"compact_recommended": True}})
        self.assertEqual(compact.action, "compact")
        deleted = decide_pack_strategy(self._baseline(), {"deleted_count": 1})
        self.assertEqual(deleted.action, "compact")
        patch = decide_pack_strategy(self._baseline(), {"added_count": 1, "modified_count": 1})
        self.assertEqual(patch.action, "patch")

    def test_parallel_pre_publish_and_publish_decisions(self):
        local_check = decide_pre_publish("local")
        local_pub = decide_publish("local")
        self.assertEqual(local_check.status, NodeStatus.SKIPPED)
        self.assertEqual(local_pub.status, NodeStatus.SKIPPED)

        publish_check = decide_pre_publish("publish")
        publish_action = decide_publish("publish")
        # 发布前检查暂未开发，跳过且不阻塞并行发布
        self.assertTrue(publish_check.ok)
        self.assertEqual(publish_check.status, NodeStatus.SKIPPED)
        self.assertIn("暂未开发", publish_check.reason)
        # 发布动作处于激活执行态
        self.assertTrue(publish_action.ok)
        self.assertEqual(publish_action.action, "publish")
        self.assertEqual(publish_action.status, NodeStatus.RUNNING)

    def test_pre_check_disk_space_default_200gb_and_custom_threshold(self):
        self.assertEqual(DEFAULT_MIN_FREE_DISK_GB, 200)
        preset = {"project_root": "F:/Projects/Demo", "release_dir": "F:/Projects/Demo/Release"}

        # 低于默认 200 GB -> 失败中断
        low = decide_pre_check(
            preset,
            disk_usage_fn=lambda _p: _DiskUsage(500 * BYTES_PER_GB, 350 * BYTES_PER_GB, 150 * BYTES_PER_GB),
        )
        self.assertFalse(low.ok)
        self.assertEqual(low.status, NodeStatus.FAILED)
        self.assertIn("硬盘剩余空间不足", low.reason)
        self.assertIn("200 GB", low.reason)
        self.assertEqual(len(low.details["checks"][0]["details"]["disks"]), 1)

        # 刚好满足 200 GB -> 通过
        exact = decide_pre_check(
            preset,
            disk_usage_fn=lambda _p: _DiskUsage(500 * BYTES_PER_GB, 300 * BYTES_PER_GB, 200 * BYTES_PER_GB),
        )
        self.assertTrue(exact.ok)
        self.assertEqual(exact.status, NodeStatus.SUCCESS)

        # 自定义阈值为 100 GB 时，150 GB 通过；调高到 300 GB 时失败
        custom_ok = run_pre_checks(
            preset,
            min_free_disk_gb=100,
            disk_usage_fn=lambda _p: _DiskUsage(500 * BYTES_PER_GB, 350 * BYTES_PER_GB, 150 * BYTES_PER_GB),
        )
        self.assertTrue(custom_ok.ok)
        custom_fail = run_pre_checks(
            preset,
            min_free_disk_gb=300,
            disk_usage_fn=lambda _p: _DiskUsage(500 * BYTES_PER_GB, 250 * BYTES_PER_GB, 250 * BYTES_PER_GB),
        )
        self.assertFalse(custom_fail.ok)
        self.assertIn("300 GB", custom_fail.reason)

        # 阈值为 0 表示跳过检查
        skipped = run_pre_checks(preset, min_free_disk_gb=0)
        self.assertTrue(skipped.ok)
        self.assertEqual(skipped.status, NodeStatus.SKIPPED)

    def test_pre_check_disk_space_multiple_drives_and_errors(self):
        preset = {
            "project_root": "F:/Projects/Demo",
            "local_store_dir": "D:/LocalPatch",
            "enable_local_store": True,
        }

        def fake_usage(path):
            text = str(path).upper()
            if text.startswith("D:"):
                return _DiskUsage(500 * BYTES_PER_GB, 450 * BYTES_PER_GB, 50 * BYTES_PER_GB)
            return _DiskUsage(1000 * BYTES_PER_GB, 500 * BYTES_PER_GB, 500 * BYTES_PER_GB)

        # 本地模式不检查 local_store_dir -> 仅检 F: 通过
        local_res = check_disk_space(preset, min_free_gb=200, pack_mode=PackMode.LOCAL, disk_usage_fn=fake_usage)
        self.assertTrue(local_res.ok)
        self.assertEqual(len(local_res.details["disks"]), 1)

        # 发布模式同时检查 F: 和 D: -> D: 空间不足报错
        pub_res = check_disk_space(preset, min_free_gb=200, pack_mode=PackMode.PUBLISH, disk_usage_fn=fake_usage)
        self.assertFalse(pub_res.ok)
        self.assertIn("D:\\", pub_res.message)

        # 未配置工程目录 -> 失败
        missing_root = check_disk_space({}, min_free_gb=200)
        self.assertFalse(missing_root.ok)
        self.assertIn("未配置有效的工程目录", missing_root.message)

        # 无法读取磁盘 -> 失败
        def broken_usage(_path):
            raise FileNotFoundError("drive not found")

        unreadable = check_disk_space({"project_root": "Z:/NoSuch"}, min_free_gb=200, disk_usage_fn=broken_usage)
        self.assertFalse(unreadable.ok)
        self.assertIn("无法读取剩余空间", unreadable.message)

        # 不存在的子目录会向上定位已存在父目录
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "not_created_yet" / "sub"
            probed: list[str] = []

            def record_usage(path):
                probed.append(str(path))
                return _DiskUsage(500 * BYTES_PER_GB, 100 * BYTES_PER_GB, 400 * BYTES_PER_GB)

            ok = check_disk_space({"project_root": str(nested)}, min_free_gb=200, disk_usage_fn=record_usage)
            self.assertTrue(ok.ok)
            self.assertEqual(Path(probed[0]).resolve(), Path(tmp).resolve())

        # 支持扩展自定义前置检查项
        extra_failed = run_pre_checks(
            {"project_root": "F:/Projects/Demo"},
            min_free_disk_gb=0,
            extra_checks=[
                lambda _p, _s: PreCheckItem("custom", "自定义检查", False, NodeStatus.FAILED, "自定义前置检查失败"),
            ],
        )
        self.assertFalse(extra_failed.ok)
        self.assertIn("自定义前置检查失败", extra_failed.reason)

    def test_decide_publish_respects_oss_storage_targets(self):
        # 本地 + 云端都未勾选 -> 跳过上传
        neither = decide_publish("publish", {"enable_local_store": False, "enable_cloud_store": False})
        self.assertTrue(neither.ok)
        self.assertEqual(neither.action, "skip")
        self.assertEqual(neither.status, NodeStatus.SKIPPED)

        # 仅云端 -> 发布
        cloud_only = decide_publish("publish", {"enable_local_store": False, "enable_cloud_store": True})
        self.assertEqual(cloud_only.action, "publish")
        self.assertIn("云端存储", cloud_only.reason)

        # 仅本地 -> 发布
        local_only = decide_publish("publish", {"enable_local_store": True, "enable_cloud_store": False})
        self.assertEqual(local_only.action, "publish")
        self.assertIn("本地存储", local_only.reason)

        # 两者都勾选 -> 发布
        both = decide_publish("publish", {"enable_local_store": True, "enable_cloud_store": True})
        self.assertEqual(both.action, "publish")
        self.assertIn("本地存储 + 云端存储", both.reason)

    def test_fallback_pack_strategy_when_preview_skipped(self):
        no_manifest = decide_fallback_pack_strategy({"manifest_exists": False}, {"pack_strategy": "patch"})
        self.assertEqual(no_manifest.action, "full")

        compatible = decide_fallback_pack_strategy(self._baseline(), {"pack_mode": "io", "split_pak_size_mb": 256, "pack_strategy": "compact"})
        self.assertEqual(compatible.action, "compact")

    def test_validate_pipeline_steps_dependencies(self):
        ready_state = {
            "root_exists": True,
            "dir_empty": False,
            "has_uproject": True,
            "editor": {"editor_targets": ["DemoEditor"], "receipt_exists": True, "modules_valid": True},
            "runtime": {"runtime_ready": True},
            "cooked": {"target_exists": True},
            "manifest_exists": True,
            "manifest_valid": True,
        }
        preset = {"enable_local_store": True, "enable_cloud_store": False, "local_store_dir": "D:/LocalStore"}

        # 全部勾选 -> 通过
        all_on = validate_pipeline_steps(default_enabled_steps(), preset, ready_state)
        self.assertTrue(all_on.ok)

        # 全部不勾选 -> 阻断
        all_off = validate_pipeline_steps({s: False for s in StepId}, preset, ready_state)
        self.assertTrue(all_off.has_blocking)

        # 未勾步骤 3 且本地无工程，却勾选步骤 4 -> 阻断
        steps = default_enabled_steps()
        steps[StepId.PROJECT_SYNC] = False
        no_proj = validate_pipeline_steps(steps, preset, {**ready_state, "has_uproject": False})
        self.assertTrue(no_proj.has_blocking)
        self.assertTrue(any("3. 项目同步" in msg for msg in no_proj.blocking))

        # 未勾步骤 4 且 Editor 二进制缺失，却勾了步骤 6 -> 警告
        steps = default_enabled_steps()
        steps[StepId.EDITOR_BUILD] = False
        bad_editor = validate_pipeline_steps(
            steps,
            preset,
            {**ready_state, "editor": {"editor_targets": ["DemoEditor"], "receipt_exists": False, "modules_valid": False}},
        )
        self.assertFalse(bad_editor.has_blocking)
        self.assertTrue(bad_editor.has_warnings)

        # 同时未勾步骤 5 与 6 且无 Cooked 目录，却勾了步骤 7/8 -> 阻断
        steps = default_enabled_steps()
        steps[StepId.RUNTIME_BUILD] = False
        steps[StepId.COOK] = False
        no_cooked = validate_pipeline_steps(steps, preset, {**ready_state, "cooked": {"target_exists": False}})
        self.assertTrue(no_cooked.has_blocking)

        # 未勾步骤 7 但勾了步骤 8 -> 警告
        steps = default_enabled_steps()
        steps[StepId.PREVIEW] = False
        no_preview = validate_pipeline_steps(steps, preset, ready_state)
        self.assertFalse(no_preview.has_blocking)
        self.assertTrue(no_preview.has_warnings)

        # 未勾步骤 8 但勾了步骤 9b，且 Release 无有效 PakManifest -> 阻断
        steps = default_enabled_steps()
        steps[StepId.PACK] = False
        no_manifest = validate_pipeline_steps(steps, preset, {**ready_state, "manifest_exists": False, "manifest_valid": False})
        self.assertTrue(no_manifest.has_blocking)

        # 未勾步骤 8 但勾了步骤 9b，且 Release 已有有效 PakManifest -> 通过
        has_manifest = validate_pipeline_steps(steps, preset, ready_state)
        self.assertTrue(has_manifest.ok)

        # 未勾步骤 8 但勾了步骤 10，且 OSS 预设本地/云端均未勾 -> 通过（将自动跳过上传）
        no_targets = validate_pipeline_steps(
            steps,
            {"enable_local_store": False, "enable_cloud_store": False},
            {**ready_state, "manifest_exists": False, "manifest_valid": False},
        )
        self.assertTrue(no_targets.ok)

        # 步骤 11 瘦身校验
        steps_slim = default_enabled_steps()
        steps_slim[StepId.SLIM] = True
        # SAVED_ONLY 无需 SVN -> 直接通过
        self.assertTrue(
            validate_pipeline_steps(steps_slim, preset, {**ready_state, "has_svn": False}, slim_mode=SlimMode.SAVED_ONLY).ok
        )
        # REMOVE_ALL 无 SVN 地址且无 .svn -> 阻断
        remove_all_bad = validate_pipeline_steps(
            steps_slim,
            preset,
            {**ready_state, "has_svn": False, "svn_url": ""},
            slim_mode=SlimMode.REMOVE_ALL,
        )
        self.assertTrue(remove_all_bad.has_blocking)
        # REMOVE_ALL 有 SVN 地址 -> 通过
        remove_all_ok = validate_pipeline_steps(
            steps_slim,
            {**preset, "svn_url": "https://svn.example/repo"},
            {**ready_state, "has_svn": False},
            slim_mode=SlimMode.REMOVE_ALL,
        )
        self.assertTrue(remove_all_ok.ok)
        # KEEP_SVN_ONLY 未勾步骤 3 且本地无 .svn -> 阻断
        steps_slim_no_sync = dict(steps_slim)
        steps_slim_no_sync[StepId.PROJECT_SYNC] = False
        keep_svn_bad = validate_pipeline_steps(
            steps_slim_no_sync,
            preset,
            {**ready_state, "has_svn": False},
            slim_mode=SlimMode.KEEP_SVN_ONLY,
        )
        self.assertTrue(keep_svn_bad.has_blocking)
        # 勾选打包 + 清理 Release 的瘦身但未勾步骤 10 发布 -> 警告
        steps_slim_no_pub = dict(steps_slim)
        steps_slim_no_pub[StepId.PUBLISH] = False
        warn_res = validate_pipeline_steps(
            steps_slim_no_pub,
            {**preset, "svn_url": "https://svn.example/repo"},
            {**ready_state, "has_svn": True},
            slim_mode=SlimMode.KEEP_SVN_ONLY,
        )
        self.assertFalse(warn_res.has_blocking)
        self.assertTrue(warn_res.has_warnings)

    def test_decide_slim_modes_and_legacy_step_normalization(self):
        self.assertEqual(DEFAULT_SLIM_MODE, SlimMode.KEEP_SVN_ONLY)
        defaults = default_enabled_steps()
        self.assertFalse(defaults[StepId.SLIM])
        self.assertTrue(all(defaults[s] for s in StepId if s != StepId.SLIM))

        # 兼容旧 9a/9b 键名
        legacy_norm = normalize_enabled_steps({"9a": False, "9b": False})
        self.assertFalse(legacy_norm[StepId.PRE_PUBLISH])
        self.assertFalse(legacy_norm[StepId.PUBLISH])
        self.assertFalse(legacy_norm[StepId.SLIM])

        d_saved = decide_slim(SlimMode.SAVED_ONLY)
        self.assertTrue(d_saved.ok)
        self.assertEqual(d_saved.details["categories"], ["saved"])
        self.assertTrue(d_saved.details["preserve_pak_manifest"])

        d_svn = decide_slim(SlimMode.KEEP_SVN_ONLY)
        self.assertTrue(d_svn.ok)
        self.assertEqual(d_svn.details["categories"], ["saved", "release", "project_content"])
        self.assertFalse(d_svn.details["preserve_pak_manifest"])

        d_all = decide_slim(SlimMode.REMOVE_ALL, {"svn_url": "https://svn.example/repo"}, {"has_svn": False})
        self.assertTrue(d_all.ok)
        self.assertEqual(d_all.details["categories"], ["saved", "release", "project_content", "svn_meta"])
        self.assertFalse(d_all.details["preserve_pak_manifest"])

        d_all_fail = decide_slim(SlimMode.REMOVE_ALL, {}, {"has_svn": False, "svn_url": ""})
        self.assertFalse(d_all_fail.ok)
        self.assertEqual(d_all_fail.status, NodeStatus.FAILED)


if __name__ == "__main__":
    unittest.main()
