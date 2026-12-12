"""Atomic non-sensitive presets. Damaged settings are retained for repair."""
import copy
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
from urllib.parse import unquote, urlparse
from uuid import uuid4

from PySide6.QtCore import QStandardPaths

from .core.contract import load_json
from .packer.config import PackError
from .packer.cooker import normalize_shader_formats

PRESET_FIELDS = frozenset({
    'id', 'preset_name', 'project_name', 'release_dir', 'storage_provider', 'endpoint', 'region', 'bucket',
    'prefix', 'cdn_base_url', 'channel', 'concurrency', 'latest_cache_control', 'local_store_dir',
    'enable_local_store', 'enable_cloud_store',
    'svn_url', 'project_root', 'build_dir', 'cooked_dir', 'engine_dir',
    'unrealpak_path', 'pack_mode', 'pack_strategy', 'split_pak_size_mb',
    'io_compression_format', 'cook_config', 'shader_formats', 'msvc_version', 'bloat_warn_patch_count', 'bloat_warn_ratio_pct',
    'clean_cooked_before_full_cook', 'prune_orphan_cooked_after_stage', 'recook_after_cold_ddc',
})
LEGACY_PRESET_FIELDS = frozenset({'enable_local_pack'})
MAX_CONFIG_BYTES = 1 << 20
LOCAL_PACK_DEFAULTS = {
    'svn_url': '',
    'project_root': '',
    'build_dir': '',
    'cooked_dir': '',
    'engine_dir': '',
    'unrealpak_path': '',
    'pack_mode': 'io',
    'pack_strategy': 'patch',
    'split_pak_size_mb': 256,
    'io_compression_format': 'Zlib',
    'cook_config': 'Shipping',
    'shader_formats': ['SM6'],
    'msvc_version': '',
    'bloat_warn_patch_count': 10,
    'bloat_warn_ratio_pct': 20,
    'clean_cooked_before_full_cook': True,
    'prune_orphan_cooked_after_stage': True,
    'recook_after_cold_ddc': True,
}

# ---------------------------------------------------------------------------
# 参考预设（默认模板）
# ---------------------------------------------------------------------------
DEFAULT_REFERENCE_PROJECT_ROOT = r'F:\UnrealProject\*'
REFERENCE_PLACEHOLDER = '*'
REFERENCE_ID = '__reference__'
# 允许包含 * 占位符并在实例化时替换的字符串字段
REFERENCE_TEMPLATE_FIELDS = (
    'project_root', 'release_dir', 'build_dir', 'cooked_dir', 'local_store_dir',
    'preset_name', 'project_name', 'prefix', 'cdn_base_url', 'endpoint', 'bucket',
)
_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def default_reference_preset() -> dict:
    """出厂默认参考预设：工程根目录 F:\\UnrealProject\\*，本地与云端存储均开启。"""
    return {
        **copy.deepcopy(LOCAL_PACK_DEFAULTS),
        'preset_name': '',
        'project_name': '',
        'project_root': DEFAULT_REFERENCE_PROJECT_ROOT,
        'release_dir': '',
        'storage_provider': 'dogecloud',
        'endpoint': '',
        'region': '',
        'bucket': '',
        'prefix': '',
        'cdn_base_url': '',
        'channel': 'stable',
        'concurrency': 4,
        'latest_cache_control': 'public, max-age=30, must-revalidate',
        'local_store_dir': '',
        'enable_local_store': True,
        'enable_cloud_store': True,
    }


def clean_reference_preset(value) -> dict:
    """按预设同源规则校验参考预设，缺省字段以出厂默认补齐；不包含 id 与凭证。"""
    if value is None:
        return default_reference_preset()
    if not isinstance(value, dict):
        raise ValueError('参考预设无效')
    candidate = {**default_reference_preset(), **{k: v for k, v in value.items() if k in PRESET_FIELDS}}
    candidate['id'] = REFERENCE_ID
    cleaned = ConfigStore._clean([candidate])[0]
    cleaned.pop('id', None)
    return {k: v for k, v in cleaned.items() if k in PRESET_FIELDS}


def extract_project_name_from_svn_url(svn_url: str) -> str:
    """提取 SVN 地址最后一级目录名，例如 https://host:8443/svn/TEST -> TEST。"""
    raw = str(svn_url or '').strip()
    if not raw:
        raise ValueError('请输入 SVN 仓库地址')
    parsed = urlparse(raw)
    path = parsed.path if parsed.scheme else raw
    segments = [seg for seg in path.replace('\\', '/').split('/') if seg.strip()]
    if parsed.scheme and not segments:
        raise ValueError('SVN 仓库地址缺少仓库路径，无法提取工程名')
    if not segments:
        raise ValueError('无法从 SVN 仓库地址中提取工程名')
    name = unquote(segments[-1]).strip()
    if not name or name in ('.', '..'):
        raise ValueError('SVN 仓库地址最后一级目录名无效')
    if _INVALID_NAME_CHARS.search(name) or name.endswith('.') or name.endswith(' '):
        raise ValueError(f'SVN 仓库最后一级目录名「{name}」包含不能用作文件夹名的字符')
    return name


def _expand(template, name: str) -> str:
    return str(template or '').replace(REFERENCE_PLACEHOLDER, name).strip()


def _normalize_path(value: str) -> str:
    if not value:
        return ''
    if os.name != 'nt' and ('\\' in value or re.match(r'^[A-Za-z]:', value)):
        return str(PureWindowsPath(value))
    return os.path.normpath(value)


def materialize_preset_from_reference(
    reference_preset,
    svn_url: str,
    *,
    existing_names=None,
    default_local_store_dir: str = '',
    preset_name_override: str = '',
) -> dict:
    """按参考预设与 SVN 地址生成一条完整的新预设（不落盘）。"""
    reference = clean_reference_preset(reference_preset)
    clean_svn = str(svn_url or '').strip()
    name = extract_project_name_from_svn_url(clean_svn)
    preset = copy.deepcopy(reference)

    root_template = str(reference.get('project_root') or '').strip() or DEFAULT_REFERENCE_PROJECT_ROOT
    project_root = _normalize_path(_expand(root_template, name))
    release_template = str(reference.get('release_dir') or '').strip()
    release_dir = _normalize_path(_expand(release_template, name)) if release_template else _normalize_path(project_root + '\\Release' if '\\' in project_root else os.path.join(project_root, 'Release'))

    for key in ('build_dir', 'cooked_dir', 'local_store_dir'):
        expanded = _expand(reference.get(key), name)
        preset[key] = _normalize_path(expanded) if expanded else ''
    for key in ('cdn_base_url', 'endpoint', 'bucket'):
        preset[key] = _expand(reference.get(key), name)

    project_name = _expand(reference.get('project_name'), name) or name
    prefix = _expand(reference.get('prefix'), name) or project_name
    base_name = str(preset_name_override or '').strip() or _expand(reference.get('preset_name'), name) or name
    taken = {str(item or '').strip().casefold() for item in (existing_names or ())}
    final_name = base_name
    suffix = 2
    while final_name.casefold() in taken:
        final_name = f'{base_name} ({suffix})'
        suffix += 1

    if preset.get('enable_local_store') and not preset.get('local_store_dir'):
        preset['local_store_dir'] = str(default_local_store_dir or '').strip()

    preset.update(
        id=uuid4().hex,
        svn_url=clean_svn,
        project_root=project_root,
        release_dir=release_dir,
        project_name=project_name,
        prefix=prefix,
        preset_name=final_name,
    )
    cleaned = ConfigStore._clean([preset])[0]
    return {k: v for k, v in cleaned.items() if k in PRESET_FIELDS}


class ConfigStore:
    def __init__(self, storage: Path | None = None):
        self.storage = Path(storage) if storage else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.GenericDataLocation)) / 'UltraUnrealLauncher/oss_publisher.json'
        self.storage_error = False
        self.presets = []
        self.last_preset_id = ''
        self.reference_preset = default_reference_preset()
        self.load()

    @staticmethod
    def _clean(presets):
        if not isinstance(presets, list):
            raise ValueError('预设列表无效')
        cleaned, ids = [], set()
        for preset in presets:
            if not isinstance(preset, dict):
                raise ValueError('预设无效')
            item = {k: v for k, v in preset.items() if k in PRESET_FIELDS or k in LEGACY_PRESET_FIELDS}
            if not isinstance(item.get('id'), str) or not item['id'] or item['id'] in ids:
                raise ValueError('预设 ID 缺失或重复')
            ids.add(item['id'])
            provider = item.get('storage_provider', '')
            if not isinstance(provider, str) or provider not in ('', 'aliyun_oss', 'dogecloud'):
                raise ValueError('storage_provider 必须为 aliyun_oss 或 dogecloud')
            item['storage_provider'] = provider or 'dogecloud'
            for key, value in item.items():
                if key == 'concurrency':
                    if type(value) is not int or not 1 <= value <= 64:
                        raise ValueError('并发数必须为 1 到 64')
                elif key in {
                    'enable_local_pack',
                    'enable_local_store',
                    'enable_cloud_store',
                    'clean_cooked_before_full_cook',
                    'prune_orphan_cooked_after_stage',
                    'recook_after_cold_ddc',
                }:
                    if type(value) is not bool:
                        raise ValueError(f'{key} 必须为布尔值')
                elif key in {'split_pak_size_mb', 'bloat_warn_patch_count', 'bloat_warn_ratio_pct'}:
                    if type(value) is not int:
                        raise ValueError(f'{key} 必须为整数')
                    if key == 'split_pak_size_mb' and not 0 <= value <= 4095:
                        raise ValueError('split_pak_size_mb 必须在 0 到 4095 之间')
                    if key == 'bloat_warn_patch_count' and value < 0:
                        raise ValueError('bloat_warn_patch_count 不能为负数')
                    if key == 'bloat_warn_ratio_pct' and not 0 <= value <= 100:
                        raise ValueError('bloat_warn_ratio_pct 必须在 0 到 100 之间')
                elif key == 'pack_mode':
                    if type(value) is not str or value not in {'io', 'pak'}:
                        raise ValueError('pack_mode 必须为 io 或 pak')
                elif key == 'pack_strategy':
                    if type(value) is not str or value not in {'patch', 'compact', 'full'}:
                        raise ValueError('pack_strategy 必须为 patch、compact 或 full')
                elif key == 'cook_config':
                    if type(value) is not str or value not in {'Shipping', 'Development'}:
                        raise ValueError('cook_config 必须为 Shipping 或 Development')
                elif key == 'shader_formats':
                    if type(value) is not list:
                        raise ValueError('shader_formats 必须为非空字符串数组')
                    try:
                        item[key] = list(normalize_shader_formats(value))
                    except PackError as exc:
                        raise ValueError(str(exc)) from exc
                elif not isinstance(value, str):
                    raise ValueError('预设字段类型无效')
            item.pop('enable_local_pack', None)
            has_local_dir = bool(str(item.get('local_store_dir') or '').strip())
            if 'enable_local_store' not in item and 'enable_cloud_store' not in item:
                item['enable_local_store'] = has_local_dir
                item['enable_cloud_store'] = not has_local_dir
            else:
                item.setdefault('enable_local_store', has_local_dir)
                item.setdefault('enable_cloud_store', True)
            cleaned.append(item)
        return cleaned

    def load(self):
        if not self.storage.exists():
            return
        try:
            metadata = self.storage.stat()
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError('配置必须是普通文件')
            if metadata.st_size > MAX_CONFIG_BYTES:
                raise ValueError('配置过大')
            with self.storage.open('rb') as stream:
                raw = stream.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise ValueError('配置过大')
            value = load_json(raw)
            if type(value.get('schema_version')) is not int or value['schema_version'] != 1:
                raise ValueError('不支持的配置格式')
            self.presets = self._clean(value['presets'])
            self.last_preset_id = value.get('last_preset_id', '')
            if not isinstance(self.last_preset_id, str):
                raise ValueError('最后选用预设无效')
            try:
                self.reference_preset = clean_reference_preset(value.get('reference_preset'))
            except ValueError:
                # 参考预设损坏时回退出厂默认，不影响正常预设读取
                self.reference_preset = default_reference_preset()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.storage_error = True
            self.presets = []
            self.last_preset_id = ''
            self.reference_preset = default_reference_preset()

    def save(self):
        if self.storage_error:
            raise ValueError('配置文件损坏，原文件已保留，请先修复或移走配置文件再保存')
        presets = self._clean(self.presets)
        if not isinstance(self.last_preset_id, str):
            raise ValueError('最后选用预设无效')
        reference = clean_reference_preset(self.reference_preset)
        value = {'schema_version': 1, 'presets': presets, 'last_preset_id': self.last_preset_id,
                 'reference_preset': reference}
        raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError('配置过大（最大 1 MiB），原配置已保留')
        self.storage.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.oss-publisher-', suffix='.tmp', dir=self.storage.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.storage)
            self.presets = presets
            self.reference_preset = reference
        finally:
            Path(name).unlink(missing_ok=True)


def _clean_export_preset(preset: dict) -> dict:
    if not isinstance(preset, dict):
        raise ValueError('预设无效')
    candidate = dict(preset)
    candidate.setdefault('id', 'exported')
    return {key: value for key, value in ConfigStore._clean([candidate])[0].items()
            if key in PRESET_FIELDS}


def export_preset_file(path, preset) -> None:
    target = Path(path)
    if target.exists() and not target.is_file():
        raise ValueError('目标必须是普通文件')
    value = {'schema_version': 1, 'kind': 'oss_publisher_preset', 'preset': _clean_export_preset(preset)}
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError('预设文件过大')
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.oss-preset-', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def import_preset_file(path) -> dict:
    target = Path(path)
    if not target.is_file() or target.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError('预设文件必须是 1 MiB 以内的普通文件')
    raw = target.read_bytes()
    if raw.startswith(b'\xef\xbb\xbf'):
        raise ValueError('预设文件不允许 UTF-8 BOM')
    try:
        value = json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError) as exc:
        raise ValueError('预设文件不是有效 UTF-8 JSON') from exc
    if not isinstance(value, dict):
        raise ValueError('预设文件根节点无效')
    if value.get('kind') == 'oss_publisher_preset':
        preset = value.get('preset')
    elif 'presets' in value:
        presets = value.get('presets')
        if not isinstance(presets, list) or len(presets) != 1:
            raise ValueError('oss_publisher.json 必须只包含一条预设')
        preset = presets[0]
    else:
        preset = value
    if not isinstance(preset, dict):
        raise ValueError('预设对象无效')
    candidate = dict(preset)
    candidate.setdefault('id', 'imported')
    cleaned = ConfigStore._clean([candidate])[0]
    return {key: value for key, value in cleaned.items() if key in PRESET_FIELDS and key != 'id'}
