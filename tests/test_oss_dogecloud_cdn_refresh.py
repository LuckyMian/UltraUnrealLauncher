"""Offline coverage for DogeCloud CDN refresh and publisher integration."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from plugins.oss_publisher.cli import parser as cli_parser
from plugins.oss_publisher.core.dogecloud_store import DogeCloudConfig, DogeCloudStore
from plugins.oss_publisher.core.publisher import PublishConfig, parse_cdn_base_urls, publish_release
from plugins.oss_publisher.core.storage import MemStore
from plugins.oss_publisher.page import OssPublisherPage
from plugins.oss_publisher.worker import _normal_params


class _RefreshHandler(BaseHTTPRequestHandler):
    state = None

    def do_POST(self):
        state = type(self).state
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        state["path"] = self.path
        state["body"] = body
        state["headers"] = dict(self.headers)
        status = state.get("status", 200)
        response = state.get("response", {"code": 200, "data": {"task_id": "task-1"}})
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(state.get("raw", json.dumps(response).encode("utf-8")))

    def log_message(self, *_args):
        return


class _TrackingStore(MemStore):
    def __init__(self, refresh_error=None):
        super().__init__()
        self.refresh_calls = []
        self.refresh_error = refresh_error

    def refresh_cdn_urls(self, urls):
        self.refresh_calls.append((list(urls), list(self.write_order), dict(self.objects)))
        if self.refresh_error is not None:
            raise self.refresh_error
        return {"task_id": 321, "urls": list(urls)}


class _FakeContext:
    def __init__(self, root):
        self.project_root = root
        self.logs = []
        self.statuses = []

    def append_log(self, text, level=None, source=None):
        self.logs.append((text, level, source))

    def show_status(self, text):
        self.statuses.append(text)


class DogeCloudStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server_state = {"status": 200, "response": {"code": 200, "data": {"task_id": "task-1"}}}
        _RefreshHandler.state = cls.server_state
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _RefreshHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.access_key = "test-ak"
        self.secret_key = "test-sk"
        self.store = object.__new__(DogeCloudStore)
        self.store.config = DogeCloudConfig(
            bucket="test-bucket",
            access_key=self.access_key,
            secret_key=self.secret_key,
            api_base=f"http://127.0.0.1:{self.server.server_port}",
            connect_timeout=2,
        )
        self.store._secrets = {self.access_key, self.secret_key, "sts-secret"}
        self.store._lock = threading.RLock()
        self.store._client_error = type("ClientError", (Exception,), {})
        self.store._upload_error = type("UploadError", (Exception,), {})
        self.server_state.clear()
        self.server_state.update({"status": 200, "response": {"code": 200, "data": {"task_id": "task-1"}}})

    def test_refresh_signature_form_task_id_and_ordered_deduplication(self):
        urls = [
            "https://cdn.example/a/latest.json",
            "https://cdn.example/a/latest.json",
            "http://cdn.example/a/latest.json",
        ]
        result = self.store.refresh_cdn_urls(urls)
        self.assertEqual(result, {
            "task_id": "task-1",
            "urls": [urls[0], urls[2]],
        })
        self.assertEqual(self.server_state["path"], "/cdn/refresh/add.json")
        expected_signature = hmac.new(
            self.secret_key.encode("utf-8"),
            self.server_state["path"].encode("utf-8") + b"\n" + self.server_state["body"],
            hashlib.sha1,
        ).hexdigest()
        self.assertEqual(self.server_state["headers"]["Authorization"], f"TOKEN {self.access_key}:{expected_signature}")
        self.assertEqual(self.server_state["headers"]["Content-Type"].split(";", 1)[0], "application/x-www-form-urlencoded")
        form = parse_qs(self.server_state["body"].decode("utf-8"))
        self.assertEqual(form["rtype"], ["url"])
        self.assertEqual(json.loads(form["urls"][0]), [urls[0], urls[2]])

    def test_refresh_validates_urls(self):
        invalid = [[], ["ftp://cdn.example/a"], ["https://"], ["https://cdn.example/a?x=1"], ["https://cdn.example/a#fragment"], ["https://cdn.example/a\n"]]
        for urls in invalid:
            with self.subTest(urls=urls):
                with self.assertRaises(ValueError):
                    self.store.refresh_cdn_urls(urls)

    def test_api_errors_status_codes_and_redaction(self):
        cases = [(200, {"code": 400, "msg": "test-ak test-sk sts-secret"}, 400),
                 (403, {"code": 403, "msg": "test-ak test-sk sts-secret"}, 403),
                 (500, {"code": 500, "msg": "test-ak test-sk sts-secret"}, 500)]
        for status, response, expected_status in cases:
            with self.subTest(status=status):
                self.server_state.update(status=status, response=response)
                with self.assertRaises(OSError) as caught:
                    self.store.refresh_cdn_urls(["https://cdn.example/latest.json"])
                self.assertEqual(caught.exception.status_code, expected_status)
                message = str(caught.exception)
                self.assertNotIn(self.access_key, message)
                self.assertNotIn(self.secret_key, message)
                self.assertNotIn("sts-secret", message)
                self.assertIn("[REDACTED]", message)

    def test_response_over_one_mib_is_rejected(self):
        self.server_state["raw"] = b"{" + b"x" * (1 << 20) + b"}"
        try:
            with self.assertRaises(OSError) as caught:
                self.store.refresh_cdn_urls(["https://cdn.example/latest.json"])
            self.assertIn("1 MiB", str(caught.exception))
        finally:
            self.server_state.pop("raw", None)


class PublisherTests(unittest.TestCase):
    def _release(self, root):
        release = Path(root) / "Release"
        pak = release / "Demo" / "Content" / "Paks" / "base.pak"
        pak.parent.mkdir(parents=True)
        pak.write_bytes(b"pak data")
        executable = release / "Demo" / "Binaries" / "Demo.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"exe")
        (release / "README.md").write_text(
            '<!-- HOTPACK_CONFIG_BEGIN -->\n{"game_exe":"Demo/Binaries/Demo.exe"}\n<!-- HOTPACK_CONFIG_END -->',
            encoding="utf-8",
        )
        (release / "PakManifest.json").write_text(json.dumps({
            "schema": 2,
            "mode": "pak",
            "split_size_mb": 256,
            "paks": [{"id": "base", "artifacts": ["Demo/Content/Paks/base.pak"]}],
            "global_artifacts": [],
        }), encoding="utf-8")
        return release

    def _config(self, release, **values):
        defaults = {
            "release_dir": release,
            "version": "1.00",
            "project_name": "Demo",
            "max_attempts": 1,
            "retry_base_delay": 0,
        }
        defaults.update(values)
        return PublishConfig(**defaults)

    def test_publish_refreshes_after_latest_with_prefix_and_multiple_domains(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _TrackingStore()
            release = self._release(tmp)
            result = publish_release(store, self._config(
                release,
                prefix="DemoPrefix",
                cdn_base_url=" http://cdn-a.example/,https://cdn-b.example/// http://cdn-a.example ",
            ))
        expected = [
            "http://cdn-a.example/DemoPrefix/channels/stable/latest.json",
            "https://cdn-b.example/DemoPrefix/channels/stable/latest.json",
        ]
        self.assertEqual(result.cdn_refresh_status, "ok")
        self.assertEqual(result.cdn_refresh_urls, expected)
        self.assertEqual(result.cdn_refresh_task_id, 321)
        self.assertEqual(store.refresh_calls[0][0], expected)
        self.assertIn("DemoPrefix/channels/stable/latest.json", store.refresh_calls[0][1])
        self.assertTrue(result.latest_updated)

    def test_publish_refreshes_without_prefix_and_emits_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = _TrackingStore()
            events = []
            result = publish_release(store, self._config(self._release(tmp), cdn_base_url="https://cdn.example"), events.append)
        self.assertEqual(result.cdn_refresh_urls, ["https://cdn.example/channels/stable/latest.json"])
        self.assertTrue(any(event.get("phase") == "cdn_refresh" for event in events))

    def test_refresh_skip_boundaries(self):
        for values in ({"dry_run": True, "cdn_base_url": "https://cdn.example"},
                       {"skip_latest": True, "cdn_base_url": "https://cdn.example"},
                       {"cdn_base_url": ""}):
            with self.subTest(values=values), tempfile.TemporaryDirectory() as tmp:
                store = _TrackingStore()
                result = publish_release(store, self._config(self._release(tmp), **values))
                self.assertEqual(result.cdn_refresh_status, "skipped")
                self.assertFalse(store.refresh_calls)
        with tempfile.TemporaryDirectory() as tmp:
            store = MemStore()
            result = publish_release(store, self._config(self._release(tmp), cdn_base_url="https://cdn.example"))
            self.assertEqual(result.cdn_refresh_status, "skipped")

    def test_invalid_cdn_config_is_rejected_before_scanning(self):
        with self.assertRaises(ValueError):
            publish_release(MemStore(), PublishConfig(release_dir="missing", cdn_base_url="cdn.example"))
        with self.assertRaises(ValueError):
            parse_cdn_base_urls("https://cdn.example/path?bad=1")

    def test_refresh_failure_downgrades_after_source_publish(self):
        failure = OSError("refresh failed")
        failure.status_code = 500
        with tempfile.TemporaryDirectory() as tmp:
            store = _TrackingStore(refresh_error=failure)
            events = []
            result = publish_release(store, self._config(
                self._release(tmp), cdn_base_url="https://cdn.example", max_attempts=2), events.append)
        self.assertTrue(result.latest_updated)
        self.assertEqual(result.cdn_refresh_status, "failed")
        self.assertEqual(result.cdn_refresh_error, "refresh failed")
        self.assertIn("channels/stable/latest.json", result.cdn_refresh_urls[0])
        self.assertIn("\u6e90\u7ad9\u53d1\u5e03\u5df2\u5b8c\u6210", "\n".join(event.get("message", "") for event in events))
        self.assertIn("manifests/1.00.json", store.objects)
        self.assertIn("channels/stable/latest.json", store.objects)


class WorkerCliAndPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_worker_environment_and_type_validation(self):
        with mock.patch.dict(os.environ, {"DOGECLOUD_CDN_BASE_URL": "https://doge.example", "OSS_CDN_BASE_URL": "https://oss.example"}, clear=False):
            self.assertEqual(_normal_params({})["cdn_base_url"], "https://doge.example")
        with mock.patch.dict(os.environ, {"DOGECLOUD_CDN_BASE_URL": "", "OSS_CDN_BASE_URL": "https://oss.example"}, clear=False):
            self.assertEqual(_normal_params({})["cdn_base_url"], "https://oss.example")
        with self.assertRaises(ValueError):
            _normal_params({"cdn_base_url": None})

    def test_cli_publish_and_pack_publish_passthrough_cdn_base_url(self):
        parsed = cli_parser().parse_args(["publish", "--dir", "Release", "--cdn-base-url", "https://cdn.example"])
        self.assertEqual(parsed.cdn_base_url, "https://cdn.example")
        parsed = cli_parser().parse_args(["pack-and-publish", "--project-root", "Project", "--cdn-base-url", "https://cdn.example"])
        self.assertEqual(parsed.cdn_base_url, "https://cdn.example")
        defaults = cli_parser().parse_args(["publish", "--dir", "Release"])
        self.assertFalse(hasattr(defaults, "cdn_base_url"))

    def test_page_params_placeholder_preset_and_failure_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context = _FakeContext(root)
            with mock.patch.object(OssPublisherPage, "_refresh_engines", lambda self: None):
                page = OssPublisherPage(context, storage=root / "settings.json")
                try:
                    page.fields["cdn_base_url"].setText("https://cdn.example/")
                    self.assertEqual(page.params()["cdn_base_url"], "https://cdn.example/")
                    page.storage_provider.setCurrentIndex(page.storage_provider.findData("dogecloud"))
                    self.assertIn("\u586b\u5199\u540e\u53d1\u5e03\u81ea\u52a8\u5237\u65b0 latest.json \u7f13\u5b58", page.fields["cdn_base_url"].placeholderText())
                    page.storage_provider.setCurrentIndex(page.storage_provider.findData("aliyun_oss"))
                    self.assertEqual(page.fields["cdn_base_url"].placeholderText(), "")
                    page.fields["project_name"].setText("Demo")
                    page.fields["preset_name"].setText("CDN preset")
                    page.save_preset()
                    saved_id = page._preset_id
                    page._select_preset(0)
                    self.assertEqual(page.fields["cdn_base_url"].text(), "")
                    page._select_preset(page.presets.findData(saved_id))
                    self.assertEqual(page.fields["cdn_base_url"].text(), "https://cdn.example/")

                    event = {"event": "result", "operation": "publish", "data": {"cdn_refresh_status": "failed"}}
                    page._event(event)
                    self.assertIn("CDN \u7f13\u5b58\u5237\u65b0\u5931\u8d25", page.notice.text())
                    page.job.last_result = event
                    page._completed(True)
                    self.assertIn("CDN \u7f13\u5b58\u5237\u65b0\u5931\u8d25", page.notice.text())

                    packed_event = {"event": "result", "operation": "pack_and_publish", "data": {"publish": {"cdn_refresh_status": "failed"}}}
                    page._event(packed_event)
                    self.assertIn("CDN \u7f13\u5b58\u5237\u65b0\u5931\u8d25", page.notice.text())
                finally:
                    page.shutdown()


if __name__ == "__main__":
    unittest.main()
