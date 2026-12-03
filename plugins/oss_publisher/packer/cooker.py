"""Headless Unreal BuildCookRun wrapper with streaming logs and cancellation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

from .config import PackError

_COOK_PROGRESS = re.compile(r"Cooked packages\s+(\d+)\s+Packages Remain\s+(\d+)", re.IGNORECASE)
_COOK_SUMMARY = re.compile(r"Packages Cooked:\s*(\d+),\s*Packages Incrementally Skipped:\s*(\d+)")
VALID_SHADER_FORMATS = ("SM6", "SM5", "PROJECT")
DEFAULT_SHADER_FORMATS = ("SM6",)


def normalize_shader_formats(value) -> tuple[str, ...]:
    """规范化目标着色器格式，默认仅 SM6，PROJECT 沿用工程设置。"""
    if value is None:
        return DEFAULT_SHADER_FORMATS
    if isinstance(value, str):
        raw_items = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raise PackError("shader_formats 必须为列表或逗号分隔字符串", "ERR_INVALID_ARGS")
    normalized = set()
    for item in raw_items:
        if not isinstance(item, str):
            raise PackError("shader_formats 的每项必须为字符串", "ERR_INVALID_ARGS")
        upper = item.strip().upper()
        if upper not in VALID_SHADER_FORMATS:
            raise PackError(f"不支持的着色器格式: {item}（仅支持 SM6、SM5、PROJECT）", "ERR_INVALID_ARGS")
        normalized.add(upper)
    if not normalized:
        raise PackError("着色器格式至少选择 SM6 或 SM5 中的一项", "ERR_INVALID_ARGS")
    if "PROJECT" in normalized and len(normalized) > 1:
        raise PackError("沿用工程设置时不能同时指定 SM6 或 SM5", "ERR_INVALID_ARGS")
    return tuple(fmt for fmt in VALID_SHADER_FORMATS if fmt in normalized)


def _shader_format_cooker_args(shader_formats: tuple[str, ...], platform: str) -> list[str]:
    if shader_formats == ("PROJECT",) or platform.casefold() not in {"win64", "windows"}:
        return []
    section = "[/Script/WindowsTargetPlatform.WindowsTargetSettings]"
    args = [
        f"-ini:Engine:{section}:!D3D12TargetedShaderFormats=ClearArray",
        f"-ini:Engine:{section}:!D3D11TargetedShaderFormats=ClearArray",
        f"-ini:Engine:{section}:!TargetedRHIs=ClearArray",
    ]
    if "SM6" in shader_formats:
        args.append(f"-ini:Engine:{section}:+D3D12TargetedShaderFormats=PCD3D_SM6")
        args.append(f"-ini:Engine:{section}:+TargetedRHIs=PCD3D_SM6")
    if "SM5" in shader_formats:
        args.append(f"-ini:Engine:{section}:+D3D12TargetedShaderFormats=PCD3D_SM5")
        args.append(f"-ini:Engine:{section}:+D3D11TargetedShaderFormats=PCD3D_SM5")
        args.append(f"-ini:Engine:{section}:+TargetedRHIs=PCD3D_SM5")
    return args


def _append_additional_cooker_options(command: list[str], options: list[str]) -> None:
    if options:
        command.append(f"-AdditionalCookerOptions={' '.join(options)}")


@dataclass
class CookRequest:
    project_root: str | Path
    engine_dir: str | Path = ""
    cook_config: str = "Shipping"
    pack_mode: str = "io"
    strategy: str = "patch"
    iterate: bool | None = None
    platform: str = "Win64"
    shader_formats: tuple[str, ...] | list[str] | str | None = None
    log_file: str | Path | None = None


@dataclass
class CookResult:
    project_root: str
    uproject: str
    engine_dir: str
    run_uat: str
    cook_config: str
    pack_mode: str
    strategy: str
    iterate: bool
    command: list[str]
    exit_code: int
    cooked_packages: int = 0
    duration_sec: float = 0.0
    log_file: str = ""
    shader_formats: list[str] = field(default_factory=lambda: list(DEFAULT_SHADER_FORMATS))
    effective_mode: str = ""
    full_cook_reason: str = ""
    recooked_packages: int | None = None
    reused_packages: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class StageRequest:
    project_root: str | Path
    engine_dir: str | Path = ""
    build_dir: str | Path | None = None
    cook_config: str = "Shipping"
    platform: str = "Win64"
    skip_cook: bool | None = None
    shader_formats: tuple[str, ...] | list[str] | str | None = None
    log_file: str | Path | None = None


@dataclass
class StageResult:
    project_root: str
    uproject: str
    engine_dir: str
    run_uat: str
    cook_config: str
    platform: str
    skip_cook: bool
    staging_dir: str
    staged_dir: str
    command: list[str]
    exit_code: int
    duration_sec: float = 0.0
    log_file: str = ""
    non_ufs_manifest: str = ""
    ufs_manifest: str = ""
    shader_formats: list[str] = field(default_factory=lambda: list(DEFAULT_SHADER_FORMATS))

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BuildRequest:
    project_root: str | Path
    engine_dir: str | Path = ""
    platform: str = "Win64"
    configuration: str = "Development"
    target: str = ""
    msvc_version: str = ""
    log_file: str | Path | None = None


@dataclass
class BuildResult:
    project_root: str
    uproject: str
    engine_dir: str
    engine_version: str
    target: str
    platform: str
    configuration: str
    compiler: str
    msvc_version: str
    selection_source: str
    command: list[str]
    exit_code: int
    duration_sec: float = 0.0
    log_file: str = ""
    target_receipt: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _resolve_engine(project_root: Path, engine_dir: str | Path) -> Path:
    if engine_dir:
        return Path(engine_dir).expanduser().resolve()
    from ..engine_resolver import discover_engines, match_engine_for_project
    result = discover_engines()
    match = match_engine_for_project(project_root, result.engines)
    if not match.engine:
        raise PackError(match.message, "ERR_ENGINE_NOT_FOUND")
    return Path(match.engine["path"]).resolve()


def _uproject(root: Path) -> Path:
    candidates = sorted(root.glob("*.uproject"), key=lambda path: path.name.casefold())
    if len(candidates) != 1:
        raise PackError("工程根目录必须包含唯一 .uproject", "ERR_INVALID_ARGS")
    return candidates[0]


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8", "mbcs"):
        try:
            return raw.decode(encoding).rstrip("\r\n")
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace").rstrip("\r\n")


def _terminate(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (AttributeError, OSError):
        process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()


def run_cook(request: CookRequest, emit=None, cancel_event=None) -> CookResult:
    root = Path(request.project_root).expanduser().resolve()
    if request.cook_config not in {"Shipping", "Development"}:
        raise PackError("cook_config 必须为 Shipping 或 Development", "ERR_INVALID_ARGS")
    if request.pack_mode not in {"io", "pak"} or request.strategy not in {"patch", "compact", "full"}:
        raise PackError("pack_mode 或 strategy 无效", "ERR_INVALID_ARGS")
    if not root.is_dir():
        raise PackError("project_root 不存在", "ERR_INVALID_ARGS")
    project = _uproject(root)
    engine = _resolve_engine(root, request.engine_dir)
    batch_dir = engine / "Engine" / "Build" / "BatchFiles"
    run_uat = batch_dir / ("RunUAT.bat" if os.name == "nt" else "RunUAT.sh")
    if os.name != "nt" and not run_uat.is_file():
        run_uat = batch_dir / "RunUAT.bat"
    if not run_uat.is_file():
        raise PackError(f"找不到 RunUAT.bat: {run_uat}", "ERR_ENGINE_NOT_FOUND")
    iterate = request.iterate if request.iterate is not None else request.strategy in {"patch", "compact"}
    shader_formats = normalize_shader_formats(request.shader_formats)
    command = [str(run_uat), "BuildCookRun", f"-project={project}", "-noP4", f"-platform={request.platform}",
               f"-clientconfig={request.cook_config}", "-cook", "-skipstage", "-NoCompileEditor", "-unattended", "-utf8output"]
    if os.name != "nt" and not os.access(run_uat, os.X_OK):
        command.insert(0, "sh")
    if request.pack_mode == "io":
        command.append("-iostore")
    cooker_options = _shader_format_cooker_args(shader_formats, request.platform)
    if iterate:
        command.append("-iterate")
    elif request.iterate is False:
        cooker_options.insert(0, "-forcerecook")
    _append_additional_cooker_options(command, cooker_options)
    if emit:
        shader_label = "沿用工程设置" if shader_formats == ("PROJECT",) else ", ".join(shader_formats)
        emit({"event": "log", "level": "INFO", "message": f"Cook 目标着色器格式：{shader_label}"})
    log_path = Path(request.log_file) if request.log_file else root / "cook.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    cooked = 0
    recooked = reused = None
    invalidation_reason = ""
    full_cook_reason = ""
    code = -1
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    popen_kwargs = {"cwd": str(root), "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
                    "creationflags": creationflags}
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        process = subprocess.Popen(command, **popen_kwargs)
        try:
            for raw in iter(process.stdout.readline, b""):
                if cancel_event is not None and cancel_event.is_set():
                    _terminate(process)
                    raise PackError("操作已取消", "ERR_CANCELLED")
                line = _decode(raw)
                log.write(line + "\n")
                log.flush()
                if emit:
                    emit({"event": "log", "level": "INFO", "message": line})
                if "LogCook:" in line:
                    if iterate and "Invalidating inisettings:" in line and not invalidation_reason:
                        invalidation_reason = line.split("Invalidating inisettings:", 1)[1].strip()
                    if iterate and "FULL COOK:" in line and not full_cook_reason:
                        full_cook_reason = (invalidation_reason or line.split("FULL COOK:", 1)[1].strip()
                                            or "UE 未给出原因")
                        if emit:
                            emit({"event": "log", "level": "WARNING",
                                  "message": f"UE 已转为全量 Cook：{full_cook_reason}"})
                    summary = _COOK_SUMMARY.search(line)
                    if summary:
                        recooked, reused = map(int, summary.groups())
                match = _COOK_PROGRESS.search(line)
                if match:
                    done, remain = (int(match.group(1)), int(match.group(2)))
                    cooked = max(cooked, done)
                    if emit:
                        emit({"event": "progress", "phase": "cook", "completed": done,
                              "total": done + remain, "current_item": ""})
            code = process.wait()
            if process.stdout is not None:
                process.stdout.close()
        except BaseException:
            if process.stdout is not None:
                process.stdout.close()
            if process.poll() is None:
                _terminate(process)
            raise
    if code:
        raise PackError(f"Cook 失败，退出码 {code}", "ERR_COOK_FAILED")
    return CookResult(str(root), str(project), str(engine), str(run_uat), request.cook_config,
                      request.pack_mode, request.strategy, iterate, command, code, cooked,
                      round(time.monotonic() - start, 3), str(log_path), list(shader_formats),
                      effective_mode="incremental" if iterate and not full_cook_reason else "full",
                      full_cook_reason=full_cook_reason, recooked_packages=recooked, reused_packages=reused)


def _resolve_staging_dirs(root: Path, build_dir: str | Path | None, platform: str) -> tuple[Path, Path]:
    platform_subdir = "Windows" if platform.casefold() in {"win64", "windows"} else platform
    if not build_dir:
        return root, root / platform_subdir
    target = Path(build_dir).expanduser().resolve()
    if target.name.casefold() == platform_subdir.casefold():
        return target.parent, target
    return target, target / platform_subdir


def _has_cooked_content(root: Path, platform: str) -> bool:
    platform_subdir = "Windows" if platform.casefold() in {"win64", "windows"} else platform
    cooked = root / "Saved" / "Cooked" / platform_subdir
    if not cooked.is_dir():
        return False
    return any(path.is_file() for path in cooked.rglob("*"))


def run_stage(request: StageRequest, emit=None, cancel_event=None) -> StageResult:
    """无头执行 Build + Stage（不打 Pak），仅生成可执行文件、运行时与 NonUFS/UFS 清单。"""
    root = Path(request.project_root).expanduser().resolve()
    if request.cook_config not in {"Shipping", "Development"}:
        raise PackError("cook_config 必须为 Shipping 或 Development", "ERR_INVALID_ARGS")
    if not root.is_dir():
        raise PackError("project_root 不存在", "ERR_INVALID_ARGS")
    project = _uproject(root)
    engine = _resolve_engine(root, request.engine_dir)
    batch_dir = engine / "Engine" / "Build" / "BatchFiles"
    run_uat = batch_dir / ("RunUAT.bat" if os.name == "nt" else "RunUAT.sh")
    if os.name != "nt" and not run_uat.is_file():
        run_uat = batch_dir / "RunUAT.bat"
    if not run_uat.is_file():
        raise PackError(f"找不到 RunUAT.bat: {run_uat}", "ERR_ENGINE_NOT_FOUND")
    staging_dir, staged_dir = _resolve_staging_dirs(root, request.build_dir, request.platform)
    skip_cook = request.skip_cook if request.skip_cook is not None else _has_cooked_content(root, request.platform)
    shader_formats = normalize_shader_formats(request.shader_formats)
    command = [
        str(run_uat),
        "BuildCookRun",
        f"-project={project}",
        "-noP4",
        f"-platform={request.platform}",
        f"-clientconfig={request.cook_config}",
        "-build",
        "-skipcook" if skip_cook else "-cook",
        "-stage",
        "-skippak",
        "-nodebuginfo",
        f"-stagingdirectory={staging_dir}",
        "-NoCompileEditor",
        "-unattended",
        "-utf8output",
    ]
    if os.name != "nt" and not os.access(run_uat, os.X_OK):
        command.insert(0, "sh")
    if not skip_cook:
        _append_additional_cooker_options(command, _shader_format_cooker_args(shader_formats, request.platform))
    if emit:
        emit({
            "event": "phase",
            "phase": "stage",
            "message": f"正在无头构建运行时 (Build+Stage，{'跳过 Cook' if skip_cook else '含 Cook · 着色器 ' + ', '.join(shader_formats)})",
        })
    log_path = Path(request.log_file) if request.log_file else root / "stage.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    code = -1
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    popen_kwargs = {
        "cwd": str(root),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "creationflags": creationflags,
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        process = subprocess.Popen(command, **popen_kwargs)
        try:
            for raw in iter(process.stdout.readline, b""):
                if cancel_event is not None and cancel_event.is_set():
                    _terminate(process)
                    raise PackError("操作已取消", "ERR_CANCELLED")
                line = _decode(raw)
                log.write(line + "\n")
                log.flush()
                if emit:
                    emit({"event": "log", "level": "INFO", "message": line})
            code = process.wait()
            if process.stdout is not None:
                process.stdout.close()
        except BaseException:
            if process.stdout is not None:
                process.stdout.close()
            if process.poll() is None:
                _terminate(process)
            raise
    if code:
        raise PackError(f"无头构建运行时 (Build+Stage) 失败，退出码 {code}", "ERR_STAGE_FAILED")
    non_ufs = staged_dir / "Manifest_NonUFSFiles_Win64.txt"
    ufs = staged_dir / "Manifest_UFSFiles_Win64.txt"
    return StageResult(
        project_root=str(root),
        uproject=str(project),
        engine_dir=str(engine),
        run_uat=str(run_uat),
        cook_config=request.cook_config,
        platform=request.platform,
        skip_cook=skip_cook,
        staging_dir=str(staging_dir),
        staged_dir=str(staged_dir),
        command=command,
        exit_code=code,
        duration_sec=round(time.monotonic() - start, 3),
        log_file=str(log_path),
        non_ufs_manifest=str(non_ufs) if non_ufs.is_file() else "",
        ufs_manifest=str(ufs) if ufs.is_file() else "",
        shader_formats=list(shader_formats),
    )


def _editor_target(root: Path, selected: str = "") -> str:
    source = root / "Source"
    targets = []
    if source.is_dir():
        for file in sorted(source.glob("*.Target.cs"), key=lambda item: item.name.casefold()):
            try:
                text = file.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                continue
            cleaned = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
            if re.search(r"\bType\s*=\s*TargetType\.Editor\s*;", cleaned):
                name = file.name.removesuffix(".Target.cs")
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    targets.append(name)
    if selected:
        if selected not in targets:
            raise PackError("指定的 Editor 目标不存在，请检查 Source 下声明 TargetType.Editor 的目标名。", "ERR_INVALID_ARGS")
        return selected
    if not targets:
        raise PackError("未找到 C++ Editor 目标；纯蓝图工程无需编译 Editor，含源码插件的工程需先配置 C++ 工程目标。", "ERR_INVALID_ARGS")
    if len(targets) > 1:
        raise PackError("存在多个 Editor 目标，请明确指定：" + "、".join(sorted(targets)), "ERR_INVALID_ARGS")
    return targets[0]


def _engine_version(engine: Path) -> str:
    version_file = engine / "Engine" / "Build" / "Build.version"
    try:
        raw = json.loads(version_file.read_text(encoding="utf-8-sig"))
        return ".".join(str(int(raw[key])) for key in ("MajorVersion", "MinorVersion", "PatchVersion"))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        match = re.search(r"UE[_-](\d+\.\d+(?:\.\d+)?)", engine.name, re.IGNORECASE)
        if match:
            found = match.group(1)
            return found if found.count(".") >= 2 else f"{found}.0"
        raise PackError(f"引擎缺少有效 Build.version: {version_file}", "ERR_ENGINE_NOT_FOUND")


def _ubt_command(engine: Path) -> list[str]:
    base = engine / "Engine" / "Binaries" / "DotNET"
    legacy = base / "UnrealBuildTool.exe"
    if legacy.is_file():
        return [str(legacy)]
    assembly = base / "UnrealBuildTool" / "UnrealBuildTool.dll"
    runtimes = sorted((engine / "Engine" / "Binaries" / "ThirdParty" / "DotNet").glob("**/dotnet.exe"), reverse=True)
    if assembly.is_file() and runtimes:
        return [str(runtimes[0]), str(assembly)]
    raise PackError("引擎缺少 UnrealBuildTool 或自带 dotnet，请检查引擎完整性。", "ERR_ENGINE_NOT_FOUND")


def _resolve_toolchain(engine: Path, engine_version: str, msvc_version: str = "") -> tuple[dict, str]:
    from plugins.engine_manager.toolchains import discover_toolchains, select_toolchain, version_tuple

    spec = (msvc_version or "").strip()
    if not spec:
        try:
            selected = select_toolchain(engine, engine_version)
        except ValueError as exc:
            raise PackError(str(exc), "ERR_TOOLCHAIN_NOT_FOUND") from exc
        source = str((selected.get("policy") or {}).get("source") or "引擎规则")
        return selected, f"自动推荐（{source}）"

    wanted_compiler = ""
    wanted_ver = spec
    if "|" in spec:
        wanted_compiler, wanted_ver = [part.strip() for part in spec.split("|", 1)]

    installed = discover_toolchains()
    matches = [
        item for item in installed
        if (not wanted_compiler or item.get("compiler") == wanted_compiler)
        and (item.get("version") == wanted_ver or item.get("family") == wanted_ver)
    ]
    if not matches:
        available = "、".join(
            f"{item['compiler']} {item['version']}" for item in installed
        ) or "未发现完整的 x64 C++ 工具链"
        raise PackError(
            f"未找到指定的 MSVC 工具链：{spec}；本机可用：{available}",
            "ERR_TOOLCHAIN_NOT_FOUND",
        )
    selected = max(matches, key=lambda item: (version_tuple(item["version"]), item.get("compiler", "")))
    return selected, f"手动指定（{spec}）"


def run_build_editor(request: BuildRequest, emit=None, cancel_event=None) -> BuildResult:
    """无头编译工程 Editor 目标（供 Cook / Stage 使用），支持自动或手动指定 MSVC 版本。"""
    root = Path(request.project_root).expanduser().resolve()
    if not root.is_dir():
        raise PackError("project_root 不存在", "ERR_INVALID_ARGS")
    if request.configuration not in {"Development", "DebugGame", "Shipping"}:
        raise PackError("configuration 必须为 Development、DebugGame 或 Shipping", "ERR_INVALID_ARGS")
    project = _uproject(root)
    target = _editor_target(root, request.target)
    engine = _resolve_engine(root, request.engine_dir)
    engine_ver = _engine_version(engine)
    toolchain, selection_source = _resolve_toolchain(engine, engine_ver, request.msvc_version)
    command = _ubt_command(engine) + [
        target,
        request.platform,
        request.configuration,
        f"-Project={project}",
        "-WaitMutex",
        "-NoHotReloadFromIDE",
        "-UTF8Output",
        f"-Compiler={toolchain['compiler']}",
        f"-CompilerVersion={toolchain['version']}",
    ]
    if tuple(int(part) for part in engine_ver.split(".")[:2]) >= (5, 4):
        command.append(f"-ToolchainVersion={toolchain['version']}")

    if emit:
        emit({
            "event": "phase",
            "phase": "build_editor",
            "message": f"正在编译工程 Editor ({target} {request.platform} {request.configuration} · {toolchain['compiler']} {toolchain['version']})",
        })

    log_path = Path(request.log_file) if request.log_file else root / "build_editor.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    code = -1
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    popen_kwargs = {
        "cwd": str(root),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "creationflags": creationflags,
        "env": dict(os.environ, DOTNET_CLI_UI_LANGUAGE="en", DOTNET_NOLOGO="1"),
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True

    header_lines = [
        f"工程：{project}",
        f"引擎：{engine} (UE {engine_ver})",
        f"目标：{target} {request.platform} {request.configuration}",
        f"MSVC：{toolchain['compiler']} / {toolchain['version']}（{selection_source}）",
        f"执行：{subprocess.list2cmdline(command)}",
    ]

    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        for line in header_lines:
            log.write(line + "\n")
            if emit:
                emit({"event": "log", "level": "INFO", "message": line})
        log.flush()
        process = subprocess.Popen(command, **popen_kwargs)
        try:
            for raw in iter(process.stdout.readline, b""):
                if cancel_event is not None and cancel_event.is_set():
                    _terminate(process)
                    raise PackError("操作已取消", "ERR_CANCELLED")
                line = _decode(raw)
                log.write(line + "\n")
                log.flush()
                if emit:
                    emit({"event": "log", "level": "INFO", "message": line})
            code = process.wait()
            if process.stdout is not None:
                process.stdout.close()
        except BaseException:
            if process.stdout is not None:
                process.stdout.close()
            if process.poll() is None:
                _terminate(process)
            raise

    if code:
        raise PackError(f"编译工程 Editor 失败，退出码 {code}", "ERR_BUILD_FAILED")

    receipt = root / "Binaries" / request.platform / f"{target}.target"
    return BuildResult(
        project_root=str(root),
        uproject=str(project),
        engine_dir=str(engine),
        engine_version=engine_ver,
        target=target,
        platform=request.platform,
        configuration=request.configuration,
        compiler=str(toolchain["compiler"]),
        msvc_version=str(toolchain["version"]),
        selection_source=selection_source,
        command=command,
        exit_code=code,
        duration_sec=round(time.monotonic() - start, 3),
        log_file=str(log_path),
        target_receipt=str(receipt) if receipt.is_file() else "",
    )


__all__ = [
    "BuildRequest", "BuildResult", "CookRequest", "CookResult",
    "StageRequest", "StageResult", "run_build_editor", "run_cook", "run_stage",
]
