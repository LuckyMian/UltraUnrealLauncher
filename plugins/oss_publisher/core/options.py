"""扫描参数和统一的取消/错误类型。"""
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
import threading
from typing import Callable


class ScanValidationError(ValueError):
    def __init__(self, message: str, code: str = 'ERR_INVALID_RELEASE', details=None):
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass
class ScanProgress:
    phase: str
    completed_files: int
    total_files: int
    hashed_bytes: int
    total_bytes: int
    current_path: str = ''


@dataclass
class ScanOptions:
    version: str = ""
    project_name: str = ''
    channel: str = 'stable'
    io_compression_format: str = ''
    workers: int = 0
    exclude_globs: list[str] = field(default_factory=list)
    include_readme: bool = False
    preserved_user_dirs: list[str] = field(default_factory=list)
    follow_symlinks: bool = False
    allow_remote_reused_artifacts: bool = False
    on_progress: Callable[[ScanProgress], None] | None = None
    cancel_event: threading.Event | None = None
    # Fixed timestamp injection for reproducible fixtures; normal jobs use UTC now.
    created_at: str = ''


EXCLUDED_DIRS = frozenset(p.lower() for p in ('.svn', '.git', '.github', '.vs', '.release-updater',
    'Cooked', 'Stage', 'Saved', 'Intermediate', 'DerivedDataCache', 'HotPack'))
EXCLUDED_FILES = frozenset(('thumbs.db', '.ds_store'))


def check_cancel(event):
    if event is not None and event.is_set():
        raise CancelledError('任务已取消')
