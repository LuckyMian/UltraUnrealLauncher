"""任务登记、序号分配和待确认事件共用本机 SQLite 事务。"""
import json
import sqlite3
import time
from uuid import uuid4

CHANNEL = 'figgo_erp_dev'
PROD = 'figgo_erp_prod'


class Outbox:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        legacy = self.db.execute('PRAGMA table_info(tasks)').fetchall()
        if legacy and not any(col[1] == 'channel' for col in legacy):
            self.db.executescript('''
                BEGIN;
                ALTER TABLE tasks RENAME TO old_tasks;
                ALTER TABLE events RENAME TO old_events;
            ''')
        else:
            legacy = None
        self.db.execute('CREATE TABLE IF NOT EXISTS identity(id INTEGER PRIMARY KEY, machine TEXT)')
        self.db.execute('''CREATE TABLE IF NOT EXISTS tasks(channel TEXT, id TEXT, seq INTEGER DEFAULT 0,
            done INTEGER DEFAULT 0, PRIMARY KEY(channel,id))''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS events(channel TEXT, task TEXT, seq INTEGER,
            msg TEXT UNIQUE, payload TEXT, state TEXT DEFAULT 'pending', PRIMARY KEY(channel,task,seq))''')
        with self.db:
            if legacy:
                self.db.execute('INSERT INTO tasks SELECT ?,id,seq,done FROM old_tasks', (CHANNEL,))
                self.db.execute('INSERT INTO events SELECT ?,task,seq,msg,payload,state FROM old_events', (CHANNEL,))
                self.db.execute('DROP TABLE old_events')
                self.db.execute('DROP TABLE old_tasks')
            self.db.execute('INSERT OR IGNORE INTO identity VALUES(1,?)', (uuid4().hex,))
        self.machine = self.db.execute('SELECT machine FROM identity WHERE id=1').fetchone()[0]
        self.sent = {}
        for key in self.db.execute('SELECT channel,id FROM tasks WHERE done=0').fetchall():
            self.add(key, 'failed', step='自动打包', reason='启动器重启，原任务无法继续')

    def claim(self, key):
        if isinstance(key, str):
            key = (CHANNEL, key)
        with self.db:
            return bool(self.db.execute('INSERT OR IGNORE INTO tasks(channel,id) VALUES(?,?)', key).rowcount)

    def add(self, key, event, **data):
        if isinstance(key, str):
            key = (CHANNEL, key)
        channel, task = key
        done = event in ('rejected', 'failed', 'completed')
        with self.db:
            row = self.db.execute('UPDATE tasks SET seq=seq+1,done=? WHERE channel=? AND id=? AND done=0 RETURNING seq',
                                  (done, channel, task)).fetchone()
            if not row:
                return
            payload = dict(task_id=task, seq=row[0], event=event, **data)
            self.db.execute('INSERT INTO events(channel,task,seq,msg,payload) VALUES(?,?,?,?,?)',
                            (channel, task, row[0], uuid4().hex, json.dumps(payload, ensure_ascii=False)))

    def flush(self, send, channel=CHANNEL):
        now = time.monotonic()
        rows = self.db.execute('''SELECT task,msg,payload,state FROM events WHERE
            channel=? AND (task,seq) IN (SELECT task,min(seq) FROM events WHERE channel=? GROUP BY task)''',
            (channel, channel)).fetchall()
        for task, msg, payload, state in rows:
            if state != 'pending' or now < self.sent.get((channel, msg), 0):
                continue
            self.sent[channel, msg] = now + 10
            send(dict(type='event', topic='pack.event', source='uul', msg_id=msg,
                      correlation_id=task, payload=json.loads(payload)))

    def ack(self, channel, msg, data):
        status, seq = data.get('status'), data.get('seq')
        if type(seq) is not int or (channel, msg) not in self.sent:
            return
        with self.db:
            if status in ('ok', 'duplicate'):
                if self.db.execute('DELETE FROM events WHERE msg=? AND seq=?', (msg, seq)).rowcount:
                    self.sent.pop((channel, msg), None)
            elif status in ('invalid', 'unknown'):
                self.db.execute('UPDATE events SET state=? WHERE msg=? AND seq=?', (status, msg, seq))
            # out_of_order 保留队首，按超时重试，避免响应循环。

    def reconnect(self, channel):
        self.sent = {k: v for k, v in self.sent.items() if k[0] != channel}
        with self.db:
            self.db.execute("UPDATE events SET state='pending' WHERE channel=? AND state='unknown'", (channel,))
