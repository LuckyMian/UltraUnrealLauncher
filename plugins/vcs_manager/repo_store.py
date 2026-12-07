"""SVN 全局仓库列表的多配置持久化与 JSON 导入导出。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
from uuid import uuid4

from PySide6.QtCore import QStandardPaths


MAX_CONFIG_BYTES = 1 << 20  # 1 MiB
PROFILE_EXPORT_KIND = "vcs_svn_repo_profile"
SCAN_SKIP_DIRS = frozenset({
    ".git",
    ".svn",
    ".vs",
    "__pycache__",
    "binaries",
    "intermediate",
    "saved",
    "deriveddatacache",
    "node_modules",
})


def default_repo_store_path() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    return Path(base) / "UltraUnrealLauncher" / "vcs_svn_repos.json"


def normalize_repo_path(path: str | Path) -> str:
    text = str(path or "").strip().strip('"')
    if not text:
        return ""
    return os.path.normpath(text)


def repo_path_key(path: str | Path) -> str:
    norm = normalize_repo_path(path)
    return os.path.normcase(norm) if norm else ""


def clean_repo_entries(repos: object) -> list[dict]:
    if not isinstance(repos, list):
        raise ValueError("仓库列表必须为数组")
    cleaned: list[dict] = []
    seen_keys: set[str] = set()
    for entry in repos:
        if not isinstance(entry, dict):
            raise ValueError("仓库条目格式无效")
        raw_path = entry.get("path", "")
        if not isinstance(raw_path, str):
            raise ValueError("仓库路径必须为字符串")
        norm_path = normalize_repo_path(raw_path)
        if not norm_path:
            continue
        key = repo_path_key(norm_path)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        raw_name = entry.get("name", "")
        if raw_name is not None and not isinstance(raw_name, str):
            raise ValueError("仓库名称必须为字符串")
        name = (raw_name or "").strip() or Path(norm_path).name or norm_path

        enabled = entry.get("enabled", True)
        if type(enabled) is not bool:
            raise ValueError("enabled 必须为布尔值")

        pull_only = entry.get("pull_only", False)
        if type(pull_only) is not bool:
            raise ValueError("pull_only 必须为布尔值")

        raw_note = entry.get("note", "")
        if raw_note is not None and not isinstance(raw_note, str):
            raise ValueError("note 必须为字符串")

        cleaned.append(
            {
                "name": name,
                "path": norm_path,
                "enabled": enabled,
                "pull_only": pull_only,
                "note": (raw_note or "").strip(),
            }
        )
    return cleaned


def clean_profile(profile: object, *, require_id: bool = True) -> dict:
    if not isinstance(profile, dict):
        raise ValueError("配置项格式无效")
    pid = profile.get("id", "")
    if require_id:
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError("配置 ID 缺失")
        pid = pid.strip()
    else:
        pid = str(pid or "").strip()

    raw_name = profile.get("name", "")
    if raw_name is not None and not isinstance(raw_name, str):
        raise ValueError("配置名称必须为字符串")
    name = (raw_name or "").strip() or "未命名配置"
    repos = clean_repo_entries(profile.get("repos", []))
    result = {"name": name, "repos": repos}
    if pid:
        result["id"] = pid
    return result


def _atomic_write_json(target: Path, payload: dict, *, prefix: str) -> None:
    if target.exists() and not target.is_file():
        raise ValueError("目标必须是普通文件")
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("配置文件过大（最大 1 MiB）")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, target)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def _read_json_file(target: Path) -> dict:
    metadata = target.stat()
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError("配置必须是普通文件")
    if metadata.st_size > MAX_CONFIG_BYTES:
        raise ValueError("配置文件过大（最大 1 MiB）")
    with target.open("rb") as stream:
        raw = stream.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("配置文件过大（最大 1 MiB）")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("配置文件不允许 UTF-8 BOM")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("配置文件不是有效的 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("配置根节点必须为 JSON 对象")
    return value


class SvnRepoStore:
    """原子持久化 SVN 仓库配置集合，始终记录并恢复上次关闭时选中的配置。"""

    def __init__(self, storage: Path | None = None) -> None:
        self.storage = Path(storage) if storage else default_repo_store_path()
        self.storage_error = False
        self.storage_error_message = ""
        self.profiles: list[dict] = []
        self.last_profile_id = ""
        self.last_tab_index = 0
        self.load()

    @staticmethod
    def _clean_profiles(profiles: object) -> list[dict]:
        if not isinstance(profiles, list):
            raise ValueError("配置列表必须为数组")
        cleaned: list[dict] = []
        seen_ids: set[str] = set()
        for raw in profiles:
            item = clean_profile(raw, require_id=True)
            if item["id"] in seen_ids:
                raise ValueError(f"配置 ID 重复：{item['id']}")
            seen_ids.add(item["id"])
            cleaned.append(item)
        return cleaned

    def load(self) -> None:
        self.storage_error = False
        self.storage_error_message = ""
        self.profiles = []
        self.last_profile_id = ""
        self.last_tab_index = 0
        if not self.storage.exists():
            return
        try:
            value = _read_json_file(self.storage)
            if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
                raise ValueError("不支持的配置格式版本")
            self.profiles = self._clean_profiles(value.get("profiles", []))
            last_id = value.get("last_profile_id", "")
            if not isinstance(last_id, str):
                raise ValueError("last_profile_id 必须为字符串")
            self.last_profile_id = last_id.strip()
            tab_idx = value.get("last_tab_index", 0)
            if type(tab_idx) is not int or tab_idx < 0:
                tab_idx = 0
            self.last_tab_index = tab_idx
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.storage_error = True
            self.storage_error_message = str(exc)
            self.profiles = []
            self.last_profile_id = ""
            self.last_tab_index = 0

    def save(self) -> None:
        if self.storage_error:
            raise ValueError(
                f"配置文件损坏（{self.storage_error_message}），原文件已保留，请先修复或移走 {self.storage} 再保存"
            )
        profiles = self._clean_profiles(self.profiles)
        if not isinstance(self.last_profile_id, str):
            raise ValueError("last_profile_id 无效")
        tab_idx = self.last_tab_index if (type(self.last_tab_index) is int and self.last_tab_index >= 0) else 0
        payload = {
            "schema_version": 1,
            "last_profile_id": self.last_profile_id.strip(),
            "last_tab_index": tab_idx,
            "profiles": profiles,
        }
        _atomic_write_json(self.storage, payload, prefix=".vcs-svn-repos-")
        self.profiles = profiles

    def get_profile(self, profile_id: str) -> dict | None:
        target = (profile_id or "").strip()
        if not target:
            return None
        for profile in self.profiles:
            if profile["id"] == target:
                return profile
        return None

    def resolve_initial_profile_id(self) -> str:
        """优先返回上次关闭时选中的配置 ID；若不存在才回退到第一项。"""
        if self.last_profile_id and self.get_profile(self.last_profile_id) is not None:
            return self.last_profile_id
        if self.profiles:
            return self.profiles[0]["id"]
        return ""

    def upsert_profile(self, profile: dict, *, set_last: bool = True) -> dict:
        candidate = dict(profile)
        if not str(candidate.get("id") or "").strip():
            candidate["id"] = uuid4().hex
        cleaned = clean_profile(candidate, require_id=True)
        replaced = False
        updated: list[dict] = []
        for item in self.profiles:
            if item["id"] == cleaned["id"]:
                updated.append(cleaned)
                replaced = True
            else:
                updated.append(item)
        if not replaced:
            updated.append(cleaned)

        old_profiles = self.profiles
        old_last = self.last_profile_id
        try:
            self.profiles = updated
            if set_last:
                self.last_profile_id = cleaned["id"]
            self.save()
            return cleaned
        except Exception:
            self.profiles = old_profiles
            self.last_profile_id = old_last
            raise

    def delete_profile(self, profile_id: str) -> str:
        target = (profile_id or "").strip()
        if not target:
            return self.last_profile_id
        old_profiles = self.profiles
        old_last = self.last_profile_id
        try:
            self.profiles = [p for p in self.profiles if p["id"] != target]
            if self.last_profile_id == target:
                self.last_profile_id = self.profiles[0]["id"] if self.profiles else ""
            self.save()
            return self.last_profile_id
        except Exception:
            self.profiles = old_profiles
            self.last_profile_id = old_last
            raise

    def set_last_profile(self, profile_id: str) -> None:
        """切换配置时立即持久化 last_profile_id，确保重启后默认恢复。"""
        if self.storage_error:
            return
        target = (profile_id or "").strip()
        if target and self.get_profile(target) is None:
            return
        if self.last_profile_id == target and self.storage.exists():
            return
        old_last = self.last_profile_id
        try:
            self.last_profile_id = target
            self.save()
        except Exception:
            self.last_profile_id = old_last
            raise

    def set_last_tab_index(self, index: int) -> None:
        if self.storage_error:
            return
        idx = max(0, int(index))
        if self.last_tab_index == idx and self.storage.exists():
            return
        old_idx = self.last_tab_index
        try:
            self.last_tab_index = idx
            self.save()
        except Exception:
            self.last_tab_index = old_idx
            raise


def export_profile_file(path: str | Path, profile: dict) -> None:
    cleaned = clean_profile(profile, require_id=False)
    cleaned.pop("id", None)
    payload = {
        "schema_version": 1,
        "kind": PROFILE_EXPORT_KIND,
        "profile": cleaned,
    }
    _atomic_write_json(Path(path), payload, prefix=".vcs-svn-profile-")


def import_profile_file(path: str | Path) -> dict:
    target = Path(path)
    if not target.is_file():
        raise ValueError("配置文件不存在或不是普通文件")
    value = _read_json_file(target)
    if value.get("kind") == PROFILE_EXPORT_KIND:
        raw_profile = value.get("profile")
    elif "profiles" in value:
        profiles = value.get("profiles")
        if not isinstance(profiles, list) or len(profiles) != 1:
            raise ValueError("所选文件包含多条配置或为空，无法作为单个配置导入")
        raw_profile = profiles[0]
    else:
        raw_profile = value
    cleaned = clean_profile(raw_profile, require_id=False)
    cleaned.pop("id", None)
    if not cleaned.get("name") or cleaned["name"] == "未命名配置":
        stem = target.stem
        for suffix in (".svn_repos", ".vcs_profile", ".profile"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        if stem:
            cleaned["name"] = stem
    return cleaned


def scan_svn_subdirectories(parent_dir: str | Path, *, max_depth: int = 2) -> list[dict]:
    """兼容接口，仅返回扫描到的 SVN 仓库。"""
    return [item for item in scan_vcs_subdirectories(parent_dir, max_depth=max_depth) if item["vcs_type"] == "svn"]


def scan_vcs_subdirectories(parent_dir: str | Path, *, max_depth: int = 2) -> list[dict]:
    """扫描指定父目录下的 SVN / Git 仓库，并为每条结果标记 ``vcs_type``。"""
    root = Path(parent_dir)
    if not root.is_dir():
        return []
    found: list[dict] = []
    seen_keys: set[str] = set()

    def _walk(current: Path, depth: int) -> None:
        marker = "svn" if (current / ".svn").exists() else "git" if (current / ".git").exists() else ""
        if marker:
            norm = normalize_repo_path(current)
            key = repo_path_key(norm)
            if key and key not in seen_keys:
                seen_keys.add(key)
                found.append(
                    {
                        "name": current.name or norm,
                        "path": norm,
                        "enabled": True,
                        "note": "",
                        "vcs_type": marker,
                    }
                )
            return
        if depth >= max_depth:
            return
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for child in children:
            if not child.is_dir() or child.is_symlink():
                continue
            if child.name.lower() in SCAN_SKIP_DIRS or child.name.startswith("."):
                continue
            _walk(child, depth + 1)

    _walk(root, 0)
    found.sort(key=lambda item: (item["name"].lower(), item["path"].lower()))
    return found
