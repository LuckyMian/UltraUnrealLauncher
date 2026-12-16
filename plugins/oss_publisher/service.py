"""供其他插件通过 PluginContext.get_service('oss.publisher') 调用的解耦服务层。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from .config_store import (
    ConfigStore,
    LOCAL_PACK_DEFAULTS,
    clean_reference_preset,
    extract_project_name_from_svn_url,
    materialize_preset_from_reference,
)
from .packer.config import IO_RESPONSE_VERSION, MANIFEST_SCHEMA
from .packer.cooker import _resolve_staging_dirs, inspect_cooked_dir, normalize_shader_formats
from .packer.manifest import PakManifest
from .packer.versioning import resolve_baseline_version
from .slimming.store import SlimRecordStore


LOCAL_PATCH_ENV_VAR = 'LOCAPACHPATH'


def resolve_local_patch_path(env_var: str = LOCAL_PATCH_ENV_VAR) -> str:
    """读取本地打包存储目录环境变量（优先进程环境，Windows 下回退查询用户与系统注册表）。"""
    direct = str(os.environ.get(env_var) or '').strip()
    if direct:
        return direct
    if os.name == 'nt':
        try:
            import winreg
            locations = (
                (winreg.HKEY_CURRENT_USER, r'Environment'),
                (winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
            )
            for root_key, subkey in locations:
                try:
                    with winreg.OpenKey(root_key, subkey) as key:
                        value, _ = winreg.QueryValueEx(key, env_var)
                        cleaned = str(value or '').strip()
                        if cleaned:
                            return cleaned
                except OSError:
                    continue
        except ImportError:
            pass
    return ''


def _newest_source_mtime(root: Path) -> float:
    source_dir = root / 'Source'
    if not source_dir.is_dir():
        return 0.0
    newest = 0.0
    exts = {'.h', '.hpp', '.c', '.cc', '.cpp', '.cs', '.inl'}
    try:
        for path in source_dir.rglob('*'):
            if path.is_file() and path.suffix.lower() in exts:
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if mtime > newest:
                    newest = mtime
    except OSError:
        return newest
    return newest


def _find_editor_targets(root: Path) -> list[str]:
    source = root / 'Source'
    targets: list[str] = []
    if not source.is_dir():
        return targets
    for file in sorted(source.glob('*.Target.cs'), key=lambda item: item.name.casefold()):
        try:
            text = file.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            continue
        cleaned = re.sub(r'/\*.*?\*/|//[^\n]*', '', text, flags=re.S)
        if re.search(r'\bType\s*=\s*TargetType\.Editor\s*;', cleaned):
            name = file.name.removesuffix('.Target.cs')
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
                targets.append(name)
    return targets


def _inspect_editor_binaries(root: Path, editor_targets: list[str]) -> dict[str, Any]:
    binaries = root / 'Binaries' / 'Win64'
    receipt_path = ''
    receipt_exists = False
    receipt_mtime = 0.0
    if len(editor_targets) == 1:
        candidate = binaries / f'{editor_targets[0]}.target'
        receipt_path = str(candidate)
        if candidate.is_file():
            receipt_exists = True
            try:
                receipt_mtime = candidate.stat().st_mtime
            except OSError:
                receipt_mtime = 0.0
    modules_path = ''
    modules_valid = False
    modules_build_id = ''
    missing_dlls: list[str] = []
    for name in ('UnrealEditor.modules', 'UE4Editor.modules'):
        candidate = binaries / name
        if candidate.is_file():
            modules_path = str(candidate)
            try:
                data = json.loads(candidate.read_text(encoding='utf-8-sig'))
                mapped = data.get('Modules')
                modules_build_id = str(data.get('BuildId') or '')
                if isinstance(mapped, dict) and mapped:
                    for mod_name, dll_name in mapped.items():
                        if (
                            not isinstance(dll_name, str)
                            or not dll_name.lower().endswith('.dll')
                            or '/' in dll_name
                            or '\\' in dll_name
                            or not (binaries / dll_name).is_file()
                            or (binaries / dll_name).stat().st_size == 0
                        ):
                            missing_dlls.append(str(mod_name))
                    modules_valid = len(missing_dlls) == 0
            except (OSError, ValueError, TypeError):
                modules_valid = False
            break
    source_plugins_with_code: list[dict[str, str]] = []
    plugins_dir = root / 'Plugins'
    if plugins_dir.is_dir():
        for uplugin in sorted(plugins_dir.rglob('*.uplugin'), key=lambda p: str(p).casefold()):
            try:
                raw = json.loads(uplugin.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError, TypeError):
                continue
            if isinstance(raw, dict) and raw.get('Modules'):
                source_plugins_with_code.append({
                    'name': uplugin.stem,
                    'dir': str(uplugin.parent),
                    'uplugin': str(uplugin),
                })
    return {
        'editor_targets': editor_targets,
        'receipt_path': receipt_path,
        'receipt_exists': receipt_exists,
        'receipt_mtime': receipt_mtime,
        'modules_path': modules_path,
        'modules_valid': modules_valid,
        'modules_build_id': modules_build_id,
        'missing_dlls': missing_dlls,
        'newest_source_mtime': _newest_source_mtime(root),
        'code_plugins': source_plugins_with_code,
    }


def _inspect_staged_runtime(root: Path, build_dir: str, project_name: str, cook_config: str) -> dict[str, Any]:
    staging_dir, staged_dir = _resolve_staging_dirs(root, build_dir or None, 'Win64')
    non_ufs = staged_dir / 'Manifest_NonUFSFiles_Win64.txt'
    ufs = staged_dir / 'Manifest_UFSFiles_Win64.txt'
    has_non_ufs = non_ufs.is_file() and non_ufs.stat().st_size > 0
    has_ufs = ufs.is_file() and ufs.stat().st_size > 0
    top_exes = [p.name for p in staged_dir.glob('*.exe') if p.is_file()] if staged_dir.is_dir() else []
    proj_bin_dir = staged_dir / project_name / 'Binaries' / 'Win64' if project_name else None
    runtime_exes: list[str] = []
    if proj_bin_dir is not None and proj_bin_dir.is_dir():
        for exe in sorted(proj_bin_dir.glob('*.exe'), key=lambda p: p.name.casefold()):
            if exe.is_file():
                runtime_exes.append(exe.name)
    config_matched = False
    if runtime_exes:
        if cook_config.casefold() == 'shipping':
            config_matched = any('shipping' in name.casefold() for name in runtime_exes)
        else:
            config_matched = any('shipping' not in name.casefold() for name in runtime_exes) or bool(runtime_exes)
    runtime_ready = bool(has_non_ufs and top_exes and (config_matched or not project_name))
    return {
        'staging_dir': str(staging_dir),
        'staged_dir': str(staged_dir),
        'staged_exists': staged_dir.is_dir(),
        'has_non_ufs_manifest': has_non_ufs,
        'has_ufs_manifest': has_ufs,
        'top_exes': top_exes,
        'runtime_exes': runtime_exes,
        'runtime_ready': runtime_ready,
    }


def _read_manifest_version_fast(manifest_path: Path) -> str:
    """快速提取 PakManifest.json 顶层 version 字段，避免为取版本号完整解析数 MB 清单。"""
    try:
        with manifest_path.open('rb') as handle:
            head = handle.read(4096)
    except OSError:
        return ''
    if not head:
        return ''
    text = head.decode('utf-8-sig', errors='ignore')
    # 扫描顶层字段（花括号深度 == 1），一旦进入 paks 数组前未命中则回退完整 JSON 解析。
    depth = 0
    in_string = False
    escaped = False
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '{':
            depth += 1
            i += 1
            continue
        if ch == '}':
            depth -= 1
            i += 1
            continue
        if ch == '"':
            if depth == 1:
                m = re.match(r'"version"\s*:\s*(?:"([^"]*)"|null)', text[i:])
                if m:
                    return str(m.group(1) or '')
                if re.match(r'"paks"\s*:', text[i:]):
                    break
            in_string = True
            i += 1
            continue
        i += 1
    try:
        raw = json.loads(manifest_path.read_text(encoding='utf-8'))
        if isinstance(raw, dict):
            return str(raw.get('version') or '')
    except (OSError, UnicodeError, ValueError, TypeError):
        pass
    return ''


def _inspect_cooked_shader_mismatch(cooked_target: Path, shader_formats: tuple[str, ...]) -> tuple[bool, str]:
    if not cooked_target.is_dir() or shader_formats == ('PROJECT',):
        return False, ''
    selected = set(shader_formats)
    want_sm5 = 'SM5' in selected
    want_sm6 = 'SM6' in selected
    found_sm5 = False
    found_sm6 = False

    def _scan_dir_shallow(directory: Path) -> list[Path]:
        nonlocal found_sm5, found_sm6
        subdirs: list[Path] = []
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    name_low = entry.name.lower()
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name_low != 'metadata':
                                subdirs.append(Path(entry.path))
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    if not name_low.startswith(('globalshadercache-', 'shaderarchive-')):
                        continue
                    if 'pcd3d_sm5' in name_low:
                        found_sm5 = True
                    if 'pcd3d_sm6' in name_low:
                        found_sm6 = True
        except OSError:
            return []
        return subdirs

    def _satisfied() -> bool:
        return (not want_sm6 or found_sm6) and (not want_sm5 or found_sm5)

    # 阶段 1：广度优先扫描浅层目录（Engine/、Project/、Content/ 等标准着色器输出位置），
    # 命中所有已勾选着色器格式后立即早退，避免全量遍历数万个 Cooked 资产。
    queue: list[tuple[Path, int]] = [(cooked_target, 0)]
    deferred: list[Path] = []
    while queue:
        current, depth = queue.pop(0)
        subdirs = _scan_dir_shallow(current)
        if _satisfied():
            return False, ''
        if depth < 2:
            for sub in subdirs:
                queue.append((sub, depth + 1))
        else:
            deferred.extend(subdirs)

    # 阶段 2：仅当浅层尚未找齐已勾选格式时，继续 os.scandir 深度兜底扫描并随时早退。
    stack = list(reversed(deferred))
    while stack:
        current = stack.pop()
        subdirs = _scan_dir_shallow(current)
        if _satisfied():
            return False, ''
        stack.extend(reversed(subdirs))

    # 只要已勾选的着色器格式缺失才需要强制全量重烘；
    # 若已勾选格式齐全、仅额外残留未选格式（例如 DefaultEngine.ini 同时启用 DX11 SM5），
    # 打包阶段 refresh_ufs_manifest 会自动过滤未勾选着色器，无需清空缓存反复全量 Cook。
    if want_sm6 and not found_sm6 and found_sm5:
        return True, 'Cooked 目录缺少已勾选的 SM6 着色器产物'
    if want_sm5 and not found_sm5 and found_sm6:
        return True, 'Cooked 目录缺少已勾选的 SM5 着色器产物'
    return False, ''


class OssPublisherService:
    """暴露给 AutoPack 等外部插件的 OSS 发布管理服务。"""

    def __init__(self, page_getter, storage: Path | None = None) -> None:
        self._page_getter = page_getter
        self._storage = storage

    def _store(self) -> ConfigStore:
        return ConfigStore(self._storage)

    def list_presets(self) -> list[dict[str, Any]]:
        store = self._store()
        return [dict(item) for item in store.presets]

    def get_preset(self, preset_id: str) -> dict[str, Any] | None:
        target = str(preset_id or '').strip()
        if not target:
            return None
        for preset in self.list_presets():
            if preset.get('id') == target:
                return preset
        return None

    def get_last_preset_id(self) -> str:
        return self._store().last_preset_id

    def get_default_local_store_dir(self) -> str:
        return resolve_local_patch_path()

    def get_reference_preset(self) -> dict[str, Any]:
        store = self._store()
        return clean_reference_preset(store.reference_preset)

    def save_reference_preset(self, reference_preset: dict[str, Any]) -> dict[str, Any]:
        store = self._store()
        cleaned = clean_reference_preset(reference_preset)
        store.reference_preset = cleaned
        store.save()
        return dict(cleaned)

    def preview_preset_from_reference(
        self,
        svn_url: str,
        *,
        reference_preset: dict[str, Any] | None = None,
        preset_name: str = '',
    ) -> dict[str, Any]:
        store = self._store()
        ref = clean_reference_preset(reference_preset if reference_preset is not None else store.reference_preset)
        env_local_dir = resolve_local_patch_path()
        extracted_name = extract_project_name_from_svn_url(svn_url)
        existing_names = {str(item.get('preset_name') or '').strip() for item in store.presets}
        preset = materialize_preset_from_reference(
            ref,
            svn_url,
            existing_names=existing_names,
            default_local_store_dir=env_local_dir,
            preset_name_override=preset_name,
        )
        return {
            'extracted_name': extracted_name,
            'preset': preset,
            'env_var': LOCAL_PATCH_ENV_VAR,
            'env_value': env_local_dir,
        }

    def create_preset_from_reference(
        self,
        svn_url: str,
        *,
        preset_name: str = '',
        reference_preset: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        store = self._store()
        ref = clean_reference_preset(reference_preset if reference_preset is not None else store.reference_preset)
        env_local_dir = resolve_local_patch_path()
        extracted_name = extract_project_name_from_svn_url(svn_url)
        existing_names = {str(item.get('preset_name') or '').strip() for item in store.presets}
        preset = materialize_preset_from_reference(
            ref,
            svn_url,
            existing_names=existing_names,
            default_local_store_dir=env_local_dir,
            preset_name_override=preset_name,
        )
        store.presets.append(preset)
        store.last_preset_id = preset['id']
        store.save()

        page = self._page_getter() if callable(self._page_getter) else None
        if page is not None and hasattr(page, 'reload_presets_from_store'):
            try:
                page.reload_presets_from_store(select_id=preset['id'])
            except Exception:
                pass
        return {
            'extracted_name': extracted_name,
            'preset': dict(preset),
            'env_var': LOCAL_PATCH_ENV_VAR,
            'env_value': env_local_dir,
        }

    def create_quick_preset(
        self,
        svn_url: str,
        project_root: str,
        *,
        preset_name: str = '',
        local_store_dir: str | None = None,
    ) -> dict[str, Any]:
        clean_svn = str(svn_url or '').strip()
        clean_root = str(project_root or '').strip()
        if not clean_svn:
            raise ValueError('请填写 SVN 仓库地址')
        if not clean_root:
            raise ValueError('请填写本地工程目录')

        root_path = Path(clean_root).expanduser()
        uprojects = (
            sorted(root_path.glob('*.uproject'), key=lambda p: p.name.casefold())
            if root_path.is_dir()
            else []
        )
        if uprojects:
            project_name = uprojects[0].stem
        elif root_path.name:
            project_name = root_path.name
        else:
            parsed_path = urlparse(clean_svn).path.rstrip('/')
            project_name = parsed_path.rsplit('/', 1)[-1] if parsed_path else 'UnrealProject'

        env_local_dir = resolve_local_patch_path()
        resolved_local_dir = (
            str(local_store_dir).strip()
            if local_store_dir is not None and str(local_store_dir).strip()
            else env_local_dir
        )

        store = self._store()
        base_name = str(preset_name or '').strip() or project_name
        existing_names = {str(item.get('preset_name') or '').strip().casefold() for item in store.presets}
        final_name = base_name
        suffix = 2
        while final_name.casefold() in existing_names:
            final_name = f'{base_name} ({suffix})'
            suffix += 1

        preset = {
            **LOCAL_PACK_DEFAULTS,
            'id': uuid4().hex,
            'preset_name': final_name,
            'project_name': project_name,
            'svn_url': clean_svn,
            'project_root': str(root_path),
            'release_dir': str(root_path / 'Release'),
            'storage_provider': 'dogecloud',
            'endpoint': '',
            'region': '',
            'bucket': '',
            'prefix': project_name,
            'cdn_base_url': '',
            'channel': 'stable',
            'concurrency': 4,
            'latest_cache_control': 'public, max-age=30, must-revalidate',
            'enable_local_store': True,
            'enable_cloud_store': False,
            'local_store_dir': resolved_local_dir,
            'pack_mode': 'io',
            'pack_strategy': 'patch',
            'split_pak_size_mb': 256,
            'io_compression_format': 'Zlib',
            'cook_config': 'Shipping',
            'shader_formats': ['SM6'],
        }
        store.presets.append(preset)
        store.last_preset_id = preset['id']
        store.save()

        page = self._page_getter() if callable(self._page_getter) else None
        if page is not None and hasattr(page, 'reload_presets_from_store'):
            try:
                page.reload_presets_from_store(select_id=preset['id'])
            except Exception:
                pass
        return {
            'preset': dict(preset),
            'env_var': LOCAL_PATCH_ENV_VAR,
            'env_value': env_local_dir,
            'local_store_dir': resolved_local_dir,
        }

    def get_active_credentials(self, preset: dict[str, Any] | None = None) -> dict[str, str]:
        page = self._page_getter() if callable(self._page_getter) else None
        if page is None or not hasattr(page, 'credentials'):
            return {}
        try:
            return dict(page.credentials())
        except Exception:
            return {}

    def create_worker_job(self, parent=None):
        from .page import WorkerJob
        return WorkerJob(parent)

    def get_slim_record(self, project_root: str) -> dict[str, Any] | None:
        raw = str(project_root or '').strip()
        if not raw:
            return None
        rec = SlimRecordStore().get_by_project_root(raw)
        return rec.to_dict() if rec is not None else None

    def resolve_baseline_version(
        self,
        preset: dict[str, Any],
        *,
        credentials: dict[str, str] | None = None,
        overrides: dict[str, Any] | None = None,
        include_cloud: bool = True,
    ) -> dict[str, Any]:
        """按 本地存储 → 云端 OSS → 本地 Release 三级短路探测项目已有基准版本号。"""
        params = self.build_operation_params(preset, 'pack', overrides or {})
        creds = dict(credentials) if credentials is not None else self.get_active_credentials(preset)
        probe = resolve_baseline_version(
            params,
            credentials=creds,
            include_cloud=include_cloud,
        )
        data = probe.to_dict()
        data['first_pack_message'] = probe.format_first_pack_message(
            str(params.get('project_name') or params.get('prefix') or '')
        )
        return data

    def build_operation_params(
        self,
        preset: dict[str, Any],
        operation: str,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        merged = {**LOCAL_PACK_DEFAULTS, **dict(preset or {})}
        project_root = str(merged.get('project_root') or '').strip()
        release_dir = str(merged.get('release_dir') or '').strip()
        if project_root and not release_dir:
            release_dir = str(Path(project_root).expanduser() / 'Release')
        project_name = str(merged.get('project_name') or '').strip()
        if not project_name and project_root:
            root_path = Path(project_root).expanduser()
            uprojects = sorted(root_path.glob('*.uproject'), key=lambda p: p.name.casefold()) if root_path.is_dir() else []
            project_name = uprojects[0].stem if uprojects else root_path.name
        prefix = str(merged.get('prefix') or '').strip() or project_name
        shader_formats = list(normalize_shader_formats(merged.get('shader_formats')))
        bloat_ratio_pct = int(merged.get('bloat_warn_ratio_pct', LOCAL_PACK_DEFAULTS['bloat_warn_ratio_pct']))

        params: dict[str, Any] = {
            'svn_url': str(merged.get('svn_url') or '').strip(),
            'project_root': project_root,
            'release_dir': release_dir,
            'build_dir': str(merged.get('build_dir') or '').strip() or None,
            'cooked_dir': str(merged.get('cooked_dir') or '').strip() or None,
            'engine_dir': str(merged.get('engine_dir') or '').strip() or None,
            'unrealpak': str(merged.get('unrealpak_path') or '').strip() or None,
            'pack_mode': str(merged.get('pack_mode') or 'io'),
            'strategy': str(merged.get('pack_strategy') or 'patch'),
            'split_size_mb': int(merged.get('split_pak_size_mb', 256)),
            'io_compression_format': str(merged.get('io_compression_format') or 'Zlib'),
            'cook_config': str(merged.get('cook_config') or 'Shipping'),
            'shader_formats': shader_formats,
            'msvc_version': str(merged.get('msvc_version') or '').strip(),
            'bloat_warn_patch_count': int(merged.get('bloat_warn_patch_count', 10)),
            'bloat_warn_ratio': bloat_ratio_pct / 100.0,
            'clean_cooked_before_full_cook': bool(merged.get('clean_cooked_before_full_cook', True)),
            'prune_orphan_cooked_after_stage': bool(merged.get('prune_orphan_cooked_after_stage', True)),
            'recook_after_cold_ddc': bool(merged.get('recook_after_cold_ddc', True)),
            'storage_provider': str(merged.get('storage_provider') or 'dogecloud'),
            'endpoint': str(merged.get('endpoint') or '').strip(),
            'region': str(merged.get('region') or '').strip(),
            'bucket': str(merged.get('bucket') or '').strip(),
            'prefix': prefix,
            'cdn_base_url': str(merged.get('cdn_base_url') or '').strip(),
            'latest_cache_control': str(merged.get('latest_cache_control') or 'public, max-age=30, must-revalidate').strip(),
            'channel': str(merged.get('channel') or 'stable').strip() or 'stable',
            'concurrency': int(merged.get('concurrency', 4)),
            'workers': int(merged.get('concurrency', 4)),
            'preset_id': str(merged.get('id') or ''),
        }
        if project_name:
            params['project_name'] = project_name
        local_store_dir = str(merged.get('local_store_dir') or '').strip()
        has_local_flag = 'enable_local_store' in merged
        has_cloud_flag = 'enable_cloud_store' in merged
        if not has_local_flag and not has_cloud_flag:
            enable_local = bool(local_store_dir)
            enable_cloud = not enable_local
        else:
            enable_local = bool(merged.get('enable_local_store', bool(local_store_dir)))
            enable_cloud = bool(merged.get('enable_cloud_store', True))
        params['enable_local_store'] = enable_local
        params['enable_cloud_store'] = enable_cloud
        if local_store_dir:
            params['local_store'] = local_store_dir

        if operation == 'pack_dry_run':
            params['dry_run'] = True
        elif operation in ('pack', 'pack_and_publish'):
            params['dry_run'] = False
        elif operation == 'slim_restore':
            if not params.get('svn_url'):
                slim_rec = self.get_slim_record(project_root)
                if slim_rec and slim_rec.get('svn_url'):
                    params['svn_url'] = slim_rec['svn_url']

        if overrides:
            params.update(overrides)
        return params

    def inspect_preset_summary(self, preset: dict[str, Any]) -> dict[str, Any]:
        """轻量级预设摘要查询：仅读取 .uproject、PakManifest 顶层版本号与瘦身记录，不扫描 Cooked/Source/Plugins。"""
        merged = {**LOCAL_PACK_DEFAULTS, **dict(preset or {})}
        raw_root = str(merged.get('project_root') or '').strip()
        root = Path(raw_root).expanduser() if raw_root else None
        root_exists = bool(root and root.is_dir())
        uprojects = sorted(root.glob('*.uproject'), key=lambda p: p.name.casefold()) if root_exists else []
        uproject_path = str(uprojects[0]) if len(uprojects) == 1 else ''
        project_name = uprojects[0].stem if len(uprojects) == 1 else (
            str(merged.get('project_name') or '').strip() or (root.name if root else '')
        )

        raw_release = str(merged.get('release_dir') or '').strip()
        release_dir = Path(raw_release).expanduser() if raw_release else ((root / 'Release') if root else None)
        manifest_path = (release_dir / 'PakManifest.json') if release_dir is not None else None
        manifest_exists = bool(manifest_path and manifest_path.is_file())
        local_probe = resolve_baseline_version(
            merged,
            prefix=str(merged.get('prefix') or '').strip() or project_name,
            release_dir=release_dir,
            include_cloud=False,
        )
        manifest_version = local_probe.version or (
            _read_manifest_version_fast(manifest_path) if (manifest_exists and manifest_path is not None) else ''
        )

        engine_association = ''
        if uproject_path:
            try:
                raw_uproj = json.loads(Path(uproject_path).read_text(encoding='utf-8-sig'))
                engine_association = str(raw_uproj.get('EngineAssociation') or '').strip()
            except (OSError, ValueError, TypeError):
                engine_association = ''

        effective_svn_url = str(merged.get('svn_url') or '').strip()
        if not effective_svn_url and raw_root:
            slim_record = self.get_slim_record(raw_root)
            if slim_record:
                effective_svn_url = str(slim_record.get('svn_url') or '').strip()

        return {
            'project_root': raw_root,
            'project_name': project_name,
            'root_exists': root_exists,
            'has_uproject': bool(uproject_path),
            'uproject_path': uproject_path,
            'engine_association': engine_association,
            'svn_url': effective_svn_url,
            'release_dir': str(release_dir) if release_dir is not None else '',
            'manifest_exists': manifest_exists,
            'manifest': {'version': manifest_version} if manifest_version else {},
        }

    def inspect_project_state(self, preset: dict[str, Any]) -> dict[str, Any]:
        merged = {**LOCAL_PACK_DEFAULTS, **dict(preset or {})}
        raw_root = str(merged.get('project_root') or '').strip()
        root = Path(raw_root).expanduser() if raw_root else None
        root_exists = bool(root and root.is_dir())
        has_svn = bool(root_exists and (root / '.svn').is_dir())
        uprojects = sorted(root.glob('*.uproject'), key=lambda p: p.name.casefold()) if root_exists else []
        uproject_path = str(uprojects[0]) if len(uprojects) == 1 else ''
        project_name = uprojects[0].stem if len(uprojects) == 1 else (
            str(merged.get('project_name') or '').strip() or (root.name if root else '')
        )

        # 目录是否为空 / 仅残留 release
        non_release_entries: list[str] = []
        if root_exists and root is not None:
            try:
                for entry in root.iterdir():
                    if entry.name.casefold() == 'release':
                        continue
                    non_release_entries.append(entry.name)
            except OSError:
                pass
        dir_empty = (not root_exists) or (len(non_release_entries) == 0 and not has_svn)

        raw_release = str(merged.get('release_dir') or '').strip()
        release_dir = Path(raw_release).expanduser() if raw_release else ((root / 'Release') if root else None)
        manifest_path = (release_dir / 'PakManifest.json') if release_dir is not None else None
        manifest_exists = bool(manifest_path and manifest_path.is_file())
        manifest_valid = False
        manifest_error = ''
        manifest_info: dict[str, Any] = {}
        if manifest_exists and manifest_path is not None:
            try:
                manifest = PakManifest.load(manifest_path)
                if manifest is not None:
                    bloat = manifest.compute_bloat_stats(
                        patch_count_threshold=int(merged.get('bloat_warn_patch_count', 10)),
                        ratio_threshold=int(merged.get('bloat_warn_ratio_pct', 20)) / 100.0,
                    )
                    manifest_valid = manifest.schema == MANIFEST_SCHEMA
                    manifest_info = {
                        'schema': manifest.schema,
                        'version': manifest.version or '',
                        'mode': manifest.mode,
                        'split_size_mb': manifest.split_size_mb,
                        'io_response_version': manifest.io_response_version,
                        'pack_strategy': manifest.pack_strategy or '',
                        'pak_count': len(manifest.paks),
                        'bloat_stats': bloat,
                    }
            except Exception as exc:
                manifest_error = str(exc)

        # Cooked 状态
        cooked_info: dict[str, Any] = {
            'target_exists': False,
            'target_files': 0,
            'target_bytes': 0,
            'has_metadata': False,
            'shader_mismatch': False,
            'shader_mismatch_reason': '',
            'bloat_warning': '',
        }
        if root_exists and root is not None:
            try:
                inspected = inspect_cooked_dir(root, platform='Win64')
                target_dir = Path(inspected.target_dir)
                metadata_dir = target_dir / project_name / 'Metadata' if project_name else None
                has_metadata = bool(metadata_dir and metadata_dir.is_dir() and any(metadata_dir.iterdir()))
                if not has_metadata and target_dir.is_dir():
                    has_metadata = any(
                        (child / 'Metadata').is_dir()
                        for child in target_dir.iterdir()
                        if child.is_dir()
                    )
                shader_formats = normalize_shader_formats(merged.get('shader_formats'))
                mismatch, mismatch_reason = _inspect_cooked_shader_mismatch(target_dir, shader_formats)
                cooked_info = {
                    'target_dir': inspected.target_dir,
                    'target_exists': inspected.target_exists,
                    'target_files': inspected.target_files,
                    'target_bytes': inspected.target_bytes,
                    'has_metadata': has_metadata,
                    'shader_mismatch': mismatch,
                    'shader_mismatch_reason': mismatch_reason,
                    'bloat_warning': inspected.bloat_warning,
                }
            except Exception:
                pass

        # 运行时与编译状态
        editor_info = _inspect_editor_binaries(root, _find_editor_targets(root)) if (root_exists and root is not None) else {
            'editor_targets': [],
            'receipt_exists': False,
            'modules_valid': False,
            'modules_build_id': '',
            'missing_dlls': [],
            'newest_source_mtime': 0.0,
            'code_plugins': [],
        }
        runtime_info = (
            _inspect_staged_runtime(root, str(merged.get('build_dir') or ''), project_name, str(merged.get('cook_config') or 'Shipping'))
            if (root_exists and root is not None)
            else {'staged_exists': False, 'runtime_ready': False, 'has_non_ufs_manifest': False, 'has_ufs_manifest': False}
        )

        # 读取 .uproject 中的 EngineAssociation
        engine_association = ''
        if uproject_path:
            try:
                raw_uproj = json.loads(Path(uproject_path).read_text(encoding='utf-8-sig'))
                engine_association = str(raw_uproj.get('EngineAssociation') or '').strip()
            except (OSError, ValueError, TypeError):
                engine_association = ''

        slim_record = self.get_slim_record(raw_root) if raw_root else None
        effective_svn_url = str(merged.get('svn_url') or '').strip() or (
            str(slim_record.get('svn_url') or '').strip() if slim_record else ''
        )

        return {
            'project_root': raw_root,
            'project_name': project_name,
            'root_exists': root_exists,
            'dir_empty': dir_empty,
            'has_svn': has_svn,
            'has_uproject': bool(uproject_path),
            'uproject_path': uproject_path,
            'engine_association': engine_association,
            'svn_url': effective_svn_url,
            'slim_record': slim_record,
            'release_dir': str(release_dir) if release_dir is not None else '',
            'manifest_exists': manifest_exists,
            'manifest_valid': manifest_valid,
            'manifest_error': manifest_error,
            'manifest': manifest_info,
            'expected_pack_mode': str(merged.get('pack_mode') or 'io'),
            'expected_split_size_mb': int(merged.get('split_pak_size_mb', 256)),
            'expected_io_response_version': IO_RESPONSE_VERSION,
            'cooked': cooked_info,
            'editor': editor_info,
            'runtime': runtime_info,
        }
