"""新增 / 编辑 WebSocket 通道配置弹窗。"""
from __future__ import annotations

import json
from .transport import erp_dev
from uuid import uuid4

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from .contracts.models import ChannelConfig


class ChannelConfigDialog(QDialog):
    def __init__(self, config: ChannelConfig | None = None, parent=None) -> None:
        super().__init__(parent)
        self._editing = config is not None
        self._base = config or ChannelConfig(channel_id=f"ws_{uuid4().hex[:8]}", name="钉钉机器人主机")
        self.setWindowTitle("编辑通信通道" if self._editing else "新增通信通道")
        self.setMinimumWidth(520)
        self._build_ui()
        self._load_values()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.channel_id_edit = QLineEdit()
        self.channel_id_edit.setEnabled(not self._editing)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：钉钉机器人主机")
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("ws://192.168.1.50:8765/ws 或 wss://...")

        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("可选，留空则不附带 Bearer Token")

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("标准 JSON 信封 (uul.ws/1.0)", "envelope")
        self.mode_combo.addItem("纯文本原始帧 (raw_text)", "raw_text")

        self.source_edit = QLineEdit()
        self.source_edit.setPlaceholderText("可选，默认使用本机主机名")

        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("留空=直连；填 system=系统代理；或填 http://127.0.0.1:7897")

        timing_row = QHBoxLayout()
        self.ping_spin = QDoubleSpinBox()
        self.ping_spin.setRange(0.0, 300.0)
        self.ping_spin.setDecimals(1)
        self.ping_spin.setSuffix(" 秒")
        self.ping_spin.setToolTip("设为 0 关闭心跳 Ping")
        self.reconnect_min_spin = QDoubleSpinBox()
        self.reconnect_min_spin.setRange(0.2, 60.0)
        self.reconnect_min_spin.setDecimals(1)
        self.reconnect_min_spin.setSuffix(" 秒")
        self.reconnect_max_spin = QDoubleSpinBox()
        self.reconnect_max_spin.setRange(1.0, 600.0)
        self.reconnect_max_spin.setDecimals(1)
        self.reconnect_max_spin.setSuffix(" 秒")
        timing_row.addWidget(QLabel("心跳:"))
        timing_row.addWidget(self.ping_spin)
        timing_row.addWidget(QLabel("重连最小:"))
        timing_row.addWidget(self.reconnect_min_spin)
        timing_row.addWidget(QLabel("最大:"))
        timing_row.addWidget(self.reconnect_max_spin)

        checks_row = QHBoxLayout()
        self.enabled_cb = QCheckBox("启用")
        self.auto_connect_cb = QCheckBox("启动自动连接")
        self.reconnect_cb = QCheckBox("断线自动重连")
        self.hello_cb = QCheckBox("建连发 Hello 握手")
        self.tls_cb = QCheckBox("校验 TLS 证书")
        for cb in (self.enabled_cb, self.auto_connect_cb, self.reconnect_cb, self.hello_cb, self.tls_cb):
            checks_row.addWidget(cb)

        self.headers_edit = QPlainTextEdit()
        self.headers_edit.setFixedHeight(78)
        self.headers_edit.setPlaceholderText('可选自定义 HTTP Header（JSON 对象），例如：{"X-Client": "UUL"}')

        form.addRow("通道 ID：", self.channel_id_edit)
        form.addRow("显示名称：", self.name_edit)
        form.addRow("WS 地址：", self.url_edit)
        form.addRow("鉴权 Token：", self.token_edit)
        form.addRow("默认发送格式：", self.mode_combo)
        form.addRow("发送源标识：", self.source_edit)
        form.addRow("代理策略：", self.proxy_edit)
        form.addRow("心跳与重连：", timing_row)
        form.addRow("选项：", checks_row)
        form.addRow("自定义 Headers：", self.headers_edit)
        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _load_values(self) -> None:
        b = self._base
        self.channel_id_edit.setText(b.channel_id)
        self.name_edit.setText(b.name)
        self.url_edit.setText(b.url)
        if b.channel_id in erp_dev.TARGETS and b.url == erp_dev.ADDRESS:
            self.channel_id_edit.setReadOnly(True)
            self.url_edit.setReadOnly(True)
            self.token_edit.setEnabled(False)
            self.proxy_edit.setEnabled(False)
            self.headers_edit.setEnabled(False)
        self.token_edit.setText(b.auth_token)
        idx = self.mode_combo.findData(b.outbound_mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)
        self.source_edit.setText(b.source_name)
        self.proxy_edit.setText(b.proxy)
        self.ping_spin.setValue(b.ping_interval_sec)
        self.reconnect_min_spin.setValue(b.reconnect_min_sec)
        self.reconnect_max_spin.setValue(b.reconnect_max_sec)
        self.enabled_cb.setChecked(b.enabled)
        self.auto_connect_cb.setChecked(b.auto_connect)
        self.reconnect_cb.setChecked(b.reconnect_enabled)
        self.hello_cb.setChecked(b.send_hello_on_connect)
        self.tls_cb.setChecked(b.verify_tls)
        self.headers_edit.setPlainText(
            json.dumps(b.headers, ensure_ascii=False, indent=2) if b.headers else ""
        )

    def _validate_and_accept(self) -> None:
        cid = self.channel_id_edit.text().strip()
        url = self.url_edit.text().strip()
        if not cid:
            QMessageBox.warning(self, "参数错误", "通道 ID 不能为空。")
            return
        managed = cid in erp_dev.TARGETS and url == erp_dev.ADDRESS
        if not managed and not url.startswith(('ws://', 'wss://')):
            QMessageBox.warning(self, "参数错误", "WS 地址必须以 ws:// 或 wss:// 开头。")
            return
        headers_text = self.headers_edit.toPlainText().strip()
        if headers_text:
            try:
                parsed = json.loads(headers_text)
                if not isinstance(parsed, dict):
                    raise ValueError("Headers 必须为 JSON 对象")
            except Exception as exc:
                QMessageBox.warning(self, "参数错误", f"自定义 Headers 格式无效：{exc}")
                return
        self.accept()

    def build_config(self) -> ChannelConfig:
        headers_text = self.headers_edit.toPlainText().strip()
        headers: dict[str, str] = {}
        if headers_text:
            headers = {str(k): str(v) for k, v in json.loads(headers_text).items()}
        r_min = self.reconnect_min_spin.value()
        r_max = max(r_min, self.reconnect_max_spin.value())
        return ChannelConfig(
            channel_id=self.channel_id_edit.text().strip(),
            name=self.name_edit.text().strip() or self.channel_id_edit.text().strip(),
            url=self.url_edit.text().strip(),
            transport_type="ws_client",
            enabled=self.enabled_cb.isChecked(),
            auto_connect=self.auto_connect_cb.isChecked(),
            auth_token=self.token_edit.text(),
            headers=headers,
            ping_interval_sec=self.ping_spin.value(),
            ping_timeout_sec=max(5.0, self.ping_spin.value() / 2.0) if self.ping_spin.value() > 0 else 0.0,
            reconnect_enabled=self.reconnect_cb.isChecked(),
            reconnect_min_sec=r_min,
            reconnect_max_sec=r_max,
            send_hello_on_connect=self.hello_cb.isChecked(),
            verify_tls=self.tls_cb.isChecked(),
            outbound_mode=str(self.mode_combo.currentData() or "envelope"),
            source_name=self.source_edit.text().strip(),
            proxy=self.proxy_edit.text().strip(),
        )
