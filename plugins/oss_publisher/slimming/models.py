"""项目瘦身核心数据结构与常量定义。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import os
from pathlib import Path
from typing import Any

CAT_SAVED = 'saved'
CAT_RELEASE = 'release'
CAT_PROJECT_CONTENT = 'project_content'
CAT_SVN_META = 'svn_meta'

ALL_CATEGORIES = (CAT_SAVED, CAT_RELEASE, CAT_PROJECT_CONTENT, CAT_SVN_META)

# 严格按需求约定：仅 Config / Content / Source / Plugins 目录与 *.uproject 属于非 Saved 的核心项目内容
CORE_PROJECT_DIRS = frozenset({'config', 'content', 'source', 'plugins'})


class SlimError(RuntimeError):
    """带错误码和详情的瘦身业务异常，兼容 worker.error_event。"""

    def __init__(self, message: str, code: str = 'ERR_SLIM', details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


def normalize_path_key(path: str | Path) -> str:
    raw = str(path or '').strip()
    if not raw:
        return ''
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(os.path.normpath(resolved))


def make_record_id(path: str | Path) -> str:
    key = normalize_path_key(path)
    return hashlib.sha1(key.encode('utf-8')).hexdigest()[:16] if key else ''


def format_bytes(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1024.0 or unit == 'TB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.2f} {unit}'
        value /= 1024.0
    return f'{value:.2f} TB'


@dataclass
class SlimCategoryItem:
    id: str
    label: str
    paths: list[str] = field(default_factory=list)
    summary: str = ''
    size_bytes: int = 0
    file_count: int = 0
    default_checked: bool = False
    risk_note: str = ''
    exists: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SlimCategoryItem':
        return cls(
            id=str(data.get('id', '')),
            label=str(data.get('label', '')),
            paths=[str(p) for p in data.get('paths', [])],
            summary=str(data.get('summary', '')),
            size_bytes=int(data.get('size_bytes', 0)),
            file_count=int(data.get('file_count', 0)),
            default_checked=bool(data.get('default_checked', False)),
            risk_note=str(data.get('risk_note', '')),
            exists=bool(data.get('exists', False)),
        )


@dataclass
class SlimScanResult:
    project_root: str
    release_dir: str
    project_exists: bool
    vcs_type: str = 'none'
    has_svn_meta: bool = False
    categories: list[SlimCategoryItem] = field(default_factory=list)
    total_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            'project_root': self.project_root,
            'release_dir': self.release_dir,
            'project_exists': self.project_exists,
            'vcs_type': self.vcs_type,
            'has_svn_meta': self.has_svn_meta,
            'categories': [c.to_dict() for c in self.categories],
            'total_bytes': self.total_bytes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SlimScanResult':
        return cls(
            project_root=str(data.get('project_root', '')),
            release_dir=str(data.get('release_dir', '')),
            project_exists=bool(data.get('project_exists', False)),
            vcs_type=str(data.get('vcs_type', 'none')),
            has_svn_meta=bool(data.get('has_svn_meta', False)),
            categories=[SlimCategoryItem.from_dict(x) for x in data.get('categories', [])],
            total_bytes=int(data.get('total_bytes', 0)),
        )


@dataclass
class SvnDirtyItem:
    path: str
    full_path: str
    status: str
    status_label: str
    in_release: bool = False
    wc_locked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SvnDirtyItem':
        return cls(
            path=str(data.get('path', '')),
            full_path=str(data.get('full_path', '')),
            status=str(data.get('status', '')),
            status_label=str(data.get('status_label', '')),
            in_release=bool(data.get('in_release', False)),
            wc_locked=bool(data.get('wc_locked', False)),
        )


@dataclass
class SvnCheckReport:
    vcs_type: str = 'none'
    svn_exe: str = ''
    wc_root: str = ''
    svn_url: str = ''
    repo_root: str = ''
    revision: str = ''
    release_wc_root: str = ''
    release_svn_url: str = ''
    clean: bool = False
    locked: bool = False
    dirty_items: list[SvnDirtyItem] = field(default_factory=list)
    release_dirty_count: int = 0
    error: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'vcs_type': self.vcs_type,
            'svn_exe': self.svn_exe,
            'wc_root': self.wc_root,
            'svn_url': self.svn_url,
            'repo_root': self.repo_root,
            'revision': self.revision,
            'release_wc_root': self.release_wc_root,
            'release_svn_url': self.release_svn_url,
            'clean': self.clean,
            'locked': self.locked,
            'dirty_items': [item.to_dict() for item in self.dirty_items],
            'release_dirty_count': self.release_dirty_count,
            'error': self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SvnCheckReport':
        return cls(
            vcs_type=str(data.get('vcs_type', 'none')),
            svn_exe=str(data.get('svn_exe', '')),
            wc_root=str(data.get('wc_root', '')),
            svn_url=str(data.get('svn_url', '')),
            repo_root=str(data.get('repo_root', '')),
            revision=str(data.get('revision', '')),
            release_wc_root=str(data.get('release_wc_root', '')),
            release_svn_url=str(data.get('release_svn_url', '')),
            clean=bool(data.get('clean', False)),
            locked=bool(data.get('locked', False)),
            dirty_items=[SvnDirtyItem.from_dict(x) for x in data.get('dirty_items', [])],
            release_dirty_count=int(data.get('release_dirty_count', 0)),
            error=str(data.get('error', '')),
        )


@dataclass
class SlimRecord:
    id: str
    project_name: str
    local_project_root: str
    release_dir: str = ''
    preset_id: str = ''
    vcs_type: str = 'svn'
    svn_url: str = ''
    svn_repo_root: str = ''
    release_svn_url: str = ''
    last_revision: str = ''
    last_slim_at: str = ''
    last_deleted_categories: list[str] = field(default_factory=list)
    last_freed_bytes: int = 0
    manifest_backup_path: str = ''
    last_manifest_version: str = ''

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SlimRecord':
        return cls(
            id=str(data.get('id', '')),
            project_name=str(data.get('project_name', '')),
            local_project_root=str(data.get('local_project_root', '')),
            release_dir=str(data.get('release_dir', '')),
            preset_id=str(data.get('preset_id', '')),
            vcs_type=str(data.get('vcs_type', 'svn')),
            svn_url=str(data.get('svn_url', '')),
            svn_repo_root=str(data.get('svn_repo_root', '')),
            release_svn_url=str(data.get('release_svn_url', '')),
            last_revision=str(data.get('last_revision', '')),
            last_slim_at=str(data.get('last_slim_at', '')),
            last_deleted_categories=[str(c) for c in data.get('last_deleted_categories', [])],
            last_freed_bytes=int(data.get('last_freed_bytes', 0)),
            manifest_backup_path=str(data.get('manifest_backup_path', '')),
            last_manifest_version=str(data.get('last_manifest_version', '')),
        )
