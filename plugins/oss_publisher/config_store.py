"""Atomic non-sensitive presets. Damaged settings are retained for repair."""
import json
import os
from pathlib import Path
import stat
import tempfile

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
    'clean_cooked_before_full_cook', 'prune_orphan_cooked_after_stage',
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
}


class ConfigStore:
    def __init__(self, storage: Path | None = None):
        self.storage = Path(storage) if storage else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.GenericDataLocation)) / 'UltraUnrealLauncher/oss_publisher.json'
        self.storage_error = False
        self.presets = []
        self.last_preset_id = ''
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
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.storage_error = True
            self.presets = []
            self.last_preset_id = ''

    def save(self):
        if self.storage_error:
            raise ValueError('配置文件损坏，原文件已保留，请先修复或移走配置文件再保存')
        presets = self._clean(self.presets)
        if not isinstance(self.last_preset_id, str):
            raise ValueError('最后选用预设无效')
        value = {'schema_version': 1, 'presets': presets, 'last_preset_id': self.last_preset_id}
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
