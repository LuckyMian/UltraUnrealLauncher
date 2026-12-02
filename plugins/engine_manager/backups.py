"""本机项目内的插件快照、来源元数据与跨引擎版本还原。"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

try:
    from .installer import install_plugin, install_project_plugin, is_link, validate_plugin
    from .installed_plugins import read_descriptor, resolve_project_engine, scan_installed_plugins, scan_project_plugins
except ImportError:
    from installer import install_plugin, install_project_plugin, is_link, validate_plugin
    from installed_plugins import read_descriptor, resolve_project_engine, scan_installed_plugins, scan_project_plugins


BACKUP_VERSION_RE = re.compile(r"(?:\d+\.\d+(?:\.\d+)?|project)")


def engine_version(engine_path: str | Path) -> str:
    try:
        data = json.loads((Path(engine_path) / "Engine/Build/Build.version").read_text(encoding="utf-8-sig"))
        numbers = [data[key] for key in ("MajorVersion", "MinorVersion", "PatchVersion")]
        if any(type(number) is not int or number < 0 for number in numbers):
            raise ValueError("版本号无效")
        return ".".join(map(str, numbers))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("无法读取完整引擎版本，不能匹配备份；请检查 Engine/Build/Build.version。") from exc


def pending_backup(backup_root: str | Path, token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("备份任务标识无效")
    base = Path(backup_root).resolve()
    stage = base / (".pending-" + token)
    if stage.resolve().parent != base or is_link(stage):
        raise ValueError("备份暂存路径无效")
    return stage


def cleanup_backup(backup_root: str | Path, token: str):
    stage = pending_backup(backup_root, token)
    if stage.exists():
        shutil.rmtree(stage)


def inventory(payload: Path) -> list[dict]:
    result = []
    def walk_error(error):
        raise error
    for current, directories, files in os.walk(payload, followlinks=False, onerror=walk_error):
        for name in directories + files:
            if is_link(Path(current) / name):
                raise ValueError("备份内容包含链接，不能处理。")
        for name in sorted(files):
            path = Path(current) / name
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            result.append({"path": path.relative_to(payload).as_posix(), "size": path.stat().st_size,
                           "sha256": digest.hexdigest()})
    return sorted(result, key=lambda row: row["path"])


def backup_plugin(engine_path: str | Path, plugin_path: str | Path, plugin_id: str,
                  backup_root: str | Path, token: str | None = None) -> dict:
    engine = Path(engine_path).resolve()
    source = Path(plugin_path).resolve()
    version = engine_version(engine)
    if not source.is_relative_to(engine / "Engine/Plugins") or source == engine / "Engine/Plugins":
        raise ValueError("只能备份当前引擎内的独立插件。")
    result = scan_installed_plugins(engine)
    if not any(row["id"] == plugin_id and Path(row["path"]).resolve() == source for row in result["plugins"]):
        raise ValueError("所选插件已变化、属于引擎自带项或不存在，请刷新列表。")
    plan = validate_plugin(source)
    if plan["id"] != plugin_id:
        raise ValueError("插件描述与所选记录不一致。")
    base = Path(backup_root).resolve()
    if base.is_relative_to(source) or source.is_relative_to(base):
        raise ValueError("备份目录不能与插件来源目录重叠。")
    backup_id = token or uuid4().hex
    stage = pending_backup(base, backup_id)
    destination = base / version / backup_id
    if stage.exists() or destination.exists():
        raise ValueError("备份任务目录已存在，请重试。")
    data = read_descriptor(source / f"{plugin_id}.uplugin")
    try:
        stage.mkdir(parents=True)
        payload = stage / "plugin"
        shutil.copytree(source, payload)
        validate_plugin(payload)
        record = {"schema_version": 1, "backup_id": backup_id,
                  "created_at": datetime.now(timezone.utc).isoformat(),
                  "engine_version": version, "source_engine_path": str(engine),
                  "source_plugin_path": str(source),
                  "source_plugin_relative_path": source.relative_to(engine / "Engine/Plugins").as_posix(),
                  "plugin_id": plugin_id, "plugin_name": str(data.get("FriendlyName") or plugin_id),
                  "plugin_version": str(data.get("VersionName") or data.get("Version") or "未提供"),
                  "payload_directory": "plugin", "files": inventory(payload)}
        (stage / "backup.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        destination.parent.mkdir(parents=True, exist_ok=True)
        stage.rename(destination)
    finally:
        cleanup_backup(base, backup_id)
    return {"id": plugin_id, "path": str(destination), "record_path": str(destination / "backup.json"),
            "engine_version": version}


def read_backup(record_path: str | Path, backup_root: str | Path) -> dict:
    base = Path(backup_root).resolve()
    record_path = Path(record_path).absolute()
    if record_path.name != "backup.json" or not record_path.resolve().is_relative_to(base):
        raise ValueError("备份记录不在项目备份目录内。")
    cursor = record_path
    while cursor != base and cursor != cursor.parent:
        if is_link(cursor):
            raise ValueError("备份路径包含链接。")
        cursor = cursor.parent
    data = json.loads(record_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("payload_directory") != "plugin":
        raise ValueError("备份元数据格式无效。")
    for key in ("backup_id", "engine_version", "plugin_id", "plugin_name", "plugin_version", "created_at",
                "source_engine_path", "source_plugin_path", "source_plugin_relative_path"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise ValueError(f"备份缺少字段：{key}")
    if not BACKUP_VERSION_RE.fullmatch(data["engine_version"]) or not re.fullmatch(r"[0-9a-f]{32}", data["backup_id"]):
        raise ValueError("备份版本或标识无效。")
    if record_path.parent.name != data["backup_id"] or record_path.parent.parent.name != data["engine_version"]:
        raise ValueError("备份目录与元数据不一致。")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", data["plugin_id"]):
        raise ValueError("插件标识无效。")
    datetime.fromisoformat(data["created_at"])
    payload = record_path.parent / "plugin"
    if is_link(payload) or not payload.is_dir() or not (payload / (data["plugin_id"] + ".uplugin")).is_file():
        raise ValueError("备份插件文件缺失。")
    files = data.get("files")
    if not isinstance(files, list) or not files or any(not isinstance(row, dict) or
            not isinstance(row.get("path"), str) or type(row.get("size")) is not int or
            not isinstance(row.get("sha256"), str) for row in files):
        raise ValueError("备份文件校验清单无效。")
    return {**data, "record_path": str(record_path.resolve()), "payload_path": str(payload.resolve())}


def scan_backups(engine_path: str | Path, backup_root: str | Path) -> dict:
    version = engine_version(engine_path)
    directory = Path(backup_root).resolve()
    records = []
    errors = []
    if directory.is_dir():
        for version_directory in directory.iterdir():
            if not version_directory.is_dir() or not BACKUP_VERSION_RE.fullmatch(version_directory.name):
                continue
            if is_link(version_directory):
                errors.append(f"{version_directory.name}：备份路径包含链接。")
                continue
            try:
                entries = list(version_directory.iterdir())
            except OSError as exc:
                errors.append(f"{version_directory.name}：{exc}")
                continue
            for entry in entries:
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                try:
                    data = read_backup(entry / "backup.json", backup_root)
                    records.append({key: value for key, value in data.items() if key != "files"})
                except (OSError, ValueError, TypeError) as exc:
                    errors.append(f"{version_directory.name}/{entry.name}：{exc}")
    return {"backups": sorted(records, key=lambda row: row["created_at"], reverse=True),
            "engine_version": version, "errors": errors}


def restore_backup(engine_path: str | Path, record_path: str | Path, backup_root: str | Path,
                   token: str | None = None) -> dict:
    data = read_backup(record_path, backup_root)
    version = engine_version(engine_path)
    payload = Path(data["payload_path"])
    plan = validate_plugin(payload)
    if plan["id"] != data["plugin_id"] or inventory(payload) != data["files"]:
        raise ValueError("备份文件校验失败，内容已变化或损坏，未执行还原。")
    result = install_plugin(engine_path, payload, token)
    return {**result, "record_path": str(record_path), "engine_version": version,
            "backup_engine_version": data["engine_version"]}


def _project_backup_version(project_path: str | Path, engine_path: str | Path = "") -> tuple[str, str]:
    engine, association, _ = resolve_project_engine(project_path, engine_path)
    if engine is not None:
        return engine_version(engine["path"]), str(Path(engine["path"]).resolve())
    if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", association):
        return association, str(Path(project_path).expanduser().resolve())
    return "project", str(Path(project_path).expanduser().resolve())


def backup_project_plugin(project_path: str | Path, plugin_path: str | Path, plugin_id: str,
                          backup_root: str | Path, token: str | None = None,
                          engine_path: str | Path = "") -> dict:
    uproject = Path(project_path).expanduser().resolve()
    project_root = uproject.parent.resolve()
    plugins_root = project_root / "Plugins"
    source = Path(plugin_path).resolve()
    if not source.is_relative_to(plugins_root) or source == plugins_root:
        raise ValueError("只能备份当前工程 Plugins 目录内的独立插件。")
    result = scan_project_plugins(uproject, engine_path)
    if not any(row["id"] == plugin_id and Path(row["path"]).resolve() == source for row in result["plugins"]):
        raise ValueError("所选工程插件已变化或不存在，请刷新列表。")
    plan = validate_plugin(source)
    if plan["id"] != plugin_id:
        raise ValueError("插件描述与所选记录不一致。")
    base = Path(backup_root).resolve()
    if base.is_relative_to(source) or source.is_relative_to(base):
        raise ValueError("备份目录不能与插件来源目录重叠。")
    version, source_engine_path = _project_backup_version(uproject, engine_path)
    backup_id = token or uuid4().hex
    stage = pending_backup(base, backup_id)
    destination = base / version / backup_id
    if stage.exists() or destination.exists():
        raise ValueError("备份任务目录已存在，请重试。")
    data = read_descriptor(source / f"{plugin_id}.uplugin")
    try:
        stage.mkdir(parents=True)
        payload = stage / "plugin"
        shutil.copytree(source, payload)
        validate_plugin(payload)
        record = {
            "schema_version": 1,
            "backup_id": backup_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "engine_version": version,
            "source_scope": "project",
            "source_project_path": str(uproject),
            "source_engine_path": source_engine_path,
            "source_plugin_path": str(source),
            "source_plugin_relative_path": source.relative_to(plugins_root).as_posix(),
            "plugin_id": plugin_id,
            "plugin_name": str(data.get("FriendlyName") or plugin_id),
            "plugin_version": str(data.get("VersionName") or data.get("Version") or "未提供"),
            "payload_directory": "plugin",
            "files": inventory(payload),
        }
        (stage / "backup.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        destination.parent.mkdir(parents=True, exist_ok=True)
        stage.rename(destination)
    finally:
        cleanup_backup(base, backup_id)
    return {"id": plugin_id, "path": str(destination), "record_path": str(destination / "backup.json"),
            "engine_version": version}


def scan_project_backups(project_path: str | Path, backup_root: str | Path, engine_path: str | Path = "") -> dict:
    version, _ = _project_backup_version(project_path, engine_path)
    directory = Path(backup_root).resolve()
    records = []
    errors = []
    if directory.is_dir():
        for version_directory in directory.iterdir():
            if not version_directory.is_dir() or not BACKUP_VERSION_RE.fullmatch(version_directory.name):
                continue
            if is_link(version_directory):
                errors.append(f"{version_directory.name}：备份路径包含链接。")
                continue
            try:
                entries = list(version_directory.iterdir())
            except OSError as exc:
                errors.append(f"{version_directory.name}：{exc}")
                continue
            for entry in entries:
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                try:
                    data = read_backup(entry / "backup.json", backup_root)
                    records.append({key: value for key, value in data.items() if key != "files"})
                except (OSError, ValueError, TypeError) as exc:
                    errors.append(f"{version_directory.name}/{entry.name}：{exc}")
    return {"backups": sorted(records, key=lambda row: row["created_at"], reverse=True),
            "engine_version": version, "errors": errors}


def restore_project_backup(project_path: str | Path, record_path: str | Path, backup_root: str | Path,
                           token: str | None = None, engine_path: str | Path = "") -> dict:
    data = read_backup(record_path, backup_root)
    version, _ = _project_backup_version(project_path, engine_path)
    payload = Path(data["payload_path"])
    plan = validate_plugin(payload)
    if plan["id"] != data["plugin_id"] or inventory(payload) != data["files"]:
        raise ValueError("备份文件校验失败，内容已变化或损坏，未执行还原。")
    result = install_project_plugin(project_path, payload, token)
    return {**result, "record_path": str(record_path), "engine_version": version,
            "backup_engine_version": data["engine_version"]}
