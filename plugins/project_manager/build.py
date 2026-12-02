"""工程 Editor 目标构建；复用引擎插件已验证的发现和工具链探测。"""

import json
import os
from pathlib import Path
import re
import subprocess

from .discovery import inspect_project, path_key


def inspect_engine(path):
    try:
        from plugins.engine_manager.discovery import inspect_engine as _inspect
    except ImportError as exc:
        raise ValueError("未安装或未启用引擎管理插件，无法校验 UE 引擎目录。") from exc
    return _inspect(path)


def scan_engines():
    try:
        from plugins.engine_manager.discovery import scan_engines as _scan
    except ImportError as exc:
        raise ValueError("未安装或未启用引擎管理插件，无法自动扫描 UE 引擎。") from exc
    return _scan()


def select_toolchain(engine, version):
    try:
        from plugins.engine_manager.toolchains import select_toolchain as _select
    except ImportError as exc:
        raise ValueError("未安装或未启用引擎管理插件，无法探测 MSVC 编译工具链。") from exc
    return _select(engine, version)


def registered_engine(association):
    if os.name != "nt":
        return None
    import winreg
    for hive, key, value in (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds", association),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\EpicGames\Unreal Engine\{association}", "InstalledDirectory"),
    ):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    path, _ = winreg.QueryValueEx(handle, value)
                    return inspect_engine(path)
            except (OSError, ValueError):
                continue
    return None


def resolve_engine(project, selected="", storage=None):
    if selected:
        return inspect_engine(selected)
    association = project["association"]
    if association:
        registered = registered_engine(association)
        if registered:
            return registered
    else:
        # 原生源码工程可通过父目录中的 Engine 归属引擎。
        for parent in Path(project["path"]).parents:
            if (parent / "Engine/Build/Build.version").is_file():
                return inspect_engine(parent)
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", association):
        raise ValueError("工程未指定已注册引擎，请在编译窗口选择引擎目录。")
    candidates = {path_key(r["path"]): r for r in scan_engines()["engines"]}
    storage = Path(storage) if storage else Path(os.environ["LOCALAPPDATA"]) / "UltraUnrealLauncher/engines.json"
    if storage.is_file():
        data = json.loads(storage.read_text(encoding="utf-8"))
        for row in data["manual_engines"]:
            try:
                engine = inspect_engine(row["path"])
                candidates[path_key(engine["path"])] = engine
            except (OSError, ValueError):
                continue
    matches = [r for r in candidates.values()
               if r["version"] == association or r["version"].startswith(association + ".")]
    if len(matches) != 1:
        raise ValueError(f"UE {association} 匹配到 {len(matches)} 个引擎，请在编译窗口明确选择引擎目录。")
    return matches[0]


def editor_target(project, selected=""):
    targets = []
    source = Path(project["path"]).parent / "Source"
    for file in source.glob("*.Target.cs"):
        text = file.read_text(encoding="utf-8-sig")
        # 忽略注释，避免把注释中的 Editor 目标当作可构建目标。
        text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
        if re.search(r"\bType\s*=\s*TargetType\.Editor\s*;", text):
            name = file.name.removesuffix(".Target.cs")
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                targets.append(name)
    if selected:
        if selected not in targets:
            raise ValueError("指定的 Editor 目标不存在，请填写 Source 下声明 TargetType.Editor 的目标名。")
        return selected
    if len(targets) != 1:
        if not targets:
            raise ValueError("没有找到 C++ Editor Target；纯蓝图工程无需编译，含源码插件的工程需先配置 C++ 工程目标。")
        raise ValueError("存在多个 Editor 目标，请填写目标名：" + "、".join(sorted(targets)))
    return targets[0]


def ubt_command(engine):
    base = Path(engine) / "Engine/Binaries/DotNET"
    legacy = base / "UnrealBuildTool.exe"
    if legacy.is_file():
        return [str(legacy)]
    assembly = base / "UnrealBuildTool/UnrealBuildTool.dll"
    runtimes = sorted((Path(engine) / "Engine/Binaries/ThirdParty/DotNet").glob("**/dotnet.exe"), reverse=True)
    if assembly.is_file() and runtimes:
        return [str(runtimes[0]), str(assembly)]
    raise ValueError("引擎缺少 UnrealBuildTool 或自带 dotnet，请修复引擎；源码引擎需先构建 UBT。")


def build_project(path, selected, target, output, notify=print):
    project = inspect_project(path)
    name = editor_target(project, target)
    engine = resolve_engine(project, selected)
    version_file = Path(engine["path"]) / "Engine/Build/Build.version"
    version_data = json.loads(version_file.read_text(encoding="utf-8-sig"))
    version = ".".join(str(int(version_data[k])) for k in ("MajorVersion", "MinorVersion", "PatchVersion"))
    toolchain = select_toolchain(engine["path"], version)
    command = ubt_command(engine["path"]) + [name, "Win64", "Development", "-Project=" + project["path"],
               "-WaitMutex", "-NoHotReloadFromIDE", "-UTF8Output",
               "-Compiler=" + toolchain["compiler"], "-CompilerVersion=" + toolchain["version"]]
    if tuple(map(int, version.split(".")[:2])) >= (5, 4):
        command.append("-ToolchainVersion=" + toolchain["version"])
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    record = dict(project=project["path"], engine=engine["path"], version=version,
                  target=name, toolchain=toolchain, command=command, status="running")
    try:
        with (output / "build.log").open("w", encoding="utf-8") as log:
            def emit(text):
                log.write(text + "\n")
                log.flush()
                notify(text, flush=True)
            emit(f"工程：{project['path']}\n引擎：{engine['path']}\n目标：{name} Win64 Development")
            emit(f"MSVC：{toolchain['version']}\n选择依据：{toolchain['policy']['source']}")
            emit("执行：" + subprocess.list2cmdline(command))
            with subprocess.Popen(command, cwd=Path(project["path"]).parent, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                  env=dict(os.environ, DOTNET_CLI_UI_LANGUAGE="en", DOTNET_NOLOGO="1")) as process:
                for line in iter(process.stdout.readline, b""):
                    try:
                        text = line.decode("utf-8-sig").rstrip()
                    except UnicodeDecodeError:
                        text = line.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace").rstrip()
                    emit(text)
                code = process.wait()
            record["exit_code"] = code
            if code:
                raise RuntimeError(f"UnrealBuildTool 退出码 {code}；详见 {output / 'build.log'}")
            record["status"] = "succeeded"
            emit("工程编译成功。")
    except Exception as exc:
        record.update(status="failed", error=str(exc))
        raise
    finally:
        (output / "build.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise RuntimeError("请通过 build_worker.py 执行。")
