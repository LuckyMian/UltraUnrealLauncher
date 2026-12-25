import ast
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.auto_pack.executor import (
    PackExecutor,
    _build_disk_alert_payload,
    _build_svn_conflict_alert_payload,
    _build_svn_lock_cleanup_alert_payload,
    sanitize_reason as autopack_sanitize_reason,
)
from plugins.auto_pack.models import PipelineConfig, StepId
from plugins.auto_pack.orchestrator import AutoPackOrchestrator
from plugins.remote_bridge.contracts.models import ChannelState, Envelope, SendResult
from plugins.remote_sdk.alerts import MachineAlertReporter
from plugins.remote_sdk.commands.pack import sanitize_reason as sdk_sanitize_reason
from plugins.remote_sdk.event_outbox import CHANNEL, PROD, Outbox
from plugins.remote_sdk.service import SDK

app = QApplication.instance() or QApplication([])
URL = "https://svn.example.com/demo/trunk"
REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_disk_low_result(*, trigger="manual", cancelled=False, multi_disk=False):
    disks = [
        {
            "drive": "E:\\",
            "labels": ["工程目录", "打包输出目录"],
            "probe_path": r"E:\Projects\WH_BYBinJiangYuan\SecretPath",
            "free_bytes": int(113.99 * (1024 ** 3)),
            "total_bytes": int(931.51 * (1024 ** 3)),
            "free_gb": 113.99,
            "total_gb": 931.51,
            "required_gb": 200,
            "ok": False,
        }
    ]
    if multi_disk:
        disks.append(
            {
                "drive": "D:\\",
                "labels": ["本地发布目录"],
                "probe_path": r"D:\Releases\WH",
                "free_bytes": int(50.0 * (1024 ** 3)),
                "total_bytes": int(500.0 * (1024 ** 3)),
                "free_gb": 50.0,
                "total_gb": 500.0,
                "required_gb": 200,
                "ok": False,
            }
        )
    msg = (
        "硬盘剩余空间不足：磁盘 E:\\（工程目录、打包输出目录）剩余 113.99 GB，"
        "低于最低要求 200 GB（还差 86.01 GB）。请清理磁盘空间或调整前置检查阈值后重试"
    )
    return {
        "ok": False,
        "status": "failed",
        "message": msg,
        "interrupted_step": int(StepId.PRE_CHECK),
        "trigger": trigger,
        "unattended": trigger == "remote",
        "cancelled": cancelled,
        "run_id": "40b3684febc14154adc474597a6a0873",
        "project_name": "WH_BYBinJiangYuan",
        "preset_name": "WH_BYBinJiangYuan",
        "preset_id": "54a4891324394106a1abc3a296ee7f0b",
        "pack_mode": "publish",
        "steps": {
            0: {
                "status": "failed",
                "message": msg,
                "result": {
                    "min_free_disk_gb": 200,
                    "failed_checks": [
                        {
                            "check_id": "disk_space",
                            "name": "硬盘剩余空间检查",
                            "ok": False,
                            "status": "failed",
                            "message": msg,
                            "details": {"min_free_disk_gb": 200, "disks": disks},
                        }
                    ],
                },
            }
        },
    }


def _make_disk_probe_error_result(*, empty_disks=False, trigger="manual"):
    if empty_disks:
        disks = []
        msg = "未配置有效的工程目录，无法检查硬盘剩余空间"
    else:
        disks = [
            {
                "drive": "Z:\\",
                "labels": ["工程目录"],
                "probe_path": r"Z:\Missing\Project",
                "ok": False,
                "error": "系统找不到指定的路径",
            }
        ]
        msg = "硬盘剩余空间不足：磁盘 Z:\\（工程目录）无法读取剩余空间：系统找不到指定的路径"
    return {
        "ok": False,
        "status": "failed",
        "message": msg,
        "interrupted_step": int(StepId.PRE_CHECK),
        "trigger": trigger,
        "unattended": trigger == "remote",
        "cancelled": False,
        "run_id": "run_probe_err",
        "project_name": "WH_BYBinJiangYuan",
        "preset_name": "WH_BYBinJiangYuan",
        "preset_id": "preset_1",
        "pack_mode": "local",
        "steps": {
            0: {
                "status": "failed",
                "message": msg,
                "result": {
                    "min_free_disk_gb": 200,
                    "failed_checks": [
                        {
                            "check_id": "disk_space",
                            "ok": False,
                            "status": "failed",
                            "message": msg,
                            "details": {"min_free_disk_gb": 200, "disks": disks},
                        }
                    ],
                },
            }
        },
    }


def _make_svn_conflict_result(*, trigger="manual", status="paused", count=3, sync_stage="post_update"):
    conflicts = [
        {"path": f"E:\\Work\\Content\\Maps\\Map_{i:02d}.umap", "label": "文本冲突"}
        for i in range(count)
    ]
    msg = (
        f"SVN 更新后产生冲突，已中断：项目 WH_BYBinJiangYuan 共 {count} 个冲突文件"
        "（Content/Maps/Map_00.umap 等），请人工解决冲突后继续"
    )
    return {
        "ok": False,
        "status": status,
        "message": msg,
        "interrupted_step": int(StepId.PROJECT_SYNC),
        "trigger": trigger,
        "unattended": trigger == "remote",
        "cancelled": False,
        "run_id": "run_conflict_1",
        "project_name": "WH_BYBinJiangYuan",
        "preset_name": "WH_BYBinJiangYuan",
        "preset_id": "preset_1",
        "pack_mode": "publish",
        "steps": {
            3: {
                "status": status,
                "message": msg,
                "result": {
                    "result": {
                        "sync_stage": sync_stage,
                        "conflict_count": count,
                        "conflicts": conflicts,
                    }
                },
            }
        },
    }


def _make_svn_lock_cleanup_result(
    *,
    trigger="manual",
    error_codes=None,
    blocked_files=None,
    cancelled=False,
):
    codes = ["E155009", "E720005"] if error_codes is None else list(error_codes)
    blocked = ["Content/WH_UI/WBP_TextRoll.uasset"] if blocked_files is None else list(blocked_files)
    msg = (
        "SVN 仓库根目录清理失败，已中断：项目 WH_BYBinJiangYuan（E155009、E720005），"
        "阻塞文件 Content/WH_UI/WBP_TextRoll.uasset（拒绝访问）；已尝试清理残留进程（终止 1 个）并重试 2 次仍失败"
    )
    return {
        "ok": False,
        "status": "failed",
        "message": msg,
        "interrupted_step": int(StepId.PROJECT_SYNC),
        "trigger": trigger,
        "unattended": trigger == "remote",
        "cancelled": cancelled,
        "run_id": "run_lock_1",
        "project_name": "WH_BYBinJiangYuan",
        "preset_name": "WH_BYBinJiangYuan",
        "preset_id": "preset_1",
        "pack_mode": "publish",
        "steps": {
            3: {
                "status": "failed",
                "message": msg,
                "result": {
                    "failure_kind": "svn_lock_cleanup_failed",
                    "error_codes": codes,
                    "blocked_files": blocked,
                    "cleanup_attempts": 2,
                    "access_denied": True,
                    "readonly_cleared": list(blocked[:1]),
                    "process_cleanup": {
                        "attempted": True,
                        "killed_count": 1,
                        "failed_count": 0,
                        "skipped_count": 2,
                    },
                    "original_error_summary": "svn: E155009 / E720005: Content/WH_UI/WBP_TextRoll.uasset 拒绝访问",
                },
            }
        },
    }


class AutoPackAlertsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        context = PluginContext(self.root)
        self.preset = dict(
            id="preset_1",
            name="WH_BYBinJiangYuan",
            project_name="WH_BYBinJiangYuan",
            project_root=str(self.root),
            svn_url=URL,
            local_store_dir=str(self.root / "local"),
            enable_cloud_store=True,
            storage_provider="aliyun_oss",
        )
        self.oss = Mock()
        self.oss.list_presets.return_value = [self.preset]
        context.register_service("oss.publisher", self.oss)
        for key in ("vcs.checker", "engine.discovery", "engine.toolchains"):
            context.register_service(key, Mock())
        self.controller = AutoPackOrchestrator(context)
        self.controller.start = Mock(return_value=True)
        self.executor = PackExecutor(context, self.controller)
        self.transport = Mock()
        self.transport.is_managed_channel.return_value = True
        self.transport.send_envelope.return_value = SendResult(accepted=True, channel_id=CHANNEL, msg_id="m1")
        self.box = Outbox(self.root / "tasks.db")
        self.addCleanup(self.box.db.close)
        self.now = 1000.0
        self.reporter = MachineAlertReporter(
            machine_id=self.box.machine,
            routing_policy="prefer_prod",
            cooldown_sec=300.0,
            clock=lambda: self.now,
            now_iso_fn=lambda: "2026-12-25T12:00:00+08:00",
            hostname_fn=lambda: "BUILD-PC-01",
        )
        self.sdk = SDK(self.transport, self.executor, self.box, alert_reporter=self.reporter)
        self.addCleanup(self.sdk.close)
        self.connect(CHANNEL, ChannelState.CONNECTED)

    def connect(self, channel, state):
        self.transport.subscribe_status.call_args.args[0](SimpleNamespace(channel_id=channel, state=state))
        app.processEvents()

    def start_remote(self, task_id=None, channel=CHANNEL, source="erp-dev"):
        task_id = task_id or uuid4().hex
        data = dict(task_id=task_id, project_id="12", project_name="WH_BYBinJiangYuan", svn_url=URL, publish_online=False)
        env = Envelope(type="command", topic="pack.start", source=source, msg_id=task_id, payload=data)
        env.managed_session = True
        self.transport.subscribe_inbound.call_args.args[0](channel, env)
        app.processEvents()
        return task_id

    def outbox_events(self):
        return [json.loads(p) for p, in self.box.db.execute("SELECT payload FROM events ORDER BY rowid")]

    def sent_alerts(self):
        return [
            (c.args[0], c.args[1])
            for c in self.transport.send_envelope.call_args_list
            if isinstance(c.args[1], dict) and c.args[1].get("topic") == "machine.alert"
        ]

    # ---------- 脱敏与截断 ----------
    def test_sanitize_reason_redaction_and_truncation(self):
        raw = (
            "拉取 https://user:pwd@svn.internal.local/repo 失败\n"
            "token=abcd123456\n"
            r"路径 C:\Users\Administrator\secret\file.txt" + "\n"
            "Traceback (most recent call last):\n  File 'a.py', line 1\nRuntimeError: boom"
        )
        for fn in (autopack_sanitize_reason, sdk_sanitize_reason):
            cleaned = fn(raw)
            self.assertNotIn("https://", cleaned)
            self.assertNotIn("abcd123456", cleaned)
            self.assertNotIn("Administrator", cleaned)
            self.assertNotIn("Traceback", cleaned)
            self.assertNotIn("\n", cleaned)
            self.assertIn("<URL>", cleaned)
            self.assertIn("***", cleaned)

            long_text = "硬盘不足：" + "测" * 300
            truncated = fn(long_text)
            self.assertLessEqual(len(truncated), 240)
            self.assertTrue(truncated.endswith("…"))

            # 放行盘符、相对路径、错误码与中文标点
            allowed = "磁盘 E:\\（工程目录）剩余 113.99 GB；E155009 / Content/A.uasset"
            self.assertEqual(fn(allowed), allowed)

    # ---------- 场景 A：远程派单真实 reason 透传 & 不发 machine.alert ----------
    def test_remote_disk_low_passes_real_reason_and_no_machine_alert(self):
        self.start_remote()
        self.controller.completed.emit(_make_disk_low_result(trigger="remote"))
        app.processEvents()
        events = self.outbox_events()
        self.assertEqual([e["event"] for e in events], ["estimate", "failed"])
        self.assertIn("E:\\", events[-1]["reason"])
        self.assertIn("113.99 GB", events[-1]["reason"])
        self.assertEqual(self.sent_alerts(), [])

    def test_remote_svn_conflict_passes_real_reason_as_interrupted(self):
        self.start_remote()
        self.controller.paused = True
        self.controller.completed.emit(_make_svn_conflict_result(trigger="remote", status="paused"))
        app.processEvents()
        events = self.outbox_events()
        self.assertEqual([e["event"] for e in events], ["estimate", "interrupted"])
        self.assertIn("共 3 个冲突文件", events[-1]["reason"])
        self.assertEqual(self.sent_alerts(), [])

    def test_remote_svn_lock_cleanup_failed_passes_real_reason(self):
        self.start_remote()
        self.controller.completed.emit(_make_svn_lock_cleanup_result(trigger="remote"))
        app.processEvents()
        events = self.outbox_events()
        self.assertEqual([e["event"] for e in events], ["estimate", "failed"])
        self.assertIn("E155009", events[-1]["reason"])
        self.assertIn("WBP_TextRoll.uasset", events[-1]["reason"])
        self.assertEqual(self.sent_alerts(), [])

    def test_orchestrator_paused_cancel_fills_fields_and_no_alert(self):
        self.start_remote()
        self.controller._last_config = PipelineConfig(unattended=True, preset_id="preset_1")
        self.controller._last_preset = dict(self.preset)
        self.controller.paused = True
        self.controller._paused_step = int(StepId.PROJECT_SYNC)
        captured = []
        self.controller.completed.connect(captured.append)

        self.controller.cancel()
        app.processEvents()

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["interrupted_step"], int(StepId.PROJECT_SYNC))
        self.assertEqual(captured[0]["trigger"], "remote")
        self.assertTrue(captured[0]["unattended"])
        self.assertTrue(captured[0]["cancelled"])
        events = self.outbox_events()
        self.assertEqual(events[-1]["event"], "failed")
        self.assertEqual(events[-1]["reason"], "任务已取消")
        self.assertEqual(self.sent_alerts(), [])

    # ---------- 场景 B：本地手动 4 类主动告警 ----------
    def test_manual_disk_space_low_alert_and_redacted_disk_path(self):
        self.controller.completed.emit(_make_disk_low_result(trigger="manual", multi_disk=True))
        app.processEvents()
        alerts = self.sent_alerts()
        self.assertEqual(len(alerts), 1)
        ch, env = alerts[0]
        self.assertEqual(ch, CHANNEL)
        self.assertEqual(env["protocol"], "uul.ws/1.0")
        self.assertEqual(env["type"], "event")
        self.assertEqual(env["topic"], "machine.alert")
        self.assertEqual(env["source"], "uul")
        self.assertEqual(env["correlation_id"], "")
        self.assertRegex(env["msg_id"], r"^[0-9a-f]{32}$")
        p = env["payload"]
        self.assertEqual(p["schema_version"], 1)
        self.assertEqual(p["alert_type"], "disk_space_low")
        self.assertEqual(p["severity"], "error")
        self.assertEqual(p["trigger"], "manual")
        self.assertEqual(p["machine_id"], self.box.machine)
        self.assertEqual(p["hostname"], "BUILD-PC-01")
        self.assertEqual(p["step_id"], 0)
        self.assertEqual(p["min_free_gb"], 200)
        self.assertEqual(len(p["disks"]), 2)
        self.assertEqual(p["disks"][0]["drive"], "E:\\")
        self.assertEqual(p["disks"][0]["disk_path"], "E:\\")
        self.assertNotIn("SecretPath", json.dumps(p, ensure_ascii=False))
        # 不进 Outbox
        self.assertEqual(self.outbox_events(), [])

    def test_manual_disk_probe_error_both_oserror_and_empty_disks(self):
        self.controller.completed.emit(_make_disk_probe_error_result(empty_disks=False))
        app.processEvents()
        self.controller.completed.emit(_make_disk_probe_error_result(empty_disks=True))
        app.processEvents()
        alerts = self.sent_alerts()
        self.assertEqual(len(alerts), 2)
        p1 = alerts[0][1]["payload"]
        self.assertEqual(p1["alert_type"], "disk_probe_error")
        self.assertIsNone(p1["disks"][0]["free_gb"])
        self.assertEqual(p1["disks"][0]["disk_path"], "Z:\\")
        self.assertIn("系统找不到指定的路径", p1["disks"][0]["error"])
        p2 = alerts[1][1]["payload"]
        self.assertEqual(p2["alert_type"], "disk_probe_error")
        self.assertEqual(p2["disks"], [])

    def test_manual_svn_conflict_alert_truncation_and_rel_path(self):
        self.controller.paused = True
        self.controller.completed.emit(_make_svn_conflict_result(trigger="manual", status="paused", count=13, sync_stage="pre_update_check"))
        app.processEvents()
        alerts = self.sent_alerts()
        self.assertEqual(len(alerts), 1)
        p = alerts[0][1]["payload"]
        self.assertEqual(p["alert_type"], "svn_conflict")
        self.assertEqual(p["severity"], "warning")
        self.assertEqual(p["sync_stage"], "pre_update_check")
        self.assertEqual(p["conflict_count"], 13)
        self.assertEqual(len(p["conflict_files"]), 10)
        self.assertTrue(p["conflict_truncated"])
        for item in p["conflict_files"]:
            self.assertFalse(item["path"].startswith("E:"))
            self.assertNotIn("\\", item["path"])
            self.assertLessEqual(len(item["path"]), 80)

    def test_manual_svn_lock_cleanup_failed_alert_and_timeout_fallback(self):
        self.controller.completed.emit(_make_svn_lock_cleanup_result(trigger="manual"))
        app.processEvents()
        # 变更错误码/阻塞文件（模拟超时无码场景）立即放行
        self.controller.completed.emit(
            _make_svn_lock_cleanup_result(trigger="manual", error_codes=[], blocked_files=[])
        )
        app.processEvents()
        alerts = self.sent_alerts()
        self.assertEqual(len(alerts), 2)
        p1 = alerts[0][1]["payload"]
        self.assertEqual(p1["alert_type"], "svn_lock_cleanup_failed")
        self.assertEqual(p1["error_codes"], ["E155009", "E720005"])
        self.assertEqual(p1["blocked_files"], ["Content/WH_UI/WBP_TextRoll.uasset"])
        self.assertTrue(p1["access_denied"])
        self.assertEqual(p1["cleanup_attempts"], 2)
        self.assertEqual(p1["process_cleanup"]["killed_count"], 1)

        p2 = alerts[1][1]["payload"]
        self.assertEqual(p2["error_codes"], [])
        self.assertEqual(p2["blocked_files"], [])

    # ---------- 防双发、诊断/取消免打扰与关闭解绑 ----------
    def test_diagnostic_and_cancelled_never_emit_alert(self):
        self.controller.completed.emit(_make_disk_low_result(trigger="diagnostic"))
        self.controller.completed.emit(_make_disk_low_result(trigger="manual", cancelled=True))
        self.controller.completed.emit(_make_svn_lock_cleanup_result(trigger="manual", cancelled=True))
        app.processEvents()
        self.assertEqual(self.sent_alerts(), [])

    def test_dual_dedup_gate_blocks_when_remote_task_active_or_closed(self):
        self.start_remote()
        # 即使手动伪造 machine_alert 信号，远程任务进行中必须拦截
        payload = _build_disk_alert_payload(_make_disk_low_result(trigger="manual"), status="failed", reason="空间不足")
        self.executor.machine_alert.emit(payload)
        app.processEvents()
        self.assertEqual(self.sent_alerts(), [])

        # 关闭 SDK 后不再接收信号
        self.sdk.pack.task = None
        self.sdk.close()
        self.executor.machine_alert.emit(payload)
        app.processEvents()
        self.assertEqual(self.sent_alerts(), [])

    # ---------- 双通道选路策略 ----------
    def test_routing_policies(self):
        self.connect(PROD, ChannelState.CONNECTED)
        payload = _build_disk_alert_payload(_make_disk_low_result(trigger="manual"), status="failed", reason="空间不足")

        # 默认 prefer_prod：双连仅发 PROD
        self.executor.machine_alert.emit(payload)
        app.processEvents()
        self.assertEqual([ch for ch, _ in self.sent_alerts()], [PROD])

        # all_connected：双推
        self.reporter.routing_policy = "all_connected"
        self.now += 400.0
        self.executor.machine_alert.emit(payload)
        app.processEvents()
        self.assertEqual([ch for ch, _ in self.sent_alerts()][1:], [PROD, CHANNEL])

        # dev_only
        self.reporter.routing_policy = "dev_only"
        self.now += 400.0
        self.executor.machine_alert.emit(payload)
        app.processEvents()
        self.assertEqual(self.sent_alerts()[-1][0], CHANNEL)

        # prod_only 但 PROD 断开时不发送
        self.reporter.routing_policy = "prod_only"
        self.connect(PROD, ChannelState.DISCONNECTED)
        self.now += 400.0
        before = len(self.sent_alerts())
        self.executor.machine_alert.emit(payload)
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), before)

    # ---------- 300s 内存冷却 & 指纹变更立即放行 ----------
    def test_cooldown_and_fingerprint_change(self):
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), 1)

        # 299s 内同指纹抑制
        self.now += 299.0
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), 1)

        # 变更盘符（指纹变更）立即放行
        self.controller.completed.emit(_make_disk_low_result(trigger="manual", multi_disk=True))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), 2)

        # 超过 300s 后同指纹再次放行
        self.now += 301.0
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), 3)

    # ---------- 断线 / SendResult(accepted=False) / 异常静默降级且不写冷却 ----------
    def test_offline_no_backfill_and_rejected_or_exception_no_cooldown(self):
        # 断线静默跳过，重连不补报
        self.connect(CHANNEL, ChannelState.DISCONNECTED)
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(self.sent_alerts(), [])
        self.connect(CHANNEL, ChannelState.CONNECTED)
        self.assertEqual(self.sent_alerts(), [])

        # SendResult(accepted=False)：静默降级且不写冷却
        self.transport.send_envelope.return_value = SendResult(
            accepted=False, channel_id=CHANNEL, error_code="QUEUE_FULL", error_message="busy"
        )
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), 1)

        # 恢复 accepted=True 后同一时刻立即放行（证明未被写入冷却）
        self.transport.send_envelope.return_value = SendResult(accepted=True, channel_id=CHANNEL, msg_id="ok")
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), 2)

        # 发送抛 RuntimeError：静默降级且不写冷却
        self.now += 400.0
        self.transport.send_envelope.side_effect = RuntimeError("socket closed")
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        # 重新上线并恢复发送，同一时刻仍可发送
        self.transport.send_envelope.side_effect = None
        self.transport.send_envelope.return_value = SendResult(accepted=True, channel_id=CHANNEL, msg_id="ok2")
        self.connect(CHANNEL, ChannelState.CONNECTED)
        before = len(self.sent_alerts())
        self.controller.completed.emit(_make_disk_low_result(trigger="manual"))
        app.processEvents()
        self.assertEqual(len(self.sent_alerts()), before + 1)

    # ---------- 静态零跨插件硬导入检查 ----------
    def test_zero_cross_plugin_hard_imports(self):
        def collect_plugin_imports(plugin_dir: Path) -> set[str]:
            imported: set[str] = set()
            for py_file in plugin_dir.rglob("*.py"):
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name.startswith("plugins."):
                                imported.add(alias.name.split(".")[1])
                    elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("plugins."):
                        imported.add(node.module.split(".")[1])
            return imported

        auto_pack_imports = collect_plugin_imports(REPO_ROOT / "plugins" / "auto_pack")
        remote_sdk_imports = collect_plugin_imports(REPO_ROOT / "plugins" / "remote_sdk")
        self.assertEqual(auto_pack_imports - {"auto_pack"}, set())
        self.assertEqual(remote_sdk_imports - {"remote_sdk"}, set())


if __name__ == "__main__":
    unittest.main()
