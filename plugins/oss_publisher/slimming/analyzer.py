"""项目目录体积分析与四大瘦身分类归类。"""

from __future__ import annotations

from concurrent.futures import CancelledError
import os
from pathlib import Path
import threading

from .models import (
    CAT_PROJECT_CONTENT,
    CAT_RELEASE,
    CAT_SAVED,
    CAT_SVN_META,
    CORE_PROJECT_DIRS,
    SlimCategoryItem,
    SlimError,
    SlimScanResult,
    normalize_path_key,
)


def validate_safe_project_root(project_root: str | Path) -> Path:
    raw = str(project_root or '').strip()
    if not raw:
        raise SlimError('请先选择或配置 UE 工程根目录。', 'ERR_INVALID_ARGS')
    path = Path(raw).resolve()
    if path.parent == path:
        raise SlimError(f'出于安全保护，禁止对磁盘根目录执行操作：{path}', 'ERR_UNSAFE_PATH')
    return path


def resolve_release_dir(project_root: Path, release_dir: str = '') -> Path:
    raw = str(release_dir or '').strip()
    if raw:
        return Path(raw).resolve()
    return (project_root / 'release').resolve()


def is_subpath(child: Path, parent: Path) -> bool:
    child_key = normalize_path_key(child)
    parent_key = normalize_path_key(parent)
    if not child_key or not parent_key:
        return False
    if child_key == parent_key:
        return True
    sep = os.sep
    return child_key.startswith(parent_key.rstrip(sep) + sep)


def _measure_path(
    target: Path,
    *,
    exclude_key: str = '',
    cancel_event: threading.Event | None = None,
) -> tuple[int, int]:
    """统计文件或目录体积（字节）与文件数，支持排除指定子目录与取消。"""
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    target_key = normalize_path_key(target)
    if exclude_key and target_key == exclude_key:
        return 0, 0
    try:
        if target.is_symlink():
            return 0, 0
        if target.is_file():
            return target.stat().st_size, 1
        if not target.is_dir():
            return 0, 0
    except OSError:
        return 0, 0

    total_size = 0
    total_files = 0
    stack = [str(target)]
    while stack:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if cancel_event is not None and cancel_event.is_set():
                        raise CancelledError()
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if exclude_key and normalize_path_key(entry.path) == exclude_key:
                                continue
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_size += entry.stat(follow_symlinks=False).st_size
                            total_files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_size, total_files


def measure_dir_bytes(path: str | Path, cancel_event: threading.Event | None = None) -> int:
    size, _ = _measure_path(Path(path), cancel_event=cancel_event)
    return size


def _summarize_names(paths: list[str], fallback: str) -> str:
    if not paths:
        return fallback
    names = [Path(p).name for p in paths]
    if len(names) <= 5:
        return '、'.join(names)
    return '、'.join(names[:5]) + f' 等 {len(names)} 项'


def analyze_project(
    project_root: str | Path,
    release_dir: str = '',
    *,
    cancel_event: threading.Event | None = None,
) -> SlimScanResult:
    """扫描项目目录，将内容严格划分为 Saved / release / Content+核心 / .svn 四类。"""
    root = validate_safe_project_root(project_root)
    rel_dir = resolve_release_dir(root, release_dir)
    rel_key = normalize_path_key(rel_dir)
    rel_inside_root = is_subpath(rel_dir, root) and normalize_path_key(rel_dir) != normalize_path_key(root)

    project_exists = root.is_dir()
    has_svn = (root / '.svn').is_dir() if project_exists else False
    has_git = (root / '.git').exists() if project_exists else False
    vcs_type = 'svn' if has_svn else ('git' if has_git else 'none')

    saved_paths: list[str] = []
    content_paths: list[str] = []
    svn_paths: list[str] = []
    release_paths: list[str] = []

    if project_exists:
        try:
            with os.scandir(root) as entries:
                sorted_entries = sorted(entries, key=lambda e: e.name.casefold())
        except OSError as exc:
            raise SlimError(f'无法读取项目目录 {root}：{exc}', 'ERR_IO') from exc

        for entry in sorted_entries:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            name_lower = entry.name.casefold()
            entry_path = Path(entry.path)
            entry_key = normalize_path_key(entry_path)

            if name_lower == '.svn':
                svn_paths.append(str(entry_path))
                continue
            if name_lower == '.git':
                # Git 暂不处理，绝不归入 Saved 误删
                continue
            if rel_inside_root and entry_key == rel_key:
                release_paths.append(str(entry_path))
                continue

            is_dir = entry.is_dir(follow_symlinks=False)
            if (is_dir and name_lower in CORE_PROJECT_DIRS) or (not is_dir and name_lower.endswith('.uproject')):
                content_paths.append(str(entry_path))
            else:
                saved_paths.append(str(entry_path))

    # 若 release_dir 存在但不在 root 的直接子项中（例如嵌套在子目录或位于外部），单独加入 release_paths
    if not release_paths and rel_dir.exists() and normalize_path_key(rel_dir) != normalize_path_key(root):
        release_paths.append(str(rel_dir))

    exclude_for_others = rel_key if rel_inside_root else ''

    def _build_item(
        cat_id: str,
        label: str,
        paths: list[str],
        default_checked: bool,
        risk_note: str,
        empty_summary: str,
        exclude_release: bool = False,
    ) -> SlimCategoryItem:
        total_size = 0
        total_files = 0
        for p in paths:
            s, f = _measure_path(
                Path(p),
                exclude_key=exclude_for_others if exclude_release else '',
                cancel_event=cancel_event,
            )
            total_size += s
            total_files += f
        return SlimCategoryItem(
            id=cat_id,
            label=label,
            paths=paths,
            summary=_summarize_names(paths, empty_summary),
            size_bytes=total_size,
            file_count=total_files,
            default_checked=default_checked,
            risk_note=risk_note,
            exists=bool(paths),
        )

    categories = [
        _build_item(
            CAT_SAVED,
            'Saved（含 Cook 与编译缓存）',
            saved_paths,
            default_checked=True,
            risk_note='Cook 缓存已在 Zen Server 中，Intermediate / Binaries 等可随时重建，安全可删',
            empty_summary='（当前无缓存目录）',
            exclude_release=True,
        ),
        _build_item(
            CAT_RELEASE,
            'release（发布产物目录）',
            release_paths,
            default_checked=False,
            risk_note='release 需提交至 SVN 仓库；删除前将强制硬拦截检查是否已全部提交',
            empty_summary=f'（不存在：{rel_dir.name}）',
            exclude_release=False,
        ),
        _build_item(
            CAT_PROJECT_CONTENT,
            'Content + 其他核心项目内容',
            content_paths,
            default_checked=False,
            risk_note='仅含 Config / Content / Source / Plugins / *.uproject；删前强制检查 SVN 干净',
            empty_summary='（当前无核心项目内容）',
            exclude_release=True,
        ),
        _build_item(
            CAT_SVN_META,
            '.svn（版本库元数据）',
            svn_paths,
            default_checked=False,
            risk_note='删除后释放约一份项目体积，但再次还原需重新 checkout；删前自动记录 SVN 地址',
            empty_summary='（当前无 .svn 目录）',
            exclude_release=False,
        ),
    ]

    total_bytes = sum(c.size_bytes for c in categories)
    return SlimScanResult(
        project_root=str(root),
        release_dir=str(rel_dir),
        project_exists=project_exists,
        vcs_type=vcs_type,
        has_svn_meta=has_svn,
        categories=categories,
        total_bytes=total_bytes,
    )
