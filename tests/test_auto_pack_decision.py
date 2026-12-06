"""AutoPack 8+1 步纯函数决策测试。"""
from __future__ import annotations

import unittest

from plugins.auto_pack.decision import (
    decide_cook,
    decide_editor_build,
    decide_environment,
    decide_pack_strategy,
    decide_pre_publish,
    decide_project_sync,
    decide_runtime_build,
)
from plugins.auto_pack.models import NodeStatus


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

    def test_editor_build_blueprint_and_binary_branches(self):
        self.assertEqual(decide_editor_build({}).action, "skip")
        build = decide_editor_build({"editor_targets": ["GameEditor"], "receipt_exists": False, "modules_valid": False, "source_newer": True})
        self.assertEqual(build.action, "build_editor")
        ready = decide_editor_build({"editor_targets": ["GameEditor"], "receipt_exists": True, "modules_valid": True, "build_id_match": True, "source_newer": False})
        self.assertEqual(ready.action, "skip")

    def test_runtime_build_branches(self):
        self.assertEqual(decide_runtime_build({"runtime_ready": True}, cooked_exists=True).action, "skip")
        self.assertEqual(decide_runtime_build({"runtime_ready": False}, cooked_exists=True).action, "stage_skip_cook")
        full = decide_runtime_build({"runtime_ready": False}, cooked_exists=False)
        self.assertTrue(full.details["full_cook_done_in_stage"])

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

    def test_publish_gate_is_safe(self):
        local = decide_pre_publish("local")
        self.assertEqual(local.status, NodeStatus.SKIPPED)
        publish = decide_pre_publish("publish")
        self.assertEqual(publish.status, NodeStatus.PAUSED)
        self.assertIn("未直接推送", publish.reason)


if __name__ == "__main__":
    unittest.main()
