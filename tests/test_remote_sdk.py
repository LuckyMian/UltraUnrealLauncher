import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from PySide6.QtWidgets import QApplication

from launcher.plugin_api import PluginContext
from plugins.auto_pack.executor import PackExecutor
from plugins.auto_pack.orchestrator import AutoPackOrchestrator, _PipelineTask
from plugins.auto_pack.models import PipelineContext, StepId
from plugins.remote_bridge.contracts.models import Envelope, ChannelState
from plugins.remote_sdk.event_outbox import Outbox
from plugins.remote_sdk.service import SDK, CHANNEL, PROD

app = QApplication.instance() or QApplication([])
URL = 'https://svn.example.com/demo/trunk'


class SDKTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        context = PluginContext(root)
        self.preset = dict(project_root=str(root), svn_url=URL, local_store_dir=str(root / 'local'),
                           enable_cloud_store=True, storage_provider='aliyun_oss')
        self.oss = Mock()
        self.oss.list_presets.return_value = [self.preset]
        context.register_service('oss.publisher', self.oss)
        for key in ('vcs.checker', 'engine.discovery', 'engine.toolchains'):
            context.register_service(key, Mock())
        self.controller = AutoPackOrchestrator(context)
        self.controller.start = Mock(return_value=True)
        self.executor = PackExecutor(context, self.controller)
        self.transport = Mock()
        self.transport.is_managed_channel.return_value = True
        self.path = root / 'tasks.db'
        self.box = Outbox(self.path)
        self.addCleanup(self.box.db.close)
        self.sdk = SDK(self.transport, self.executor, self.box)
        self.addCleanup(self.sdk.close)
        self.connect(ChannelState.CONNECTED)
        self.task = uuid4().hex

    def connect(self, state):
        self.transport.subscribe_status.call_args.args[0](SimpleNamespace(channel_id=CHANNEL, state=state))
        app.processEvents()

    def start(self, task=None, trusted=True, source='erp-dev', channel=CHANNEL, **params):
        task = task or self.task
        data = dict(task_id=task, project_id='12', project_name='测试', svn_url=URL, publish_online=False)
        data.update(params)
        env = Envelope(type='command', topic='pack.start', source=source, msg_id=task, payload=data)
        env.managed_session = trusted
        self.transport.subscribe_inbound.call_args.args[0](channel, env)
        app.processEvents()

    def events(self):
        return [json.loads(p) for p, in self.box.db.execute('SELECT payload FROM events ORDER BY rowid')]

    def test_modes_and_duplicate(self):
        for online in (False, True):
            task = uuid4().hex
            self.start(task, publish_online=online)
            self.start(task, publish_online=online)
            preset, config = self.controller.start.call_args.args
            self.assertTrue(config.unattended and preset['enable_local_store'])
            self.assertIs(preset['enable_cloud_store'], online)
            if online:
                self.assertEqual(preset['storage_provider'], 'dogecloud')
            self.executor.finished_detail.emit('failed' if online else 'success', '发布', '上传失败' if online else '')
        self.assertEqual(self.controller.start.call_count, 2)
        self.assertTrue(self.preset['enable_cloud_store'])
        self.assertEqual([e['event'] for e in self.events()], ['estimate', 'completed', 'estimate', 'failed'])
        self.assertEqual(self.events()[-1]['reason'], '上传失败')

    def test_validation_and_busy(self):
        self.start(trusted=False)
        self.start(source='echo')
        self.assertFalse(self.events())
        for data in [dict(publish_online=1), dict(svn_url='https://a:b@svn.example.com/demo'),
                     dict(svn_url=URL + '/../other'), dict(command='x'), dict(project_id=3)]:
            self.start(uuid4().hex, **data)
        self.controller.paused = True
        self.start()
        self.assertEqual([e['event'] for e in self.events()], ['rejected'] * 6)
        self.controller.start.assert_not_called()

    def test_milestones_pause_delay(self):
        self.start()
        self.executor.step.emit('EDITOR_BUILD', '编译', 'running', {'started_at': time.monotonic()-500, 'planned_seconds': 100})
        self.sdk.tick()
        self.sdk.tick()
        self.executor.estimate.emit(123)
        self.executor.estimate.emit(124)
        self.executor.finished_detail.emit('paused', '编译', '检测到冲突请处理')
        for name in ['EDITOR_BUILD', 'EDITOR_BUILD', 'RUNTIME_BUILD', 'COOK']:
            self.executor.step.emit(name, name, 'running', {})
            self.executor.step.emit(name, name, 'success', {})
        self.executor.finished_detail.emit('success', '', '')
        self.assertEqual([e['event'] for e in self.events()], ['estimate', 'delay', 'revised', 'revised',
                         'interrupted', 'editor_done', 'runtime_done', 'cook_start', 'cook_done', 'completed'])
        self.assertEqual(self.events()[4]['reason'], '检测到冲突请处理')
        self.assertEqual([e['seq'] for e in self.events()], list(range(1, 11)))

    def test_ack_and_reconnect(self):
        self.start()
        send = self.transport.send_envelope
        msg = send.call_args.args[1]['msg_id']
        self.connect(ChannelState.DISCONNECTED)
        self.executor.finished_detail.emit('success', '', '')
        self.sdk.tick()
        self.assertEqual(send.call_count, 1)
        self.connect(ChannelState.CONNECTED)
        self.assertEqual(send.call_args.args[1]['msg_id'], msg)
        for seq in (2, 1):
            ack = Envelope(type='response', topic='pack.ack', source='erp-dev', correlation_id=msg,
                           payload=dict(seq=seq, status='duplicate'))
            ack.managed_session = True
            self.sdk.dispatch(CHANNEL, ack)
            self.assertEqual(len(self.events()), seq)
        self.assertEqual(send.call_args.args[1]['payload']['event'], 'completed')

    def test_dual_channels(self):
        prod = SimpleNamespace(channel_id=PROD, state=ChannelState.CONNECTED)
        self.sdk.connection(prod)
        self.start(channel=PROD)
        self.start(source='erp-prod')
        self.start(channel=PROD, source='erp-prod', trusted=False)
        self.assertFalse(self.events())
        self.start(channel=PROD, source='erp-prod')
        self.assertFalse(self.controller.start.call_args.args[0]['enable_cloud_store'])
        send = self.transport.send_envelope
        channel, first = send.call_args.args
        self.assertEqual(channel, PROD)
        self.start()
        self.assertEqual(send.call_args.args[0], CHANNEL)
        self.assertEqual([e['event'] for e in self.events()], ['estimate', 'rejected'])
        self.executor.busy_changed.emit(True)
        self.assertEqual({c.args[0] for c in send.call_args_list if c.args[1]['topic'] == 'pack.status'},
                         {CHANNEL, PROD})
        ack = Envelope(type='response', topic='pack.ack', source='erp-dev', correlation_id=first['msg_id'],
                       payload=dict(seq=1, status='ok'))
        ack.managed_session = True
        self.sdk.dispatch(CHANNEL, ack)
        send.reset_mock()
        self.sdk.connection(prod)
        send.assert_called_once_with(PROD, first)
        for status in ('skipped', 'skipped', 'running', 'success'):
            self.executor.step.emit('COOK', '自动 Cook', status, {})
        self.executor.finished_detail.emit('success', '', '')
        self.assertEqual([e['event'] for e in self.events()], ['estimate', 'rejected', 'cook_skipped', 'completed'])
        ack.source = 'erp-prod'
        self.sdk.dispatch(PROD, ack)
        self.assertEqual(send.call_args.args[1]['payload']['event'], 'cook_skipped')
        self.assertEqual(send.call_args.args[1]['payload']['seq'], 2)

    def test_old_database(self):
        import sqlite3
        path = self.path.with_name('legacy.db')
        db = sqlite3.connect(path)
        db.executescript('''CREATE TABLE tasks(id TEXT PRIMARY KEY, seq INTEGER, done INTEGER);
            CREATE TABLE events(task TEXT, seq INTEGER, msg TEXT, payload TEXT, state TEXT);
            INSERT INTO tasks VALUES('old',1,0);
            INSERT INTO events VALUES('old',1,'original','{}','pending');''')
        db.close()
        box = Outbox(path)
        self.addCleanup(box.db.close)
        send = Mock()
        box.flush(send, PROD)
        send.assert_not_called()
        box.flush(send, CHANNEL)
        self.assertEqual(send.call_args.args[0]['msg_id'], 'original')
        self.assertEqual(box.db.execute('SELECT channel,seq,done FROM tasks').fetchone(), (CHANNEL, 2, 1))

    def test_restart(self):
        self.start()
        self.box.db.close()
        recovered = Outbox(self.path)
        self.addCleanup(recovered.db.close)
        self.assertEqual(recovered.machine, self.box.machine)
        self.assertFalse(recovered.claim(self.task))
        self.assertEqual([json.loads(p)['event'] for p, in recovered.db.execute('SELECT payload FROM events ORDER BY seq')],
                         ['estimate', 'failed'])

    def pipeline(self, step, online):
        preset, config, _ = self.executor.prepare(URL, online)
        config.enabled_steps = {s: s == step for s in StepId}
        task = _PipelineTask(self.executor.context, PipelineContext(config=config, preset=preset),
                             diagnostic=False, cancel_event=threading.Event())
        task._run_worker = Mock()
        self.oss.inspect_project_state.return_value = {}
        return task

    def test_actual_publish_gate(self):
        for online, targets, ok, success in [(True, ['local'], True, False), (True, ['local', 'cloud'], False, False),
                                             (True, ['local', 'cloud'], True, True), (False, ['local'], True, True)]:
            task = self.pipeline(StepId.PUBLISH, online)
            task._run_worker.return_value = dict(ok=ok, targets=targets)
            results = []
            task.completed.connect(results.append)
            task.run()
            self.assertEqual(results[0]['ok'], success, results[0]['message'])
            task._run_worker.assert_called_once()

    def test_modified_working_copy_never_reverted(self):
        task = self.pipeline(StepId.PROJECT_SYNC, False)
        self.oss.inspect_project_state.return_value = dict(project_root=self.preset['project_root'],
            root_exists=True, has_svn=True, has_uproject=True, svn_url=URL)
        checker = self.executor.context.get_service('vcs.checker')
        checker.inspect_svn_repo.return_value = dict(ok=True, clean=False, local_changes=[dict(status='!')])
        results = []
        task.completed.connect(results.append)
        with patch('plugins.auto_pack.orchestrator.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=URL.encode())):
            task.run()
        self.assertEqual(results[0]['status'], 'paused')
        task._run_worker.assert_not_called()
        checker.update_svn_repo.assert_not_called()

    def test_legacy_finished_signal_fallback(self):
        from PySide6.QtCore import QObject, Signal
        from plugins.remote_sdk.commands.pack import PackCommand

        class LegacyExecutor(QObject):
            step = Signal(str, str, str, dict)
            estimate = Signal(float)
            finished = Signal(str, str)
            busy = False

            def available(self):
                return True

            def prepare(self, url, online):
                return ({}, SimpleNamespace(unattended=True), 60)

            def try_start(self, preset, config):
                return True

        legacy = LegacyExecutor()
        cmd = PackCommand(legacy, self.box)
        self.addCleanup(cmd.close)
        task_id = uuid4().hex
        cmd.start(CHANNEL, task_id, dict(task_id=task_id, project_id='1', project_name='旧版',
                                         svn_url=URL, publish_online=False))
        legacy.finished.emit('paused', '前置检查')
        legacy.finished.emit('failed', '前置检查')
        evts = [e for e in self.events() if e['task_id'] == task_id]
        self.assertEqual([e['event'] for e in evts], ['estimate', 'interrupted', 'failed'])
        self.assertEqual(evts[1]['reason'], '请在打包机检查并继续任务')
        self.assertEqual(evts[2]['reason'], '任务失败或已取消，请检查打包机日志')
