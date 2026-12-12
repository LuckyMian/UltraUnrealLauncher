"""受管通道的命令路由与连接生命周期。"""
from PySide6.QtCore import QObject, QTimer, Signal, Qt

from .commands.pack import PackCommand

from .event_outbox import CHANNEL, PROD

SOURCES = {CHANNEL: 'erp-dev', PROD: 'erp-prod'}


class SDK(QObject):
    received = Signal(str, object)
    changed = Signal(object)

    def __init__(self, transport, executor, outbox, parent=None):
        super().__init__(parent)
        self.transport = transport
        self.outbox = outbox
        self.executor = executor
        self.online = set()
        self.closed = False
        self.pack = PackCommand(executor, outbox) if executor else None
        self.routes = {('response', 'pack.ack'): outbox.ack}
        if self.pack:
            self.routes['command', 'pack.start'] = self.pack.start
            executor.busy_changed.connect(self.status)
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

    def send(self, channel, message):
        if channel in self.online and self.transport.is_managed_channel(channel):
            try:
                self.transport.send_envelope(channel, message)
            except (RuntimeError, TimeoutError):
                self.online.discard(channel)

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
        self.closed = True
        self.timer.stop()
        self.transport.unsubscribe_inbound(self.inbound)
        self.transport.unsubscribe_status(self.states)
        for channel in SOURCES:
            self.transport.set_hello_fields(channel, {})
        if self.pack:
            self.executor.busy_changed.disconnect(self.status)
            self.pack.close()
