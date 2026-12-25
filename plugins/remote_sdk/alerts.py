"""本地手动自动打包主动告警上报器（uul.ws/1.0 event / machine.alert）。"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
import hashlib
import logging
import socket
import time
from typing import Any
from uuid import uuid4

from .commands.pack import sanitize_reason
from .event_outbox import CHANNEL, PROD

_LOG = logging.getLogger(__name__)

PROTOCOL = "uul.ws/1.0"
TOPIC = "machine.alert"
SUPPORTED_ALERT_TYPES = frozenset(
    {
        "disk_space_low",
        "disk_probe_error",
        "svn_conflict",
        "svn_lock_cleanup_failed",
    }
)
ROUTING_POLICIES = frozenset({"prefer_prod", "all_connected", "prod_only", "dev_only"})
DEFAULT_COOLDOWN_SEC = 300.0


def _default_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _short_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


class MachineAlertReporter:
    """负责机台主动告警的通道选路、指纹冷却去重、信封封装与降级容错。"""

    def __init__(
        self,
        *,
        machine_id: str,
        routing_policy: str = "prefer_prod",
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        clock: Callable[[], float] | None = None,
        now_iso_fn: Callable[[], str] | None = None,
        hostname_fn: Callable[[], str] | None = None,
    ) -> None:
        self.machine_id = str(machine_id or "")
        self.routing_policy = routing_policy if routing_policy in ROUTING_POLICIES else "prefer_prod"
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self._clock = clock or time.monotonic
        self._now_iso = now_iso_fn or _default_now_iso
        self._hostname_fn = hostname_fn or socket.gethostname
        self._last_sent: dict[tuple[str, str, str, str], float] = {}

    def select_channels(
        self,
        online_channels: Iterable[str],
        is_managed: Callable[[str], bool],
    ) -> list[str]:
        """根据在线受管通道与路由策略选择目标发送通道列表。"""
        managed_online = {ch for ch in online_channels if ch in (PROD, CHANNEL) and is_managed(ch)}
        if self.routing_policy == "prefer_prod":
            if PROD in managed_online:
                return [PROD]
            if CHANNEL in managed_online:
                return [CHANNEL]
            return []
        if self.routing_policy == "all_connected":
            return [ch for ch in (PROD, CHANNEL) if ch in managed_online]
        if self.routing_policy == "prod_only":
            return [PROD] if PROD in managed_online else []
        if self.routing_policy == "dev_only":
            return [CHANNEL] if CHANNEL in managed_online else []
        return []

    def _project_key(self, alert: dict[str, Any]) -> str:
        return str(
            alert.get("project_name")
            or alert.get("preset_name")
            or alert.get("preset_id")
            or "unknown"
        ).strip() or "unknown"

    def compute_fingerprint(self, alert: dict[str, Any]) -> str:
        """按告警类型计算去重指纹，内容变化时指纹变化并立即放行。"""
        alert_type = str(alert.get("alert_type") or "")
        if alert_type in {"disk_space_low", "disk_probe_error"}:
            disks = alert.get("disks") if isinstance(alert.get("disks"), list) else []
            drives = sorted(
                {
                    str(item.get("drive") or item.get("disk_path") or "").strip().upper()
                    for item in disks
                    if isinstance(item, dict) and str(item.get("drive") or item.get("disk_path") or "").strip()
                }
            )
            return ",".join(drives) if drives else "none"

        if alert_type == "svn_conflict":
            raw_files = alert.get("conflict_files") if isinstance(alert.get("conflict_files"), list) else []
            paths = sorted(
                str(item.get("path") if isinstance(item, dict) else item).strip()
                for item in raw_files[:10]
                if str(item.get("path") if isinstance(item, dict) else item).strip()
            )
            try:
                count = int(alert.get("conflict_count") or len(paths))
            except (TypeError, ValueError):
                count = len(paths)
            return _short_hash(f"{count}|" + "|".join(paths))

        if alert_type == "svn_lock_cleanup_failed":
            raw_codes = alert.get("error_codes") if isinstance(alert.get("error_codes"), list) else []
            codes = sorted({str(c).strip().upper() for c in raw_codes if str(c).strip()})
            raw_blocked = alert.get("blocked_files") if isinstance(alert.get("blocked_files"), list) else []
            blocked = sorted(str(p).strip() for p in raw_blocked[:10] if str(p).strip())
            return _short_hash(",".join(codes) + "|" + "|".join(blocked))

        return _short_hash(str(alert.get("summary") or alert_type))

    def build_envelope(self, alert: dict[str, Any], *, dedup_key: str, occurred_at: str) -> dict[str, Any]:
        payload = dict(alert)
        payload["schema_version"] = 1
        payload["trigger"] = "manual"
        payload["machine_id"] = self.machine_id
        payload["hostname"] = str(self._hostname_fn() or "")
        payload["summary"] = sanitize_reason(payload.get("summary") or "", max_len=240)
        payload["dedup_key"] = dedup_key
        payload["occurred_at"] = occurred_at
        return {
            "protocol": PROTOCOL,
            "msg_id": uuid4().hex,
            "correlation_id": "",
            "type": "event",
            "topic": TOPIC,
            "source": "uul",
            "timestamp": occurred_at,
            "payload": payload,
        }

    def report(
        self,
        alert: dict[str, Any],
        *,
        online_channels: Iterable[str],
        is_managed: Callable[[str], bool],
        send_fn: Callable[[str, dict[str, Any]], Any],
    ) -> list[str]:
        """校验、选路、冷却去重并发送主动告警；返回实际被接受发送的通道列表。"""
        if not isinstance(alert, dict):
            return []
        alert_type = str(alert.get("alert_type") or "")
        if alert_type not in SUPPORTED_ALERT_TYPES:
            _LOG.warning("忽略不支持的机台告警类型：%s", alert_type)
            return []
        if alert.get("trigger") != "manual":
            return []

        channels = self.select_channels(online_channels, is_managed)
        if not channels:
            _LOG.info("无可用受管通道，跳过本地主动告警 %s（断线不补报）", alert_type)
            return []

        project_key = self._project_key(alert)
        fingerprint = self.compute_fingerprint(alert)
        dedup_key = f"{self.machine_id}:{alert_type}:{project_key}:{fingerprint}"
        occurred_at = self._now_iso()
        now = float(self._clock())

        sent_channels: list[str] = []
        for channel in channels:
            cooldown_key = (channel, alert_type, project_key, fingerprint)
            last_at = self._last_sent.get(cooldown_key)
            if last_at is not None and (now - last_at) < self.cooldown_sec:
                _LOG.info("机台告警 %s 在通道 %s 处于冷却期内，已抑制重复上报", dedup_key, channel)
                continue

            envelope = self.build_envelope(alert, dedup_key=dedup_key, occurred_at=occurred_at)
            try:
                result = send_fn(channel, envelope)
            except (RuntimeError, TimeoutError) as exc:
                _LOG.warning("发送机台告警 %s 到通道 %s 失败：%s", alert_type, channel, exc)
                continue
            except Exception as exc:
                _LOG.warning("发送机台告警 %s 到通道 %s 出现异常：%s", alert_type, channel, exc)
                continue

            accepted = result if isinstance(result, bool) else bool(getattr(result, "accepted", True))
            if not accepted:
                err_code = getattr(result, "error_code", "")
                err_msg = getattr(result, "error_message", "")
                _LOG.warning(
                    "机台告警 %s 发送到通道 %s 被拒绝（%s %s），不写入冷却",
                    alert_type,
                    channel,
                    err_code,
                    err_msg,
                )
                continue

            self._last_sent[cooldown_key] = now
            sent_channels.append(channel)

        return sent_channels
