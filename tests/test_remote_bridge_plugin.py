"""远程通信桥接插件集成、服务注册、配置持久化与 UI 表格交互测试。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtWidgets import QApplication, QHeaderView

from launcher.plugin_api import PluginContext
from launcher.plugin_manager import PluginManager
from plugins.remote_bridge.config_store import RemoteBridgeConfigStore
from plugins.remote_bridge.contracts.interfaces import RemoteTransportService
from plugins.remote_bridge.contracts.models import ChannelConfig, Envelope, mask_secret
from plugins.remote_bridge.page import RemoteBridgePage

ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = ROOT / "plugins"
app = QApplication.instance() or QApplication([])


class RemoteBridgePluginTests(unittest.TestCase):
    def test_erp_buttons(self):
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            page = RemoteBridgePage(PluginContext(ROOT), store=RemoteBridgeConfigStore(Path(tmp) / 'channels.json'))
            self.addCleanup(page.shutdown)
            with patch.object(page.facade, 'connect_channel') as connect:
                for button, channel in ((page.erp_btn, 'figgo_erp_dev'), (page.prod_btn, 'figgo_erp_prod')):
                    button.click()
                    button.click()
                    connect.assert_called_with(channel)
                    self.assertTrue(page.facade.is_managed_channel(channel))
            self.assertEqual(len(page._configs), 2)

    def test_plugin_manager_loads_and_registers_service(self):
        ctx = PluginContext(ROOT)
        manager = PluginManager(PLUGINS_DIR, ctx)
        manager.load()
        self.assertFalse(manager.errors, f"插件加载失败：{manager.errors}")
        self.assertTrue(ctx.has_service("remote.transport"))
        svc = ctx.get_service("remote.transport")
        self.assertIsInstance(svc, RemoteTransportService)

        manager.shutdown()
        self.assertFalse(ctx.has_service("remote.transport"))

    def test_config_store_roundtrip_and_masking(self):
        self.assertEqual(mask_secret(""), "")
        self.assertEqual(mask_secret("123456"), "****")
        self.assertEqual(mask_secret("secret_token_abcd"), "secr****abcd")

        with TemporaryDirectory() as tmp:
            store = RemoteBridgeConfigStore(Path(tmp) / "remote_bridge.json")
            cfg = ChannelConfig(
                channel_id="dingtalk",
                name="钉钉机器人",
                url="ws://127.0.0.1:8765",
                auth_token="my_secret_token_999",
                headers={"Authorization": "Bearer abcdefghijkl", "X-Env": "prod"},
            )
            store.save([cfg])
            loaded = store.load()
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].channel_id, "dingtalk")
            self.assertEqual(loaded[0].auth_token, "my_secret_token_999")
            self.assertEqual(loaded[0].headers, {"Authorization": "Bearer abcdefghijkl", "X-Env": "prod"})

    def test_page_tables_interactive_and_service_subscription(self):
        with TemporaryDirectory() as tmp:
            ctx = PluginContext(ROOT)
            store = RemoteBridgeConfigStore(Path(tmp) / "remote_bridge.json")
            page = RemoteBridgePage(ctx, store=store)
            self.addCleanup(page.shutdown)

            for table in (page.channels_table, page.flow_table):
                header = table.horizontalHeader()
                self.assertFalse(header.stretchLastSection())
                for col in range(table.columnCount()):
                    self.assertEqual(header.sectionResizeMode(col), QHeaderView.ResizeMode.Interactive)

            received: list[tuple[str, Envelope]] = []
            token = page.facade.subscribe_inbound(lambda cid, env: received.append((cid, env)), topic_prefix="dingtalk.")
            page.bridge.on_inbound("ch1", Envelope(type="command", topic="dingtalk.pack", payload={"x": 1}), "{}")
            page.bridge.on_inbound("ch1", Envelope(type="event", topic="other.event", payload={}), "{}")
            app.processEvents()

            self.assertEqual(len(received), 1)
            self.assertEqual(received[0][1].topic, "dingtalk.pack")
            self.assertEqual(page.flow_table.rowCount(), 2)
            page.facade.unsubscribe_inbound(token)


if __name__ == "__main__":
    unittest.main()
