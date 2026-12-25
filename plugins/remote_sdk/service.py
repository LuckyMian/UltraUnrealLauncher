"""受管通道的命令路由与连接生命周期。"""
import logging

from PySide6.QtCore import QObject, QTimer, Signal, Qt

from .alerts import MachineAlertReporter
from .commands.pack import PackCommand
from .event_outbox import CHANNEL, PROD

_LOG = logging.getLogger(__name__)

SOURCES = {CHANNEL: 'erp-dev', PROD: 'erp-prod'}


class SDK(QObject):
    received = Signal(str, object)
    changed = Signal(object)

    def __init__(self, transport, executor, outbox, parent=None, *, alert_reporter=None):
        super().__init__(parent)
        self.transport = transport
        self.outbox = outbox
        self.executor = executor
        self.online = set()
        self.closed = False
        self.pack = PackCommand(executor, outbox) if executor else None
        self.alerts = alert_reporter if alert_reporter is not None else MachineAlertReporter(machine_id=outbox.machine)
        self._machine_alert_signal = None
        self.routes = {('response', 'pack.ack'): outbox.ack}
        if self.pack:
            self.routes['command', 'pack.start'] = self.pack.start
            executor.busy_changed.connect(self.status)
            alert_signal = getattr(executor, 'machine_alert', None)
            if alert_signal is not None:
                alert_signal.connect(self.on_machine_alert)
                self._machine_alert_signal = alert_signal
        self.received.connect(self.dispatch, Qt.QueuedConnection)
        self.changed.connect(self.connection, Qt.QueuedConnection)
        self.inbound = transport.subscribe_inbound(self.received.emit)
        self.states = transport.subscribe_status(self.changed.emit)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.refresh()

    def refresh(self):
        fields = dict(machine_id=self.outbox.machine)
        if self.pack and self.executor.available():
            fields.update(pack_version=1, busy=self.executor.busy)
        for channel in SOURCES:
            self.transport.set_hello_fields(channel, fields)

    def connection(self, snapshot):
        channel = snapshot.channel_id
        if self.closed or channel not in SOURCES:
            return
        if snapshot.state.value == 'connected' and self.transport.is_managed_channel(channel):
            self.online.add(channel)
            self.outbox.reconnect(channel)
            self.tick()
        else:
            self.online.discard(channel)

    def dispatch(self, channel, envelope):
        if (self.closed or channel not in self.online or not envelope.managed_session
                or envelope.source != SOURCES[channel] or envelope.protocol != 'uul.ws/1.0'
                or not isinstance(envelope.payload, dict) or not self.transport.is_managed_channel(channel)):
            return
        handler = self.routes.get((envelope.type, envelope.topic))
        if handler:
            handler(channel, envelope.msg_id if envelope.type == 'command' else envelope.correlation_id, envelope.payload)
            self.tick()

    def send_with_result(self, channel, message):
        if channel not in self.online or not self.transport.is_managed_channel(channel):
            return False
        try:
            result = self.transport.send_envelope(channel, message)
        except (RuntimeError, TimeoutError) as exc:
            self.online.discard(channel)
            _LOG.warning('通道 %s 发送消息失败：%s', channel, exc)
            return False
        accepted = result if isinstance(result, bool) else bool(getattr(result, 'accepted', True))
        if not accepted:
            err_code = getattr(result, 'error_code', '')
            err_msg = getattr(result, 'error_message', '')
            _LOG.warning('通道 %s 拒绝发送消息（%s %s）', channel, err_code, err_msg)
            return result if hasattr(result, 'accepted') else False
        return result if hasattr(result, 'accepted') else True

    def send(self, channel, message):
        self.send_with_result(channel, message)

    def on_machine_alert(self, alert):
        if self.closed or not isinstance(alert, dict):
            return []
        if alert.get('trigger') != 'manual':
            return []
        if self.pack and self.pack.task:
            return []
        return self.alerts.report(
            alert,
            online_channels=self.online.copy(),
            is_managed=self.transport.is_managed_channel,
            send_fn=self.send_with_result,
        )

    def status(self, busy):
        self.refresh()
        self.tick()
        if self.pack and self.executor.available():
            for channel in self.online.copy():
                self.send(channel, dict(type='event', topic='pack.status', source='uul', payload={'busy': busy}))

    def tick(self):
        if self.pack:
            self.pack.check_delay()
        for channel in self.online.copy():
            self.outbox.flush(lambda message: self.send(channel, message), channel)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        self.transport.unsubscribe_inbound(self.inbound)
        self.transport.unsubscribe_status(self.states)
        for channel in SOURCES:
            self.transport.set_hello_fields(channel, {})
        if self.pack:
            self.executor.busy_changed.disconnect(self.status)
            if self._machine_alert_signal is not None:
                self._machine_alert_signal.disconnect(self.on_machine_alert)
                self._machine_alert_signal = None
            self.pack.close()
