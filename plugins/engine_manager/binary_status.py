"""检查当前 Win64 编辑器所需的插件模块及构建标识。"""

import json
from pathlib import Path


def editor_manifest(engine: Path | str) -> tuple[str, str, str]:
    engine = Path(engine)
    binaries = engine / "Engine/Binaries/Win64"
    editor = "UnrealEditor" if (binaries / "UnrealEditor.exe").is_file() else "UE4Editor"
    try:
        data = json.loads((binaries / f"{editor}.modules").read_text(encoding="utf-8-sig"))
        build_id = data.get("BuildId")
        if not isinstance(build_id, str) or not build_id:
            raise ValueError("BuildId 缺失")
        return editor, build_id, ""
    except (OSError, ValueError, AttributeError) as exc:
        return editor, "", f"当前引擎构建标识无法读取：{exc}"


def supports_editor(module: dict) -> bool:
    for current, allow, deny in (
        ("Win64", "PlatformAllowList", "PlatformDenyList"),
        ("Win64", "WhitelistPlatforms", "BlacklistPlatforms"),
        ("Editor", "TargetAllowList", "TargetDenyList"),
        ("Editor", "WhitelistTargets", "BlacklistTargets"),
        ("Development", "TargetConfigurationAllowList", "TargetConfigurationDenyList"),
        ("Development", "WhitelistTargetConfigurations", "BlacklistTargetConfigurations"),
    ):
        if module.get(allow) and current not in module[allow]:
            return False
        if current in (module.get(deny) or []):
            return False
    if module.get("HasExplicitPlatforms") and not module.get("PlatformAllowList"):
        return False
    return module.get("Type") not in {"Program", "CookedOnly"}


def binary_status(folder: Path | str, descriptor: dict, engine_info: tuple[str, str, str]) -> dict:
    folder = Path(folder)
    def result(status, detail):
        return {"status": status, "status_detail": detail}

    modules = descriptor.get("Modules", [])
    if not isinstance(modules, list) or any(not isinstance(m, dict) or not m.get("Name") for m in modules):
        return result("没有编译", "模块描述无效，无法检查二进制。")
    if not modules:
        if descriptor.get("CanContainContent") is True:
            return result("纯Content", "无 C++ 模块，内容插件无需编译。")
        return result("没有编译", "未声明模块或内容插件标记，无法确认插件状态。")
    required = [m["Name"] for m in modules if supports_editor(m)]
    if not required:
        return result("正常", "当前 Win64 编辑器目标不需要加载此插件的模块；其他目标未检查。")
    editor, engine_id, engine_error = engine_info
    binaries = folder / "Binaries/Win64"
    manifest = binaries / f"{editor}.modules"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        mapped = data.get("Modules")
        if not isinstance(mapped, dict):
            raise ValueError("Modules 映射无效")
        missing = []
        for name in required:
            filename = mapped.get(name)
            if (not isinstance(filename, str) or not filename.lower().endswith(".dll")
                    or "/" in filename or "\\" in filename or ":" in filename
                    or not (binaries / filename).is_file() or (binaries / filename).stat().st_size == 0):
                missing.append(name)
        if missing:
            return result("没有编译", "缺少 Win64 编辑器模块二进制或文件为空：" + "、".join(missing))
        plugin_id = data.get("BuildId")
        if engine_id and isinstance(plugin_id, str) and plugin_id:
            if plugin_id != engine_id:
                return result("没有编译", f"二进制与当前引擎构建不匹配，需重新编译。引擎 BuildId：{engine_id}；插件 BuildId：{plugin_id}")
            return result("正常", f"Win64 编辑器模块二进制完整，BuildId 与当前引擎一致：{engine_id}。未验证运行时依赖或其他目标。")
        return result("正常", "Win64 编辑器模块二进制完整，但无法确认引擎版本：" +
                      (engine_error or "插件清单缺少 BuildId。"))
    except (OSError, ValueError, AttributeError) as exc:
        return result("没有编译", f"Win64 编辑器模块清单缺失或读取失败：{manifest.name}；{exc}")
