"""原子持久化项目瘦身/还原元数据（支持全删后恢复 SVN 仓库）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile

from .models import SlimError, SlimRecord, make_record_id, normalize_path_key

MAX_RECORDS_BYTES = 1 << 20


def default_records_path() -> Path:
    local_app = os.environ.get('LOCALAPPDATA')
    if local_app:
        return Path(local_app) / 'UltraUnrealLauncher' / 'oss_slim_records.json'
    return Path.home() / '.local' / 'share' / 'UltraUnrealLauncher' / 'oss_slim_records.json'


class SlimRecordStore:
    """管理 oss_slim_records.json，损坏时保留原文件避免覆盖。"""

    def __init__(self, storage: Path | str | None = None) -> None:
        self.storage = Path(storage) if storage else default_records_path()
        self.storage_error = False
        self.records: list[SlimRecord] = []
        self.load()

    def load(self) -> None:
        self.storage_error = False
        self.records = []
        if not self.storage.exists():
            return
        try:
            meta = self.storage.stat()
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_RECORDS_BYTES:
                raise ValueError('瘦身记录文件非法或过大')
            raw = self.storage.read_bytes()
            data = json.loads(raw.decode('utf-8'))
            if not isinstance(data, dict) or data.get('schema_version') != 1:
                raise ValueError('不支持的瘦身记录格式')
            raw_records = data.get('records', [])
            if not isinstance(raw_records, list):
                raise ValueError('records 必须为列表')
            seen: set[str] = set()
            loaded: list[SlimRecord] = []
            for item in raw_records:
                if not isinstance(item, dict):
                    continue
                rec = SlimRecord.from_dict(item)
                if not rec.local_project_root:
                    continue
                if not rec.id:
                    rec.id = make_record_id(rec.local_project_root)
                if rec.id in seen:
                    continue
                seen.add(rec.id)
                loaded.append(rec)
            self.records = loaded
        except (OSError, ValueError, TypeError, KeyError):
            self.storage_error = True
            self.records = []

    def save(self) -> None:
        if self.storage_error:
            raise SlimError(
                f'瘦身记录文件已损坏，原文件已保留，请先修复或移走后再操作：{self.storage}',
                'ERR_STORE_CORRUPT',
            )
        payload = {
            'schema_version': 1,
            'records': [rec.to_dict() for rec in self.records],
        }
        raw = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        if len(raw) > MAX_RECORDS_BYTES:
            raise SlimError('瘦身记录文件超过 1 MiB 限制', 'ERR_STORE_TOO_LARGE')
        self.storage.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix='.oss-slim-', suffix='.tmp', dir=self.storage.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, self.storage)
        finally:
            Path(tmp_name).unlink(missing_ok=True)

    def upsert(self, record: SlimRecord) -> SlimRecord:
        if not record.local_project_root:
            raise SlimError('记录缺少本地项目路径', 'ERR_INVALID_ARGS')
        rec_id = record.id or make_record_id(record.local_project_root)
        record.id = rec_id
        target_key = normalize_path_key(record.local_project_root)
        replaced = False
        for idx, existing in enumerate(self.records):
            if existing.id == rec_id or normalize_path_key(existing.local_project_root) == target_key:
                # 保留已有的有效 svn_url 等字段，避免被空字符串覆盖
                if not record.svn_url and existing.svn_url:
                    record.svn_url = existing.svn_url
                if not record.svn_repo_root and existing.svn_repo_root:
                    record.svn_repo_root = existing.svn_repo_root
                if not record.release_svn_url and existing.release_svn_url:
                    record.release_svn_url = existing.release_svn_url
                if not record.release_dir and existing.release_dir:
                    record.release_dir = existing.release_dir
                if not record.preset_id and existing.preset_id:
                    record.preset_id = existing.preset_id
                self.records[idx] = record
                replaced = True
                break
        if not replaced:
            self.records.insert(0, record)
        self.save()
        return record

    def get_by_project_root(self, project_root: str | Path) -> SlimRecord | None:
        target_key = normalize_path_key(project_root)
        if not target_key:
            return None
        for rec in self.records:
            if normalize_path_key(rec.local_project_root) == target_key:
                return rec
        return None

    def get_by_id(self, record_id: str) -> SlimRecord | None:
        for rec in self.records:
            if rec.id == record_id:
                return rec
        return None

    def delete(self, record_id: str) -> bool:
        before = len(self.records)
        self.records = [rec for rec in self.records if rec.id != record_id]
        if len(self.records) != before:
            self.save()
            return True
        return False
