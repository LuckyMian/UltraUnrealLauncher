"""无人值守重试、现场记录与远程维护退出回归。"""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtWidgets import QApplication, QWidget, QLineEdit
from launcher.plugin_api import PluginContext
from plugins.auto_pack.diagnostics import heartbeat, retryable
from plugins.auto_pack.models import PipelineContext, PipelineConfig
from plugins.auto_pack.orchestrator import _PipelineTask
from plugins.oss_publisher.remote_dialog import RemoteMaintenanceDialog

app = QApplication.instance() or QApplication([])


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = _PipelineTask(PluginContext(self.root), PipelineContext(config=PipelineConfig(unattended=True)),
                                   diagnostic=False, cancel_event=threading.Event())

    def test_retry_and_redaction(self):
        self.task.cancel_event.wait = Mock(return_value=False)
        check = Mock(side_effect=[{'ok': False, 'timed_out': True, 'error': 'password=testsecret',
                                   'returncode': 1}] * 3 + [{'ok': True, 'clean': True}])
        result = self.task._inspect_svn({'inspect_svn_repo': check}, '.', include_remote=True)
        self.assertTrue(result['clean'])
        self.assertEqual([c.args[0] for c in self.task.cancel_event.wait.call_args_list], [0, 5, 15, 30])
        raw = (self.task.journal.folder / 'svn.log').read_text(encoding='utf8')
        self.assertNotIn('testsecret', raw)
        self.assertEqual(json.loads(raw.splitlines()[0])['returncode'], 1)

    def test_cancel_and_safety(self):
        for flag in ('locked', 'conflicts', 'local_changes', 'incomplete', 'cancelled'):
            self.assertFalse(retryable({'timed_out': True, flag: True}))
        self.assertFalse(retryable({'error': 'authentication failed'}))
        self.task.cancel_event.wait = Mock(side_effect=[False, True])
        check = Mock(return_value={'ok': False, 'error': 'connection reset'})
        result = self.task._inspect_svn({'inspect_svn_repo': check}, '.', include_remote=True)
        self.assertTrue(result['cancelled'])
        self.assertEqual(check.call_count, 1)

    def test_resources_and_failed_run(self):
        heartbeat(self.root)
        self.assertTrue((self.root / 'logs/auto_pack/health.jsonl').is_file())
        self.task.run()
        folder = self.task.journal.folder
        self.assertFalse(json.loads((folder / 'result.json').read_text(encoding='utf8'))['ok'])
        records = (folder / 'diagnostics.jsonl').read_text(encoding='utf8').splitlines()
        self.assertEqual([json.loads(r)['phase'] for r in records], ['start', 'finish'])

    def test_shutdown(self):
        page = QWidget()
        page.fields = {'prefix': QLineEdit('demo')}
        dialog = RemoteMaintenanceDialog('prune', page)
        dialog.shutdown()
        job = dialog.job = Mock()
        dialog._busy = True
        dialog.shutdown()
        dialog.shutdown()
        dialog.close()
        job.shutdown.assert_called_once()
