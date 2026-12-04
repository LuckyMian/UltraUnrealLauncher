"""项目瘦身 VCS 后端抽象与 SVN 实现（无跨插件硬导入，预留 Git 扩展点）。"""

from __future__ import annotations

from concurrent.futures import CancelledError
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Callable
import xml.etree.ElementTree as ET

from .analyzer import is_subpath, measure_dir_bytes, resolve_release_dir
from .models import CORE_PROJECT_DIRS, SlimError, SvnCheckReport, SvnDirtyItem, normalize_path_key

SVN_STATUS_LABELS = {
    'modified': '已修改 (M)',
    'added': '已新增 (A)',
    'deleted': '已删除 (D)',
    'replaced': '已替换 (R)',
    'conflicted': '冲突 (C)',
    'unversioned': '未纳入版本控制 (?)',
    'missing': '本地缺失 (!)',
    'obstructed': '类型阻塞 (~)',
    'incomplete': '不完整',
    'locked': '工作副本已锁定',
}

COMMON_SVN_PATHS = (
    r'C:\Program Files\TortoiseSVN\bin\svn.exe',
    r'C:\Program Files\SlikSvn\bin\svn.exe',
    r'C:\Program Files (x86)\Subversion\bin\svn.exe',
    r'C:\Program Files (x86)\SlikSvn\bin\svn.exe',
)


def _load_saved_svn_path() -> str:
    """只读读取共享工具配置 vcs_tools.json，不依赖 vcs_manager 模块。"""
    local_app = os.environ.get('LOCALAPPDATA')
    candidates = []
    if local_app:
        candidates.append(Path(local_app) / 'UltraUnrealLauncher' / 'vcs_tools.json')
    candidates.append(Path.home() / '.local' / 'share' / 'UltraUnrealLauncher' / 'vcs_tools.json')
    for cfg_path in candidates:
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                val = str(data.get('svn_path') or '').strip()
                if val and Path(val).is_file():
                    return val
        except (OSError, ValueError):
            continue
    return ''


def find_svn_executable(custom_path: str = '') -> str:
    """独立探测本机 svn.exe，不依赖 vcs_manager 插件是否存在。"""
    for candidate in (custom_path, _load_saved_svn_path()):
        raw = str(candidate or '').strip().strip('"')
        if raw and Path(raw).is_file():
            return str(Path(raw))
    which = shutil.which('svn')
    if which:
        return which
    for path_str in COMMON_SVN_PATHS:
        if Path(path_str).is_file():
            return path_str
    return ''


def _decode_bytes(raw: bytes) -> str:
    for enc in ('utf-8', 'gbk', 'mbcs'):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode('utf-8', errors='replace')


def run_svn_command(
    svn_exe: str,
    args: list[str],
    *,
    cwd: str | Path | None = None,
    emit: Callable[[dict], None] | None = None,
    cancel_event: threading.Event | None = None,
    stream_output: bool = False,
) -> tuple[int, str, str]:
    """执行 svn 子进程，支持实时日志流与协作取消。"""
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    cmd = [svn_exe, *args]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    if stream_output and emit is not None:
        emit({'event': 'log', 'level': 'info', 'message': f'执行命令：{" ".join(cmd)}'})
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def _pump(stream, bucket: list[bytes], level: str) -> None:
        if stream is None:
            return
        while True:
            line = stream.readline()
            if not line:
                break
            bucket.append(line)
            if stream_output and emit is not None:
                text = _decode_bytes(line).rstrip('\r\n')
                if text:
                    emit({'event': 'log', 'level': level, 'message': text})

    t_out = threading.Thread(target=_pump, args=(proc.stdout, stdout_chunks, 'info'), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, stderr_chunks, 'warning'), daemon=True)
    t_out.start()
    t_err.start()

    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise CancelledError()
        t_out.join(timeout=0.05)

    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    stdout_text = _decode_bytes(b''.join(stdout_chunks))
    stderr_text = _decode_bytes(b''.join(stderr_chunks))
    return int(proc.returncode or 0), stdout_text, stderr_text


def parse_svn_version(version_text: str) -> tuple[int, int, int]:
    match = re.search(r'(\d+)\.(\d+)(?:\.(\d+))?', version_text or '')
    if not match:
        return (0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def parse_svn_info_xml(xml_text: str) -> dict[str, str]:
    result = {'wc_root': '', 'url': '', 'repo_root': '', 'revision': ''}
    if not xml_text.strip():
        return result
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return result
    entry = root.find('entry')
    if entry is None:
        return result
    result['revision'] = str(entry.attrib.get('revision', ''))
    url_el = entry.find('url')
    if url_el is not None and url_el.text:
        result['url'] = url_el.text.strip()
    repo_root_el = entry.find('repository/root')
    if repo_root_el is not None and repo_root_el.text:
        result['repo_root'] = repo_root_el.text.strip()
    wc_root_el = entry.find('wc-info/wcroot-abspath')
    if wc_root_el is not None and wc_root_el.text:
        result['wc_root'] = wc_root_el.text.strip()
    return result


PLUGIN_CACHE_DIRS = frozenset({'intermediate', 'binaries', 'saved', 'deriveddatacache'})


def classify_svn_commit_error(error_text: str) -> str:
    """根据 svn commit / add / cleanup 错误输出归类失败原因。"""
    text = (error_text or '').casefold()
    if any(token in text for token in ('e170004', 'e155011', 'e160028', 'out of date')):
        return 'out_of_date'
    if any(token in text for token in ('e155015', 'remains in conflict', 'conflict')):
        return 'conflict'
    if any(token in text for token in ('e155004', 'working copy locked', "run 'svn cleanup'")):
        return 'locked'
    return 'commit_failed'


def _is_core_or_release_path(full_path: Path, project_root: Path, release_dir: Path) -> tuple[bool, bool]:
    """返回 (in_release, is_relevant_for_unversioned)。"""
    in_release = is_subpath(full_path, release_dir)
    if in_release:
        return True, True
    try:
        rel = full_path.resolve().relative_to(project_root.resolve())
    except ValueError:
        return False, False
    if not rel.parts:
        return False, False
    top = rel.parts[0].casefold()
    if top == 'plugins' and len(rel.parts) >= 3 and rel.parts[2].casefold() in PLUGIN_CACHE_DIRS:
        return False, False
    if top in CORE_PROJECT_DIRS:
        return False, True
    if len(rel.parts) == 1 and top.endswith('.uproject'):
        return False, True
    return False, False


def parse_svn_status_xml(
    xml_text: str,
    base_dir: Path,
    project_root: Path,
    release_dir: Path,
    *,
    force_in_release: bool = False,
) -> tuple[list[SvnDirtyItem], bool]:
    """解析 svn status --xml，返回 (dirty_items, has_locked)。"""
    items: list[SvnDirtyItem] = []
    has_locked = False
    if not xml_text.strip():
        return items, has_locked
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise SlimError(f'解析 svn status XML 失败：{exc}', 'ERR_SVN_PARSE') from exc

    for entry in root.findall('.//entry'):
        raw_path = entry.attrib.get('path', '').strip()
        if not raw_path:
            continue
        full_path = Path(raw_path)
        if not full_path.is_absolute():
            full_path = (base_dir / raw_path).resolve()
        else:
            full_path = full_path.resolve()

        wc = entry.find('wc-status')
        if wc is None:
            continue
        item_status = wc.attrib.get('item', 'none')
        props_status = wc.attrib.get('props', 'none')
        wc_locked = wc.attrib.get('wc-locked', 'false').lower() == 'true'
        tree_conflicted = wc.attrib.get('tree-conflicted', 'false').lower() == 'true'

        if wc_locked:
            has_locked = True

        in_release, relevant_unversioned = _is_core_or_release_path(full_path, project_root, release_dir)
        if force_in_release:
            in_release = True
            relevant_unversioned = True

        # 已忽略或外部引用不阻塞瘦身
        if item_status in ('ignored', 'external'):
            continue

        is_tracked_dirty = (
            item_status in {'modified', 'added', 'deleted', 'replaced', 'conflicted', 'missing', 'obstructed', 'incomplete'}
            or props_status in {'modified', 'conflicted'}
            or tree_conflicted
        )
        is_unversioned_dirty = item_status == 'unversioned' and relevant_unversioned

        if not (is_tracked_dirty or is_unversioned_dirty or wc_locked):
            continue

        status_key = 'conflicted' if tree_conflicted else (item_status if item_status not in ('normal', 'none') else ('locked' if wc_locked else props_status))
        label = SVN_STATUS_LABELS.get(status_key, status_key)
        if props_status in {'modified', 'conflicted'} and item_status in ('normal', 'none'):
            label = '属性冲突' if props_status == 'conflicted' else '属性已修改'

        try:
            rel_display = str(full_path.relative_to(project_root.resolve()))
        except ValueError:
            rel_display = str(full_path)

        items.append(
            SvnDirtyItem(
                path=rel_display,
                full_path=str(full_path),
                status=status_key,
                status_label=label,
                in_release=in_release,
                wc_locked=wc_locked,
            )
        )
    return items, has_locked


class VcsSlimBackend:
    """VCS 瘦身后端抽象基类（预留 Git 扩展点）。"""

    vcs_name = 'none'

    def check_status(
        self,
        project_root: Path,
        release_dir: Path,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SvnCheckReport:
        raise NotImplementedError


class SvnSlimBackend(VcsSlimBackend):
    """SVN 项目瘦身后端：预检、自动提交、Cleanup 瘦身、双模式还原。"""

    vcs_name = 'svn'

    def __init__(self, svn_exe: str = '') -> None:
        self.svn_exe = find_svn_executable(svn_exe)

    def _require_svn(self) -> str:
        if not self.svn_exe:
            self.svn_exe = find_svn_executable()
        if not self.svn_exe:
            raise SlimError(
                '未找到 svn.exe 命令行工具。请先在「版本控制」插件中安装/配置 SlikSVN 或 TortoiseSVN 命令行工具。',
                'ERR_SVN_NOT_FOUND',
            )
        return self.svn_exe

    def get_version(self, cancel_event: threading.Event | None = None) -> tuple[int, int, int]:
        svn_exe = self._require_svn()
        code, out, _ = run_svn_command(svn_exe, ['--version', '--quiet'], cancel_event=cancel_event)
        return parse_svn_version(out) if code == 0 else (0, 0, 0)

    def get_info(self, target_dir: Path, cancel_event: threading.Event | None = None) -> dict[str, str]:
        svn_exe = self._require_svn()
        code, out, err = run_svn_command(
            svn_exe,
            ['info', '--xml', '--non-interactive', str(target_dir)],
            cancel_event=cancel_event,
        )
        if code != 0:
            raise SlimError(f'获取 SVN 信息失败：{err.strip() or out.strip()}', 'ERR_SVN_INFO')
        return parse_svn_info_xml(out)

    def check_status(
        self,
        project_root: Path,
        release_dir: Path,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SvnCheckReport:
        if not project_root.is_dir():
            return SvnCheckReport(vcs_type='none', error=f'项目目录不存在：{project_root}')

        has_svn = (project_root / '.svn').is_dir()
        has_git = (project_root / '.git').exists()
        if not has_svn:
            if has_git:
                return SvnCheckReport(
                    vcs_type='git',
                    error='检测到 Git 仓库：Git 项目瘦身检查暂未实现，本期仅支持 SVN 仓库。',
                )
            return SvnCheckReport(
                vcs_type='none',
                error='当前项目目录未检测到 .svn 仓库。',
            )

        svn_exe = self._require_svn()
        info = self.get_info(project_root, cancel_event=cancel_event)
        code, out, err = run_svn_command(
            svn_exe,
            ['status', '--xml', '--non-interactive', str(project_root)],
            cancel_event=cancel_event,
        )
        if code != 0:
            raise SlimError(f'执行 svn status 失败：{err.strip() or out.strip()}', 'ERR_SVN_STATUS')

        dirty_items, has_locked = parse_svn_status_xml(out, project_root, project_root, release_dir)

        # 若 release_dir 位于 project_root 外部且本身是独立 SVN 工作副本，也一并检查
        release_wc_root = ''
        release_svn_url = ''
        if (
            release_dir.is_dir()
            and not is_subpath(release_dir, project_root)
            and (release_dir / '.svn').is_dir()
        ):
            rel_info = self.get_info(release_dir, cancel_event=cancel_event)
            release_wc_root = rel_info.get('wc_root') or str(release_dir)
            release_svn_url = rel_info.get('url', '')
            rel_code, rel_out, rel_err = run_svn_command(
                svn_exe,
                ['status', '--xml', '--non-interactive', str(release_dir)],
                cancel_event=cancel_event,
            )
            if rel_code != 0:
                raise SlimError(f'检查独立 release SVN 状态失败：{rel_err.strip() or rel_out.strip()}', 'ERR_SVN_STATUS')
            rel_dirty, rel_locked = parse_svn_status_xml(
                rel_out, release_dir, project_root, release_dir, force_in_release=True
            )
            dirty_items.extend(rel_dirty)
            has_locked = has_locked or rel_locked

        release_dirty_count = sum(1 for item in dirty_items if item.in_release)
        return SvnCheckReport(
            vcs_type='svn',
            svn_exe=svn_exe,
            wc_root=info.get('wc_root') or str(project_root),
            svn_url=info.get('url', ''),
            repo_root=info.get('repo_root', ''),
            revision=info.get('revision', ''),
            release_wc_root=release_wc_root,
            release_svn_url=release_svn_url,
            clean=(len(dirty_items) == 0 and not has_locked),
            locked=has_locked,
            dirty_items=dirty_items,
            release_dirty_count=release_dirty_count,
        )

    def commit_dirty(
        self,
        report: SvnCheckReport,
        commit_message: str,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        svn_exe = self._require_svn()
        message = (commit_message or '').strip() or 'chore(release): 瘦身前提交本地改动与 release 产物'

        wc_targets: list[str] = []
        if report.wc_root:
            wc_targets.append(report.wc_root)
        if report.release_wc_root and normalize_path_key(report.release_wc_root) != normalize_path_key(report.wc_root):
            wc_targets.append(report.release_wc_root)

        if report.locked:
            for wc in wc_targets:
                code, out, err = run_svn_command(
                    svn_exe,
                    ['cleanup', '--non-interactive', wc],
                    emit=emit,
                    cancel_event=cancel_event,
                    stream_output=True,
                )
                if code != 0:
                    err_text = err.strip() or out.strip()
                    reason = classify_svn_commit_error(err_text)
                    raise SlimError(
                        f'提交前 svn cleanup 失败：{err_text}',
                        'ERR_SVN_CLEANUP',
                        details={
                            'reason': reason,
                            'needs_update': False,
                            'wc_root': wc,
                            'raw_error': err_text,
                        },
                    )

        # 将未纳入版本控制的文件（特别是 release 下的新产物）先执行 svn add
        unversioned_paths = [item.full_path for item in report.dirty_items if item.status == 'unversioned']
        if unversioned_paths:
            chunk_size = 40
            for idx in range(0, len(unversioned_paths), chunk_size):
                chunk = unversioned_paths[idx:idx + chunk_size]
                code, out, err = run_svn_command(
                    svn_exe,
                    ['add', '--force', '--parents', '--non-interactive', *chunk],
                    emit=emit,
                    cancel_event=cancel_event,
                    stream_output=True,
                )
                if code != 0:
                    err_text = err.strip() or out.strip()
                    reason = classify_svn_commit_error(err_text)
                    raise SlimError(
                        f'执行 svn add 失败：{err_text}',
                        'ERR_SVN_ADD',
                        details={
                            'reason': reason,
                            'needs_update': reason in {'out_of_date', 'conflict'},
                            'wc_root': report.wc_root,
                            'raw_error': err_text,
                        },
                    )

        # 按工作副本分组提交
        for wc in wc_targets:
            wc_items = [item for item in report.dirty_items if is_subpath(Path(item.full_path), Path(wc))]
            if not wc_items:
                continue
            code, out, err = run_svn_command(
                svn_exe,
                ['commit', '--non-interactive', '-m', message, wc],
                emit=emit,
                cancel_event=cancel_event,
                stream_output=True,
            )
            if code != 0:
                err_text = err.strip() or out.strip()
                reason = classify_svn_commit_error(err_text)
                err_code = 'ERR_SVN_OUT_OF_DATE' if reason == 'out_of_date' else 'ERR_SVN_COMMIT'
                raise SlimError(
                    f'执行 svn commit 失败：{err_text}',
                    err_code,
                    details={
                        'reason': reason,
                        'needs_update': reason in {'out_of_date', 'conflict'},
                        'wc_root': wc,
                        'raw_error': err_text,
                    },
                )

    def cleanup_repository(
        self,
        project_root: Path,
        *,
        vacuum_pristines: bool = True,
        emit: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        svn_dir = project_root / '.svn'
        if not svn_dir.is_dir():
            raise SlimError(f'当前目录不存在 .svn 仓库：{project_root}', 'ERR_NO_SVN')
        svn_exe = self._require_svn()
        version = self.get_version(cancel_event=cancel_event)
        before_bytes = measure_dir_bytes(svn_dir, cancel_event=cancel_event)

        args = ['cleanup', '--non-interactive']
        used_vacuum = False
        if vacuum_pristines:
            if version >= (1, 9, 0) or version == (0, 0, 0):
                args.append('--vacuum-pristines')
                used_vacuum = True
            elif emit is not None:
                emit({
                    'event': 'log',
                    'level': 'warning',
                    'message': f'当前 svn 版本为 {".".join(map(str, version))}（低于 1.9），不支持 --vacuum-pristines，已回退为标准 cleanup。',
                })
        args.append(str(project_root))

        code, out, err = run_svn_command(
            svn_exe,
            args,
            emit=emit,
            cancel_event=cancel_event,
            stream_output=True,
        )
        if code != 0:
            raise SlimError(f'执行 svn cleanup 失败：{err.strip() or out.strip()}', 'ERR_SVN_CLEANUP')

        after_bytes = measure_dir_bytes(svn_dir, cancel_event=cancel_event)
        freed_bytes = max(0, before_bytes - after_bytes)
        return {
            'project_root': str(project_root),
            'before_bytes': before_bytes,
            'after_bytes': after_bytes,
            'freed_bytes': freed_bytes,
            'used_vacuum_pristines': used_vacuum,
            'svn_version': '.'.join(map(str, version)) if any(version) else '',
        }

    def restore_from_local_svn(
        self,
        project_root: Path,
        *,
        emit: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        """保留 .svn 时的还原：严格仅执行本地 svn revert -R，不执行 svn update。"""
        if not (project_root / '.svn').is_dir():
            raise SlimError(f'目录不存在 .svn，无法从本地元数据还原：{project_root}', 'ERR_NO_SVN')
        svn_exe = self._require_svn()
        # 先做一次轻量 cleanup 防止上次中断遗留锁导致 revert 失败
        run_svn_command(
            svn_exe,
            ['cleanup', '--non-interactive', str(project_root)],
            emit=emit,
            cancel_event=cancel_event,
            stream_output=False,
        )
        code, out, err = run_svn_command(
            svn_exe,
            ['revert', '-R', '--non-interactive', str(project_root)],
            emit=emit,
            cancel_event=cancel_event,
            stream_output=True,
        )
        if code != 0:
            raise SlimError(f'执行 svn revert -R 失败：{err.strip() or out.strip()}', 'ERR_SVN_REVERT')
        return {
            'mode': 'revert',
            'project_root': str(project_root),
            'message': '已从本地 .svn 执行 svn revert -R 还原工作副本（未执行 svn update，且未还原 Cook 缓存）。',
        }

    def restore_via_checkout(
        self,
        svn_url: str,
        project_root: Path,
        *,
        release_svn_url: str = '',
        release_dir: Path | None = None,
        emit: Callable[[dict], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict:
        """无 .svn 时的还原：按已记录的 SVN 仓库地址重新 svn checkout。"""
        url = (svn_url or '').strip()
        if not url:
            raise SlimError('缺少 SVN 仓库地址，无法重新拉取项目。', 'ERR_MISSING_SVN_URL')
        svn_exe = self._require_svn()
        project_root.parent.mkdir(parents=True, exist_ok=True)
        code, out, err = run_svn_command(
            svn_exe,
            ['checkout', '--force', '--non-interactive', url, str(project_root)],
            emit=emit,
            cancel_event=cancel_event,
            stream_output=True,
        )
        if code != 0:
            raise SlimError(f'执行 svn checkout 失败：{err.strip() or out.strip()}', 'ERR_SVN_CHECKOUT')

        if release_svn_url and release_dir is not None and not is_subpath(release_dir, project_root):
            release_dir.parent.mkdir(parents=True, exist_ok=True)
            rel_code, rel_out, rel_err = run_svn_command(
                svn_exe,
                ['checkout', '--force', '--non-interactive', release_svn_url.strip(), str(release_dir)],
                emit=emit,
                cancel_event=cancel_event,
                stream_output=True,
            )
            if rel_code != 0:
                raise SlimError(
                    f'主项目已拉取，但独立 release 仓库 checkout 失败：{rel_err.strip() or rel_out.strip()}',
                    'ERR_SVN_CHECKOUT',
                )

        return {
            'mode': 'checkout',
            'project_root': str(project_root),
            'svn_url': url,
            'message': '已从远端 SVN 仓库重新 checkout 还原项目（未还原 Cook 缓存）。',
        }
