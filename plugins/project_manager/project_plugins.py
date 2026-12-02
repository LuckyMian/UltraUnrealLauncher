"""工程内插件的编译状态，以及有边界的 Binaries 清理。"""

import json
import os
from pathlib import Path
import re
import shutil

from .build import resolve_engine
from .discovery import inspect_project


def read_descriptor(path: Path) -> dict:
    try:
        from plugins.engine_manager.installed_plugins import read_descriptor as _read
        return _read(path)
    except ImportError:
        text = path.read_text(encoding="utf-8-sig")
        text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/',
                      lambda match: match[0] if match[0].startswith('"') else " ", text)
        text = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',
                      lambda match: match[0] if match[0].startswith('"') else "", text)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("描述文件必须是 JSON 对象")
        return data


def editor_manifest(engine_root: Path):
    try:
        from plugins.engine_manager.binary_status import editor_manifest as _manifest
        return _manifest(engine_root)
    except ImportError as exc:
        raise ValueError("未安装或未启用引擎管理插件，无法读取引擎清单。") from exc


def binary_status(plugin_dir: Path, descriptor: dict, engine_info):
    try:
        from plugins.engine_manager.binary_status import binary_status as _status
        return _status(plugin_dir, descriptor, engine_info)
    except ImportError:
        return {"status": "版本待核实", "status_detail": "未启用引擎管理插件，无法核验插件二进制状态。"}


def is_link(path):
    try:
        return path.is_symlink() or path.is_junction() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False


def plugin_files(root):
    base = root / "Plugins"
    if not base.exists():
        return []
    if is_link(base):
        raise ValueError(f"工程插件目录是链接，不能安全处理：{base}")
    found = []
    for folder, dirs, files in os.walk(base, followlinks=False, onerror=lambda exc: (_ for _ in ()).throw(exc)):
        current = Path(folder)
        linked = [current / name for name in dirs if is_link(current / name)]
        if linked:
            raise ValueError(f"插件目录包含目录链接，不能安全处理：{linked[0]}")
        descriptors = [current / name for name in files if name.lower().endswith(".uplugin")]
        if descriptors:
            if len(descriptors) != 1 or is_link(descriptors[0]):
                raise ValueError(f"插件描述不唯一或为链接：{current}")
            found.extend(descriptors)
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if d not in {"Binaries", "Intermediate", ".git", ".svn"}]
    return found


def has_source(folder, descriptor):
    modules = descriptor.get("Modules", [])
    if not modules or not isinstance(modules, list):
        return False
    for module in modules:
        if not isinstance(module, dict):
            return False
        name = module.get("Name", "")
        if not isinstance(name, str) or not name or Path(name).name != name or ":" in name:
            return False
        source = folder / "Source" / name
        if not (source / (name + ".Build.cs")).is_file() or not any(source.rglob("*.cpp")):
            return False
    return True


def scan_project_plugins(path, selected=""):
    project = inspect_project(path)
    root = Path(project["path"]).parent
    data = read_descriptor(Path(project["path"]))
    references = {r["Name"].casefold(): r for r in data.get("Plugins", [])
                  if isinstance(r, dict) and isinstance(r.get("Name"), str)}
    errors = []
    try:
        engine = resolve_engine(project, selected)
        engine_info = editor_manifest(Path(engine["path"]))
        if engine_info[2]:
            errors.append(engine_info[2])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        engine_info = ("UE4Editor" if project["association"].startswith("4.") else "UnrealEditor", "", str(exc))
        errors.append(f"引擎未匹配，仅检查二进制文件完整性：{exc}")
    rows = []
    for descriptor_file in plugin_files(root):
        name = descriptor_file.stem
        try:
            descriptor = read_descriptor(descriptor_file)
            reference = references.get(name.casefold(), {})
            enabled = reference.get("Enabled", descriptor.get("EnabledByDefault", True)) is not False
            if descriptor.get("SupportedTargetPlatforms") and "Win64" not in descriptor["SupportedTargetPlatforms"]:
                enabled = False
            for allow, deny, value in (("PlatformAllowList", "PlatformDenyList", "Win64"),
                                       ("TargetAllowList", "TargetDenyList", "Editor")):
                if reference.get(allow) and value not in reference[allow] or value in reference.get(deny, []):
                    enabled = False
            result = binary_status(descriptor_file.parent, descriptor, engine_info)
            status = "待编译" if result["status"] == "没有编译" else result["status"]
            if not descriptor.get("Modules"):
                status = "纯Content" if descriptor.get("CanContainContent") else "无需编译"
            elif status == "正常" and "无法确认引擎版本" in result["status_detail"]:
                status = "版本待核实"
            rows.append(dict(name=name, path=str(descriptor_file.parent), enabled=enabled,
                             status=status if enabled else "未启用", detail=result["status_detail"],
                             source=has_source(descriptor_file.parent, descriptor)))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            rows.append(dict(name=name, path=str(descriptor_file.parent), enabled=True,
                             status="检查失败", detail=str(exc), source=False))
    return dict(plugins=rows, pending=sum(r["status"] == "待编译" for r in rows),
                unknown=sum(r["status"] in {"检查失败", "版本待核实"} for r in rows), errors=errors)


def checked_tree(target, root):
    # 删除前统一校验绝对路径、祖先及整棵目录，拒绝 junction / symlink / reparse point。
    resolved = target.resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError(f"清理目标超出工程目录：{target}")
    for parent in (target, *target.parents):
        if is_link(parent):
            raise ValueError(f"清理路径包含链接：{parent}")
        if parent == root:
            break
    count = size = 0
    for folder, dirs, files in os.walk(target, followlinks=False, onerror=lambda exc: (_ for _ in ()).throw(exc)):
        for name in dirs + files:
            entry = Path(folder) / name
            if is_link(entry):
                raise ValueError(f"二进制目录包含链接或重解析点，拒绝清理：{entry}")
            if entry.is_file():
                count += 1
                size += entry.stat().st_size
    return dict(path=str(resolved), files=count, bytes=size)


def cleanup_plan(path):
    project = inspect_project(path)
    root = Path(project["path"]).parent.resolve()
    plugins = plugin_files(root)
    candidates = [root / "Binaries"] + [file.parent / "Binaries" for file in plugins]
    targets = []
    warnings = []
    for target in candidates:
        if is_link(target):
            raise ValueError(f"Binaries 是链接，拒绝清理：{target}")
        if target.exists():
            if not target.is_dir():
                raise ValueError(f"Binaries 不是目录：{target}")
            targets.append(checked_tree(target, root))
            if target.parent != root:
                file = next(file for file in plugins if file.parent == target.parent)
                try:
                    source = has_source(file.parent, read_descriptor(file))
                except (OSError, ValueError, TypeError):
                    source = False
                if not source:
                    warnings.append(f"{file.stem}：源码缺失或不完整，清空后可能需要重新安装插件。")
    return dict(project=project["path"], targets=targets, warnings=warnings)


def clean_binaries(path, approved):
    plan = cleanup_plan(path)
    # 不能接受任意路径；必须与重新生成的白名单及确认过的文件数/大小完全相符。
    if plan != approved:
        raise ValueError("二进制目录或文件数量/大小已变化，请重新预览后确认清理。")
    removed = []
    for row in plan["targets"]:
        target = Path(row["path"])
        checked_tree(target, Path(plan["project"]).parent)
        try:
            shutil.rmtree(target)
        except OSError as exc:
            raise OSError(f"清理失败：{target}；已清空 {len(removed)} 个目录，当前目录可能已部分删除，请检查后重试。{exc}") from exc
        removed.append(str(target))
    return dict(removed=removed)
