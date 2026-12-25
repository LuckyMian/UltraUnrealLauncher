import re
import time
from urllib.parse import urlsplit

_TRACEBACK_RE = re.compile(r'(?is)\btraceback\s*\(most recent call last\):.*')
_URL_RE = re.compile(r'(?i)\b(?:https?|svn)://[^\s]+')
_SECRET_RE = re.compile(
    r'''(?i)((?:password|token|secret|access[_-]?key(?:id|secret)?|authorization)["']?[:=\s]+)[^\r\n]+'''
)
_USER_HOME_WIN_RE = re.compile(r'(?i)\b[a-z]:\\users\\[^\\\s]+', re.ASCII)
_USER_HOME_POSIX_RE = re.compile(r'(?i)/(?:home|users)/[^/\s]+', re.ASCII)


def sanitize_reason(text, max_len=240):
    """纯标准库二次脱敏并截断透传原因，严禁依赖其他业务插件。"""
    if text is None:
        return ''
    cleaned = str(text)
    if not cleaned.strip():
        return ''
    cleaned = _TRACEBACK_RE.sub('', cleaned)
    cleaned = _URL_RE.sub('<URL>', cleaned)
    cleaned = _SECRET_RE.sub(r'\1***', cleaned)
    cleaned = _USER_HOME_WIN_RE.sub('<USER_DIR>', cleaned)
    cleaned = _USER_HOME_POSIX_RE.sub('<USER_DIR>', cleaned)
    cleaned = re.sub(r'[\r\n\t]+', ' ', cleaned)
    cleaned = re.sub(r'\s{2,}', ' ', cleaned).strip()
    if max_len > 0 and len(cleaned) > max_len:
        if max_len == 1:
            return cleaned[:1]
        return cleaned[: max_len - 1].rstrip() + '…'
    return cleaned


def repository(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:https?|svn)://[\w.-]+(?::[0-9]+)?/[\w./-]+', value):
        raise ValueError('仓库地址格式无效')
    parsed = urlsplit(value.rstrip('/'))
    if not parsed.hostname or parsed.port == 0 or any(p in ('', '.', '..') for p in parsed.path[1:].split('/')):
        raise ValueError('仓库路径无效')
    return value.rstrip('/')


def seconds(value):
    return max(0, min(31536000, round(value)))


class PackCommand:
    milestones = {('EDITOR_BUILD', 'success'): 'editor_done', ('RUNTIME_BUILD', 'success'): 'runtime_done',
                  ('COOK', 'running'): 'cook_start', ('COOK', 'success'): 'cook_done'}

    def __init__(self, executor, outbox):
        self.executor = executor
        self.outbox = outbox
        self.task = None
        self.interval = None
        finished_signal = getattr(executor, 'finished_detail', None)
        if finished_signal is None:
            finished_signal = executor.finished
        self.bindings = [(executor.step, self.step), (executor.estimate, self.revise),
                         (finished_signal, self.finish)]
        for signal, handler in self.bindings:
            signal.connect(handler)

    def close(self):
        for signal, handler in self.bindings:
            signal.disconnect(handler)

    def start(self, channel, msg_id, data):
        key = (channel, msg_id)
        if not re.fullmatch('[0-9a-f]{32}', msg_id) or not self.outbox.claim(key):
            return
        if self.task or self.executor.busy:
            self.outbox.add(key, 'rejected', reason='本机正在打包或暂停中')
            return
        try:
            if (set(data) != {'task_id', 'project_id', 'project_name', 'svn_url', 'publish_online'}
                    or data['task_id'] != msg_id or type(data['publish_online']) is not bool
                    or not isinstance(data['project_id'], str) or not data['project_id'].strip()
                    or not isinstance(data['project_name'], str)):
                raise ValueError('参数无效')
            url = repository(data['svn_url'])
            if not self.executor.available():
                raise ValueError('打包依赖缺失')
            preset, config, total = self.executor.prepare(url, data['publish_online'])
            self.total = seconds(total)
        except Exception:
            self.outbox.add(key, 'rejected', reason='请检查任务参数、SVN 地址及打包配置')
            return
        self.task = key
        self.started = time.monotonic()
        self.reported = set()
        try:
            started = self.executor.try_start(preset, config)
        except Exception:
            started = False
        if not started:
            self.task = None
            self.outbox.add(key, 'rejected', reason='本机忙碌或流水线无法启动')
            return
        self.outbox.add(key, 'estimate', total_sec=self.total)

    def revise(self, total):
        if self.task and seconds(total) != self.total:
            self.total = seconds(total)
            self.outbox.add(self.task, 'revised', total_sec=self.total)

    def step(self, name, label, status, details):
        if not self.task:
            return
        self.check_delay()
        self.interval = None
        if status == 'running':
            self.interval = (label, details.get('started_at') or time.monotonic(), details.get('planned_seconds') or 0)
        if name == 'COOK':
            if 'cook_skipped' in self.reported:
                return
            if status == 'skipped' and not self.reported.intersection({'cook_start', 'cook_done'}):
                self.outbox.add(self.task, 'cook_skipped', reason='本次无需单独执行自动 Cook')
                self.reported.add('cook_skipped')
                return
        event = self.milestones.get((name, status))
        if event and event not in self.reported:
            self.outbox.add(self.task, event, step=label)
            self.reported.add(event)

    def check_delay(self):
        if self.interval:
            label, start, budget = self.interval
            over = time.monotonic() - start - budget
            if over >= max(300, budget * 0.3):
                self.interval = None
                self.outbox.add(self.task, 'delay', step=label, delay_sec=seconds(over))

    def finish(self, status, label, reason=''):
        if not self.task:
            return
        self.check_delay()
        self.interval = None
        clean = sanitize_reason(reason)
        if status == 'paused':
            self.outbox.add(self.task, 'interrupted', step=label, reason=clean or '请在打包机检查并继续任务')
            return
        if status == 'success':
            self.outbox.add(self.task, 'completed', elapsed_sec=seconds(time.monotonic() - self.started))
        else:
            self.outbox.add(self.task, 'failed', step=label, reason=clean or '任务失败或已取消，请检查打包机日志')
        self.task = None
