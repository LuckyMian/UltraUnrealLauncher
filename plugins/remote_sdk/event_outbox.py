"""任务登记、序号分配和待确认事件共用本机 SQLite 事务。"""
import json
import sqlite3
import time
from uuid import uuid4


class Outbox:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS identity(id INTEGER PRIMARY KEY, machine TEXT);
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, seq INTEGER DEFAULT 0, done INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events(task TEXT, seq INTEGER, msg TEXT UNIQUE, payload TEXT,
                state TEXT DEFAULT 'pending', PRIMARY KEY(task, seq));
        ''')
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO identity VALUES(1,?)', (uuid4().hex,))
        self.machine = self.db.execute('SELECT machine FROM identity WHERE id=1').fetchone()[0]
        self.sent = {}
        for task, in self.db.execute('SELECT id FROM tasks WHERE done=0').fetchall():
            self.add(task, 'failed', step='自动打包', reason='启动器重启，原任务无法继续')

    def claim(self, task):
        with self.db:
            return bool(self.db.execute('INSERT OR IGNORE INTO tasks(id) VALUES(?)', (task,)).rowcount)

    def add(self, task, event, **data):
        done = event in ('rejected', 'failed', 'completed')
        with self.db:
            row = self.db.execute('UPDATE tasks SET seq=seq+1,done=? WHERE id=? AND done=0 RETURNING seq',
                                  (done, task)).fetchone()
            if not row:
                return
            payload = dict(task_id=task, seq=row[0], event=event, **data)
            self.db.execute('INSERT INTO events(task,seq,msg,payload) VALUES(?,?,?,?)',
                            (task, row[0], uuid4().hex, json.dumps(payload, ensure_ascii=False)))

    def flush(self, send):
        now = time.monotonic()
        rows = self.db.execute('''SELECT task,msg,payload,state FROM events WHERE
            (task,seq) IN (SELECT task,min(seq) FROM events GROUP BY task)''').fetchall()
        for task, msg, payload, state in rows:
            if state != 'pending' or now < self.sent.get(msg, 0):
                continue
            self.sent[msg] = now + 10
            send(dict(type='event', topic='pack.event', source='uul', msg_id=msg,
                      correlation_id=task, payload=json.loads(payload)))

    def ack(self, msg, data):
        status, seq = data.get('status'), data.get('seq')
        if type(seq) is not int or msg not in self.sent:
            return
        with self.db:
            if status in ('ok', 'duplicate'):
                if self.db.execute('DELETE FROM events WHERE msg=? AND seq=?', (msg, seq)).rowcount:
                    self.sent.pop(msg, None)
            elif status in ('invalid', 'unknown'):
                self.db.execute('UPDATE events SET state=? WHERE msg=? AND seq=?', (status, msg, seq))
            # out_of_order 保留队首，按超时重试，避免响应循环。

    def reconnect(self):
        self.sent.clear()
        with self.db:
            self.db.execute("UPDATE events SET state='pending' WHERE state='unknown'")
