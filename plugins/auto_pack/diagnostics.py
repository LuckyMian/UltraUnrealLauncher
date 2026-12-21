"""自动打包现场记录；写入失败不能阻断流水线。"""
import json
import logging
import re
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None


_LOG = logging.getLogger(__name__)


def redact(text):
    text = re.sub(r'(?i)\b(?:https?|svn)://[^\s]+', '<URL>', str(text))
    return re.sub(r'''(?i)((?:password|token|secret|access[_-]?key(?:id|secret)?|authorization)["']?[:=\s]+)[^\r\n]+''', r'\1***', text)


def sample(context=None):
    data = {'time': datetime.now().astimezone().isoformat(),
            'recent_logs': len(getattr(context, 'recent_logs', ()))}
    if psutil is None:
        return dict(data, error='缺少 psutil')
    try:
        proc = psutil.Process()
        data.update(pid=proc.pid, uptime_sec=int(time.time() - proc.create_time()), rss_bytes=proc.memory_info().rss,
                    available_bytes=psutil.virtual_memory().available, threads=proc.num_threads(),
                    handles=proc.num_handles() if hasattr(proc, 'num_handles') else proc.num_fds(),
                    children=[p.pid for p in proc.children(recursive=True)])
    except (OSError, psutil.Error) as exc:
        data['error'] = str(exc)
    return data


def heartbeat(root, context=None):
    try:
        folder = Path(root) / 'logs' / 'auto_pack'
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(folder / 'health.jsonl', maxBytes=2_000_000, backupCount=3, encoding='utf8')
        try:
            handler.emit(logging.LogRecord(__name__, logging.INFO, '', 0, json.dumps(sample(context)), (), None))
        finally:
            handler.close()
    except OSError:
        _LOG.warning('无法记录资源采样', exc_info=True)


class RunLog:
    def __init__(self, root, run_id):
        self.folder = Path(root) / 'logs' / 'auto_pack' / run_id

    def write(self, name, **fields):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            record = {'time': datetime.now().astimezone().isoformat(), **fields}
            with (self.folder / name).open('a', encoding='utf8') as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')
        except (OSError, ValueError, TypeError):
            _LOG.warning('无法写入打包诊断 %s', name, exc_info=True)


def retryable(result):
    if not result or result.get('ok') or any(result.get(k) for k in (
            'cancelled', 'locked', 'incomplete', 'local_changes', 'conflicts')):
        return False
    error = str(result.get('error', '')).lower()
    return result.get('timed_out') or any(s in error for s in (
        'timed out', 'timeout', 'connection reset', 'connection refused', 'connection aborted',
        '超时', '连接被重置', '拒绝连接', 'e730054', 'e730060', 'e730061', 'e120002'))
