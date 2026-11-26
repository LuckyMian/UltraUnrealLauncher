"""从本机 UE/Epic 配置和已知工程目录发现工程，不修改外部配置。"""

import json
import os
from pathlib import Path
import re


def path_key(path):
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def inspect_project(value):
    path = Path(value).expanduser().resolve()
    if path.is_dir():
        candidates = list(path.glob("*.uproject"))
        if len(candidates) != 1:
            raise ValueError("请选择 .uproject 文件，或仅包含一个 .uproject 的工程目录。")
        path = candidates[0]
    if path.suffix.lower() != ".uproject" or not path.is_file():
        raise ValueError(f"工程文件不存在或不是 .uproject：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"工程描述读取失败：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"工程描述必须是 JSON 对象：{path}")
    association = data.get("EngineAssociation", "")
    if not isinstance(association, str):
        raise ValueError(f"EngineAssociation 格式无效：{path}")
    version = association if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", association) else "自定义引擎" if association else "未指定"
    thumbnail = path.parent / "Saved/AutoScreenshot.png"
    return dict(path=str(path), name=path.stem, version=version,
                association=association, description=str(data.get("Description", "")),
                thumbnail=str(thumbnail) if thumbnail.is_file() else "", warning="")


def config_files(local):
    unreal = local / "UnrealEngine"
    if unreal.is_dir():
        for version in unreal.iterdir():
            if version.is_dir():
                for platform in ("Windows", "WindowsEditor"):
                    file = version / "Saved/Config" / platform / "EditorSettings.ini"
                    if file.is_file():
                        yield file
    for platform in ("Windows", "WindowsEditor"):
        file = local / "EpicGamesLauncher/Saved/Config" / platform / "GameUserSettings.ini"
        if file.is_file():
            yield file


def default_documents():
    if os.name == "nt":
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0:
            return Path(buffer.value)
    return Path.home() / "Documents"


def scan_projects(manual=(), local=None, documents=None):
    local = Path(local) if local is not None else Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    documents = Path(documents) if documents is not None else default_documents()
    roots = {path_key(documents / "Unreal Projects"): documents / "Unreal Projects"}
    candidates = {}
    errors = []

    def candidate(path, source, recent="", added=""):
        key = path_key(path)
        row = candidates.setdefault(key, dict(path=str(path), sources=set(), recent="", added=""))
        row["sources"].add(source)
        row["recent"] = max(row["recent"], recent)
        row["added"] = max(row["added"], added)

    try:
        files = list(config_files(local))
    except OSError as exc:
        files = []
        errors.append(f"配置目录读取失败：{exc}")
    for file in files:
        try:
            section = ""
            raw = file.read_bytes()
            encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            for line in raw.decode(encoding, errors="replace").splitlines():
                line = line.strip()
                if line.startswith("["):
                    section = line
                if section not in ("[/Script/UnrealEd.EditorSettings]", "[Launcher]"):
                    continue
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.lstrip("+").lower()
                value = value.strip()
                if key == "createdprojectpaths" and value.strip('"'):
                    root = Path(value.strip('"'))
                    roots[path_key(root)] = root
                elif key == "recentlyopenedprojectfiles":
                    match = re.search(r'ProjectName="([^"]+)"', value)
                    path = match.group(1) if match else value.strip('"')
                    date = re.search(r'LastOpenTime=([\d.:-]+)', value)
                    if path.lower().endswith(".uproject"):
                        candidate(path, "最近打开", date.group(1) if date else "")
        except OSError as exc:
            errors.append(f"{file}：{exc}")
    for root in roots.values():
        try:
            if not root.is_dir():
                continue
            # 与工程浏览器目录结构一致：搜索根目录及其一级工程子目录。
            for entry in root.iterdir():
                if entry.is_file() and entry.suffix.lower() == ".uproject":
                    candidate(entry, "目录发现")
                elif entry.is_dir() and not entry.is_symlink() and not entry.is_junction():
                    for project in entry.glob("*.uproject"):
                        candidate(project, "目录发现")
        except OSError as exc:
            errors.append(f"{root}：{exc}")
    for row in manual:
        candidate(row["path"], "手动添加", added=row.get("added", ""))
    projects = []
    for row in candidates.values():
        try:
            project = inspect_project(row["path"])
        except (OSError, ValueError) as exc:
            project = dict(path=row["path"], name=Path(row["path"]).stem,
                           version="未知", association="", thumbnail="", description="", warning=str(exc))
        project.update(source="、".join(sorted(row["sources"])), recent=row["recent"], added=row["added"])
        projects.append(project)
    return dict(projects=projects, errors=errors)
