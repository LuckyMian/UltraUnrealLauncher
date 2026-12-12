"""受管通道的命令路由与连接生命周期。"""
from PySide6.QtCore import QObject, QTimer, Signal, Qt

from .commands.pack import PackCommand

CHANNEL = 'figgo_erp_dev'


class SDK(QObject):
    received = Signal(str, object)
    changed = Signal(object)

    def __init__(self, transport, executor, outbox, allowed, parent=None):
        super().__init__(parent)
        self.transport = transport
        self.outbox = outbox
        self.executor = executor
        self.online = False
        self.closed = False
        self.pack = PackCommand(executor, outbox, allowed) if executor else None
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
        if self.pack and self.pack.allowed and self.executor.available():
            fields.update(pack_version=1, busy=self.executor.busy)
        self.transport.set_hello_fields(CHANNEL, fields)

    def connection(self, snapshot):
        if self.closed or snapshot.channel_id != CHANNEL:
            return
        self.online = snapshot.state.value == 'connected' and self.transport.is_managed_channel(CHANNEL)
        if self.online:
            self.outbox.reconnect()
            self.tick()

    def dispatch(self, channel, envelope):
        if (self.closed or not self.online or channel != CHANNEL or not envelope.managed_session
                or envelope.source != 'erp-dev' or envelope.protocol != 'uul.ws/1.0'
                or not isinstance(envelope.payload, dict) or not self.transport.is_managed_channel(channel)):
            return
        handler = self.routes.get((envelope.type, envelope.topic))
        if handler:
            handler(envelope.msg_id if envelope.type == 'command' else envelope.correlation_id, envelope.payload)
            self.tick()

    def send(self, message):
        if self.online and self.transport.is_managed_channel(CHANNEL):
            try:
                self.transport.send_envelope(CHANNEL, message)
            except (RuntimeError, TimeoutError):
                self.online = False

    def status(self, busy):
        self.refresh()
        self.tick()
        if self.pack and self.pack.allowed and self.executor.available():
            self.send(dict(type='event', topic='pack.status', source='uul', payload={'busy': busy}))

    def tick(self):
        if self.pack:
            self.pack.check_delay()
        if self.online:
            self.outbox.flush(self.send)

    def close(self):
        self.closed = True
        self.timer.stop()
        self.transport.unsubscribe_inbound(self.inbound)
        self.transport.unsubscribe_status(self.states)
        self.transport.set_hello_fields(CHANNEL, {})
        if self.pack:
            self.executor.busy_changed.disconnect(self.status)
            self.pack.close()
