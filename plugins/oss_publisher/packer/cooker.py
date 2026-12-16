"""Headless Unreal BuildCookRun wrapper with streaming logs and cancellation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import stat
import subprocess
import threading
import time

from launcher.process_utils import ProcessTreeJob, terminate_process_tree
from .config import PackError
from .cook_index import default_cook_index_path
from .stage_sync import parse_manifest, refresh_ufs_manifest

_COOK_PROGRESS = re.compile(r"Cooked packages\s+(\d+)\s+Packages Remain\s+(\d+)", re.IGNORECASE)
_COOK_SUMMARY = re.compile(r"Packages Cooked:\s*(\d+),\s*Packages Incrementally Skipped:\s*(\d+)")
_DDC_SCALAR_STAT = re.compile(
    r"LogCookStats:\s*Display:\s*(TotalGets|TotalGetHits|TotalGetMisses|TotalPuts|TotalGetHitPct)\s*=\s*([0-9.]+)",
    re.IGNORECASE,
)
_DDC_RESOURCE_STAT = re.compile(
    r"LogCookStats:\s*Display:\s*(StaticMesh|MaterialShader|Shader|GlobalShader|DistanceField|Texture)"
    r"\s+[0-9.]+\s+[0-9.]+\s+(\d+)\s+[0-9.]+",
)
VALID_SHADER_FORMATS = ("SM6", "SM5", "PROJECT")
DEFAULT_SHADER_FORMATS = ("SM6",)
DEFAULT_COOKED_BLOAT_WARN_BYTES = 100 * 1024**3
_PRESERVED_COOKED_FILENAMES = frozenset({"assetregistry.bin"})
_PRESERVED_COOKED_SUFFIXES = (".uproject", ".uplugin", ".upluginmanifest", ".stinfo")
_COLD_DDC_FALLBACK_MIN_PUTS = 50
_COLD_DDC_FALLBACK_MAX_HIT_PCT = 0.95


@dataclass
class CookDdcStats:
    """解析 UE LogCookStats 输出的 DDC 命中与资产构建统计，用于识别冷 DDC。"""

    total_gets: int = 0
    total_get_hits: int = 0
    total_get_misses: int = 0
    total_puts: int = 0
    hit_pct: float | None = None
    static_mesh_built: int = 0
    material_shader_built: int = 0
    shader_built: int = 0
    global_shader_built: int = 0
    distance_field_built: int = 0
    texture_built: int = 0

    @property
    def total_shader_built(self) -> int:
        return self.shader_built + self.material_shader_built + self.global_shader_built

    def feed_line(self, line: str) -> None:
        if "LogCookStats:" not in line:
            return
        scalar = _DDC_SCALAR_STAT.search(line)
        if scalar:
            key = scalar.group(1).lower()
            raw_val = scalar.group(2)
            try:
                if key == "totalgets":
                    self.total_gets = int(float(raw_val))
                elif key == "totalgethits":
                    self.total_get_hits = int(float(raw_val))
                elif key == "totalgetmisses":
                    self.total_get_misses = int(float(raw_val))
                elif key == "totalputs":
                    self.total_puts = int(float(raw_val))
                elif key == "totalgethitpct":
                    self.hit_pct = float(raw_val)
            except ValueError:
                pass
            return
        resource = _DDC_RESOURCE_STAT.search(line)
        if resource:
            asset_type = resource.group(1)
            try:
                built = int(resource.group(2))
            except ValueError:
                return
            if asset_type == "StaticMesh":
                self.static_mesh_built = built
            elif asset_type == "MaterialShader":
                self.material_shader_built = built
            elif asset_type == "Shader":
                self.shader_built = built
            elif asset_type == "GlobalShader":
                self.global_shader_built = built
            elif asset_type == "DistanceField":
                self.distance_field_built = built
            elif asset_type == "Texture":
                self.texture_built = built

    def cold_reason(self) -> str:
        reasons: list[str] = []
        if self.static_mesh_built > 0:
            reasons.append(f"StaticMesh 现场构建 {self.static_mesh_built} 个")
        if self.total_shader_built > 0:
            reasons.append(f"Shader 现场编译 {self.total_shader_built} 个")
        if (
            not reasons
            and self.total_puts >= _COLD_DDC_FALLBACK_MIN_PUTS
            and self.total_gets > 0
            and self.hit_pct is not None
            and self.hit_pct < _COLD_DDC_FALLBACK_MAX_HIT_PCT
        ):
            reasons.append(f"DDC 命中率偏低 ({self.hit_pct * 100:.1f}%，新写入 {self.total_puts} 项)")
        return "，".join(reasons)

    def is_cold(self) -> bool:
        return bool(self.cold_reason())

    def to_dict(self) -> dict:
        return asdict(self)


def _uul_oss_log_root() -> Path:
    override = str(os.environ.get("UUL_OSS_LOG_DIR") or "").strip()
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[3] / "logs" / "oss_publisher"


def default_operation_log_path(project_root: str | Path, filename: str) -> Path:
    """将 build_editor/cook/stage 日志默认落盘到 UUL 自身日志目录，避免污染 UE 工程仓库。"""
    root = Path(project_root).resolve()
    safe_name = re.sub(r"[^A-Za-z0-9._\u4e00-\u9fff-]+", "_", root.name).strip("._ ") or "project"
    return _uul_oss_log_root() / "standalone" / safe_name / filename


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
    build_dir: str | Path | None = None
    cook_config: str = "Shipping"
    pack_mode: str = "io"
    strategy: str = "patch"
    iterate: bool | None = None
    platform: str = "Win64"
    shader_formats: tuple[str, ...] | list[str] | str | None = None
    log_file: str | Path | None = None
    clean_cooked_before_full_cook: bool = True
    refresh_ufs_manifest: bool = True
    recook_after_cold_ddc: bool = True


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
    cooked_bytes_before: int = 0
    cooked_bytes_after: int = 0
    cleaned_files: int = 0
    cleaned_bytes: int = 0
    extra_platform_dirs: list[dict] = field(default_factory=list)
    cooked_bloat_warning: str = ""
    ufs_manifest_refreshed: bool = False
    ufs_manifest_path: str = ""
    ufs_manifest_added: int = 0
    ufs_manifest_removed: int = 0
    cold_ddc_detected: bool = False
    warm_recook_performed: bool = False
    warm_recook_duration_sec: float = 0.0
    cold_ddc_reason: str = ""
    ddc_stats: dict = field(default_factory=dict)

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
    clean_cooked_before_full_cook: bool = True
    prune_orphan_cooked_after_stage: bool = True
    recook_after_cold_ddc: bool = True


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
    cleaned_files: int = 0
    cleaned_bytes: int = 0
    pruned_orphan_files: int = 0
    pruned_orphan_bytes: int = 0
    cold_ddc_detected: bool = False
    warm_recook_performed: bool = False
    warm_recook_duration_sec: float = 0.0
    cold_ddc_reason: str = ""
    ddc_stats: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CookedInspectResult:
    project_root: str
    cooked_root: str
    platform_subdir: str
    target_dir: str
    target_exists: bool
    target_files: int
    target_bytes: int
    total_files: int
    total_bytes: int
    platform_dirs: list[dict] = field(default_factory=list)
    extra_platform_dirs: list[dict] = field(default_factory=list)
    bloat_warning: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CleanCookedResult:
    project_root: str
    target_dir: str
    all_platforms: bool
    dry_run: bool
    removed_files: int = 0
    removed_bytes: int = 0
    removed_dirs: list[str] = field(default_factory=list)
    cook_index_removed: bool = False
    duration_sec: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PruneOrphansResult:
    cooked_dir: str
    manifest_path: str
    dry_run: bool
    removed_files: int = 0
    removed_bytes: int = 0
    removed_dirs: int = 0
    kept_files: int = 0
    skipped_reason: str = ""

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


def _terminate(process: subprocess.Popen, job: ProcessTreeJob | None = None) -> None:
    terminate_process_tree(getattr(process, "pid", None), process=process, job=job)


def _run_streaming_process(
    command: list[str],
    popen_kwargs: dict,
    on_line,
    *,
    cancel_event=None,
) -> int:
    """使用非阻塞后台读线程 + Job Object 运行外部进程，确保静默期也能立即响应取消并清理整棵进程树。"""
    job = ProcessTreeJob()
    try:
        process = subprocess.Popen(command, **popen_kwargs)
    except Exception:
        job.close()
        raise
    job.assign_popen(process)
    poll_fn = getattr(process, "poll", None)

    def _is_running() -> bool:
        return bool(callable(poll_fn) and poll_fn() is None)

    line_queue: queue.Queue[bytes | None] = queue.Queue()

    def _reader() -> None:
        stream = process.stdout
        if stream is None:
            line_queue.put(None)
            return
        try:
            for raw in iter(stream.readline, b""):
                line_queue.put(raw)
        except OSError:
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass
            line_queue.put(None)

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

    terminated = False
    try:
        eof = False
        while not eof:
            if cancel_event is not None and cancel_event.is_set():
                terminated = True
                _terminate(process, job=job)
                raise PackError("操作已取消", "ERR_CANCELLED")
            try:
                raw = line_queue.get(timeout=0.05)
            except queue.Empty:
                if (not _is_running()) and not reader_thread.is_alive():
                    break
                continue
            if raw is None:
                eof = True
                break
            on_line(_decode(raw))
        if cancel_event is not None and cancel_event.is_set():
            terminated = True
            _terminate(process, job=job)
            raise PackError("操作已取消", "ERR_CANCELLED")
        code = process.wait()
        return int(code)
    except BaseException:
        if not terminated and _is_running():
            terminated = True
            _terminate(process, job=job)
        else:
            job.close()
        raise
    finally:
        if not terminated and _is_running():
            terminated = True
            _terminate(process, job=job)
        else:
            job.close()
        reader_thread.join(timeout=1.0)


def _platform_subdir(platform: str) -> str:
    return "Windows" if platform.casefold() in {"win64", "windows"} else platform


def _format_bytes_human(num_bytes: int) -> str:
    value = max(0, int(num_bytes or 0))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.2f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024
    return f"{value} B"


def _is_reparse_or_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _validate_cooked_target(project_root: Path, target: Path) -> Path:
    root = project_root.expanduser().resolve()
    if root.parent == root:
        raise PackError(f"出于安全保护，禁止对磁盘根目录执行清理：{root}", "ERR_UNSAFE_PATH")
    cooked_root = root / "Saved" / "Cooked"
    for ancestor in (root, root / "Saved", cooked_root):
        if ancestor.exists() and _is_reparse_or_link(ancestor):
            raise PackError(f"Saved/Cooked 路径包含符号链接或目录联接，已拒绝清理：{ancestor}", "ERR_UNSAFE_PATH")
    candidate = target.absolute()
    if candidate.exists() and _is_reparse_or_link(candidate):
        raise PackError(f"目标 Cooked 路径是符号链接或目录联接，已拒绝清理：{candidate}", "ERR_UNSAFE_PATH")
    resolved_cooked = cooked_root.resolve()
    resolved_target = candidate.resolve()
    if resolved_target != resolved_cooked and not resolved_target.is_relative_to(resolved_cooked):
        raise PackError(f"目标路径越出 Saved/Cooked 目录：{candidate}", "ERR_UNSAFE_PATH")
    return resolved_target


def _measure_tree(root: Path, cancel_event=None) -> tuple[int, int]:
    if not root.exists() or _is_reparse_or_link(root):
        return 0, 0
    if root.is_file():
        try:
            return root.stat().st_size, 1
        except OSError:
            return 0, 0
    total_bytes = 0
    total_files = 0
    stack = [str(root)]
    while stack:
        if cancel_event is not None and cancel_event.is_set():
            raise PackError("操作已取消", "ERR_CANCELLED")
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if cancel_event is not None and cancel_event.is_set():
                        raise PackError("操作已取消", "ERR_CANCELLED")
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if _is_reparse_or_link(Path(entry.path)):
                                continue
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            total_files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, total_files


def inspect_cooked_dir(
    project_root: str | Path,
    platform: str = "Win64",
    *,
    warn_bytes: int = DEFAULT_COOKED_BLOAT_WARN_BYTES,
    cancel_event=None,
) -> CookedInspectResult:
    """统计工程 Saved/Cooked 体积、平台子目录分布及膨胀告警。"""
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise PackError("project_root 不存在", "ERR_INVALID_ARGS")
    platform_subdir = _platform_subdir(platform)
    cooked_root = root / "Saved" / "Cooked"
    target_dir = cooked_root / platform_subdir
    platform_dirs: list[dict] = []
    extra_platform_dirs: list[dict] = []
    total_bytes = 0
    total_files = 0
    target_bytes = 0
    target_files = 0
    target_exists = False

    if cooked_root.is_dir() and not _is_reparse_or_link(cooked_root):
        try:
            children = sorted(cooked_root.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            children = []
        for child in children:
            if cancel_event is not None and cancel_event.is_set():
                raise PackError("操作已取消", "ERR_CANCELLED")
            if _is_reparse_or_link(child):
                continue
            size_bytes, file_count = _measure_tree(child, cancel_event=cancel_event)
            total_bytes += size_bytes
            total_files += file_count
            if child.is_dir():
                entry = {
                    "name": child.name,
                    "path": str(child),
                    "files": file_count,
                    "bytes": size_bytes,
                }
                platform_dirs.append(entry)
                if child.name.casefold() == platform_subdir.casefold():
                    target_exists = True
                    target_bytes = size_bytes
                    target_files = file_count
                else:
                    extra_platform_dirs.append(entry)

    warnings: list[str] = []
    if warn_bytes > 0 and total_bytes >= warn_bytes:
        warnings.append(
            f"Saved/Cooked 总体积已达 {_format_bytes_human(total_bytes)}（阈值 {_format_bytes_human(warn_bytes)}），建议执行全量 Cook 或清理 Cooked 缓存"
        )
    if extra_platform_dirs:
        extra_summary = "、".join(
            f"{item['name']}({_format_bytes_human(item['bytes'])})" for item in extra_platform_dirs
        )
        warnings.append(f"检测到非当前平台的历史 Cooked 目录：{extra_summary}")

    return CookedInspectResult(
        project_root=str(root),
        cooked_root=str(cooked_root),
        platform_subdir=platform_subdir,
        target_dir=str(target_dir),
        target_exists=target_exists,
        target_files=target_files,
        target_bytes=target_bytes,
        total_files=total_files,
        total_bytes=total_bytes,
        platform_dirs=platform_dirs,
        extra_platform_dirs=extra_platform_dirs,
        bloat_warning="；".join(warnings),
    )


def _rmtree_force(target: Path) -> None:
    def _onexc(func, path, exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            raise exc

    shutil.rmtree(target, onexc=_onexc)


def clean_cooked_dir(
    project_root: str | Path,
    platform: str = "Win64",
    *,
    all_platforms: bool = False,
    dry_run: bool = False,
    clear_cook_index: bool = True,
    emit=None,
    cancel_event=None,
) -> CleanCookedResult:
    """安全清理目标平台或全部平台的 Saved/Cooked 目录，并可选重置 cook_index.json。"""
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir():
        raise PackError("project_root 不存在", "ERR_INVALID_ARGS")
    platform_subdir = _platform_subdir(platform)
    cooked_root = root / "Saved" / "Cooked"
    target = cooked_root if all_platforms else cooked_root / platform_subdir
    _validate_cooked_target(root, target)

    start = time.monotonic()
    removed_files = 0
    removed_bytes = 0
    removed_dirs: list[str] = []
    cook_index_removed = False

    if target.exists():
        if all_platforms:
            candidates = sorted(target.iterdir(), key=lambda item: item.name.casefold()) if target.is_dir() else []
        else:
            candidates = [target]

        for item in candidates:
            if cancel_event is not None and cancel_event.is_set():
                raise PackError("操作已取消", "ERR_CANCELLED")
            _validate_cooked_target(root, item)
            size_bytes, file_count = _measure_tree(item, cancel_event=cancel_event)
            if not dry_run:
                try:
                    if item.is_dir():
                        _rmtree_force(item)
                    elif item.is_file():
                        try:
                            os.chmod(item, stat.S_IWRITE)
                        except OSError:
                            pass
                        item.unlink()
                except OSError as exc:
                    raise PackError(
                        f"清理旧 Cooked 目录失败，可能有进程（如 UE 编辑器）正在占用文件，请关闭后重试：{item} ({exc})",
                        "ERR_COOK_CLEAN_FAILED",
                        [str(item)],
                    ) from exc
            removed_files += file_count
            removed_bytes += size_bytes
            removed_dirs.append(str(item))

    if clear_cook_index and not dry_run:
        index_path = default_cook_index_path(root)
        if index_path.is_file() and not _is_reparse_or_link(index_path):
            try:
                index_path.unlink()
                cook_index_removed = True
            except OSError:
                cook_index_removed = False

    duration = round(time.monotonic() - start, 3)
    if emit and (removed_files > 0 or removed_dirs):
        action = "预览清理" if dry_run else "已清理"
        scope = "全部平台 Saved/Cooked" if all_platforms else f"Saved/Cooked/{platform_subdir}"
        emit({
            "event": "log",
            "level": "INFO",
            "message": f"[Cook 清理] {action} {scope}：{removed_files} 个文件，释放 {_format_bytes_human(removed_bytes)}（耗时 {duration:.2f}s）",
        })
    return CleanCookedResult(
        project_root=str(root),
        target_dir=str(target),
        all_platforms=all_platforms,
        dry_run=dry_run,
        removed_files=removed_files,
        removed_bytes=removed_bytes,
        removed_dirs=removed_dirs,
        cook_index_removed=cook_index_removed,
        duration_sec=duration,
    )


def _is_unselected_shader_file(filename_lower: str, shader_formats: tuple[str, ...] | None) -> bool:
    if not shader_formats or shader_formats == ("PROJECT",):
        return False
    selected = set(shader_formats)
    is_shader_artifact = (
        filename_lower.startswith("globalshadercache-")
        or filename_lower.startswith("shaderarchive-")
        or filename_lower.startswith("shadertypeinfo-")
        or filename_lower.startswith("shaderassetinfo-")
    )
    if not is_shader_artifact:
        return False
    if "pcd3d_sm5" in filename_lower and "SM5" not in selected:
        return True
    if "pcd3d_sm6" in filename_lower and "SM6" not in selected:
        return True
    return False


def _is_preserved_cooked_rel(rel: str, shader_formats: tuple[str, ...] | None) -> bool:
    parts = [part.lower() for part in rel.replace("\\", "/").split("/") if part]
    if not parts:
        return True
    if "metadata" in parts:
        return True
    filename = parts[-1]
    # ShaderAssetInfo-*.assetinfo.json 是 UnrealPak IoStore 转换同格式 ShaderArchive-*.ushaderbytecode
    # 的必需伴生元数据（仅几十 KB 且不打进包），必须始终保留，避免留着 .ushaderbytecode 却删掉 .assetinfo.json
    # 导致 UnrealPak 转换失败并触发 IoStoreWriter ChunkId 重复断言崩溃。
    if filename.startswith("shaderassetinfo-") and filename.endswith(".assetinfo.json"):
        return True
    if _is_unselected_shader_file(filename, shader_formats):
        return False
    if filename in _PRESERVED_COOKED_FILENAMES:
        return True
    if filename.endswith(_PRESERVED_COOKED_SUFFIXES):
        return True
    if filename.startswith(("globalshadercache-", "shaderarchive-")):
        return True
    if len(parts) >= 2 and parts[-2] == "config" and filename.endswith(".ini"):
        return True
    return False


def prune_orphan_cooked_files(
    project_root: str | Path,
    manifest_path: str | Path,
    platform: str = "Win64",
    *,
    shader_formats: tuple[str, ...] | list[str] | str | None = None,
    dry_run: bool = False,
    emit=None,
    cancel_event=None,
) -> PruneOrphansResult:
    """依据最新 UFS 清单安全清理 Saved/Cooked/<Platform> 中的孤立残留文件，同时保留 Metadata 与增量缓存。"""
    root = Path(project_root).expanduser().resolve()
    platform_subdir = _platform_subdir(platform)
    cooked_dir = root / "Saved" / "Cooked" / platform_subdir
    manifest = Path(manifest_path).expanduser().resolve()
    if not cooked_dir.is_dir():
        return PruneOrphansResult(str(cooked_dir), str(manifest), dry_run, skipped_reason="Cooked 目录不存在")
    _validate_cooked_target(root, cooked_dir)
    if not manifest.is_file():
        return PruneOrphansResult(str(cooked_dir), str(manifest), dry_run, skipped_reason="UFS 清单不存在，跳过孤立文件清理")
    manifest_entries = parse_manifest(manifest)
    if not manifest_entries:
        return PruneOrphansResult(str(cooked_dir), str(manifest), dry_run, skipped_reason="UFS 清单为空，跳过孤立文件清理")
    manifest_set = {entry.lower() for entry in manifest_entries}
    normalized_formats = normalize_shader_formats(shader_formats) if shader_formats is not None else None

    removed_files = 0
    removed_bytes = 0
    kept_files = 0
    failed_files = 0
    for current_root, directories, filenames in os.walk(cooked_dir):
        if cancel_event is not None and cancel_event.is_set():
            raise PackError("操作已取消", "ERR_CANCELLED")
        current_path = Path(current_root)
        # 不进入符号链接目录，且直接跳过 Metadata 目录以加速并绝对保护 UE 增量元数据
        directories[:] = [
            name for name in directories
            if name.lower() != "metadata" and not _is_reparse_or_link(current_path / name)
        ]
        for filename in filenames:
            if cancel_event is not None and cancel_event.is_set():
                raise PackError("操作已取消", "ERR_CANCELLED")
            file_path = current_path / filename
            if _is_reparse_or_link(file_path):
                continue
            rel = file_path.relative_to(cooked_dir).as_posix()
            if rel.lower() in manifest_set or _is_preserved_cooked_rel(rel, normalized_formats):
                kept_files += 1
                continue
            try:
                size_bytes = file_path.stat().st_size
            except OSError:
                continue
            if not dry_run:
                try:
                    try:
                        os.chmod(file_path, stat.S_IWRITE)
                    except OSError:
                        pass
                    file_path.unlink()
                except OSError:
                    failed_files += 1
                    continue
            removed_files += 1
            removed_bytes += size_bytes

    removed_dirs = 0
    if not dry_run and removed_files > 0:
        for directory in sorted(
            (p for p in cooked_dir.rglob("*") if p.is_dir() and not _is_reparse_or_link(p)),
            key=lambda p: len(p.parts),
            reverse=True,
        ):
            if "metadata" in [part.lower() for part in directory.relative_to(cooked_dir).parts]:
                continue
            try:
                directory.rmdir()
                removed_dirs += 1
            except OSError:
                pass

    if emit:
        if removed_files > 0:
            action = "预览清理" if dry_run else "已清理"
            emit({
                "event": "log",
                "level": "INFO",
                "message": f"[Stage 清理] {action} {removed_files} 个孤立 Cooked 残留文件，释放 {_format_bytes_human(removed_bytes)}（保留 {kept_files} 个有效文件）",
            })
        if failed_files > 0:
            emit({
                "event": "log",
                "level": "WARNING",
                "message": f"[Stage 清理] 有 {failed_files} 个孤立文件因被占用未能删除，可稍后关闭编辑器重试",
            })

    return PruneOrphansResult(
        cooked_dir=str(cooked_dir),
        manifest_path=str(manifest),
        dry_run=dry_run,
        removed_files=removed_files,
        removed_bytes=removed_bytes,
        removed_dirs=removed_dirs,
        kept_files=kept_files,
    )


def _stream_cook_pass(
    command: list[str],
    popen_kwargs: dict,
    log,
    *,
    emit=None,
    cancel_event=None,
    iterate: bool = False,
    progress_phase: str = "cook",
) -> tuple[int, int, int | None, int | None, str, CookDdcStats]:
    cooked = 0
    recooked = reused = None
    invalidation_reason = ""
    full_cook_reason = ""
    ddc_stats = CookDdcStats()

    def _on_line(line: str) -> None:
        nonlocal cooked, recooked, reused, invalidation_reason, full_cook_reason
        log.write(line + "\n")
        log.flush()
        if emit:
            emit({"event": "log", "level": "INFO", "message": line})
        ddc_stats.feed_line(line)
        if "LogCook:" in line:
            if iterate and "Invalidating inisettings:" in line and not invalidation_reason:
                invalidation_reason = line.split("Invalidating inisettings:", 1)[1].strip()
            if iterate and "FULL COOK:" in line and not full_cook_reason:
                full_cook_reason = (
                    invalidation_reason
                    or line.split("FULL COOK:", 1)[1].strip()
                    or "UE 未给出原因"
                )
                if emit:
                    emit({
                        "event": "log",
                        "level": "WARNING",
                        "message": f"UE 已转为全量 Cook：{full_cook_reason}",
                    })
            summary = _COOK_SUMMARY.search(line)
            if summary:
                recooked, reused = map(int, summary.groups())
        match = _COOK_PROGRESS.search(line)
        if match:
            done, remain = (int(match.group(1)), int(match.group(2)))
            cooked = max(cooked, done)
            if emit:
                emit({
                    "event": "progress",
                    "phase": progress_phase,
                    "completed": done,
                    "total": done + remain,
                    "current_item": "",
                })

    code = _run_streaming_process(command, popen_kwargs, _on_line, cancel_event=cancel_event)
    return code, cooked, recooked, reused, full_cook_reason, ddc_stats


def _stream_stage_pass(
    command: list[str],
    popen_kwargs: dict,
    log,
    *,
    emit=None,
    cancel_event=None,
) -> tuple[int, CookDdcStats]:
    ddc_stats = CookDdcStats()

    def _on_line(line: str) -> None:
        log.write(line + "\n")
        log.flush()
        if emit:
            emit({"event": "log", "level": "INFO", "message": line})
        ddc_stats.feed_line(line)

    code = _run_streaming_process(command, popen_kwargs, _on_line, cancel_event=cancel_event)
    return code, ddc_stats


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

    before_info = inspect_cooked_dir(root, request.platform, cancel_event=cancel_event)
    cleaned_files = 0
    cleaned_bytes = 0
    if not iterate and request.clean_cooked_before_full_cook and before_info.target_exists:
        if emit:
            emit({
                "event": "phase",
                "phase": "cook_clean",
                "message": f"正在清空旧 Cooked 目录 (Saved/Cooked/{before_info.platform_subdir})...",
            })
        clean_res = clean_cooked_dir(
            root,
            request.platform,
            all_platforms=False,
            dry_run=False,
            clear_cook_index=True,
            emit=emit,
            cancel_event=cancel_event,
        )
        cleaned_files = clean_res.removed_files
        cleaned_bytes = clean_res.removed_bytes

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
    log_path = Path(request.log_file) if request.log_file else default_operation_log_path(root, "cook.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    popen_kwargs = {"cwd": str(root), "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
                    "creationflags": creationflags}
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        code, cooked, recooked, reused, full_cook_reason, ddc_stats = _stream_cook_pass(
            command,
            popen_kwargs,
            log,
            emit=emit,
            cancel_event=cancel_event,
            iterate=iterate,
            progress_phase="cook",
        )
    if code:
        raise PackError(f"Cook 失败，退出码 {code}", "ERR_COOK_FAILED")

    effective_mode = "incremental" if iterate and not full_cook_reason else "full"
    cold_ddc_reason = ddc_stats.cold_reason()
    cold_ddc_detected = bool(cold_ddc_reason)
    warm_recook_performed = False
    warm_recook_duration_sec = 0.0
    if effective_mode == "full" and request.recook_after_cold_ddc and cold_ddc_detected:
        warm_command = [
            str(run_uat), "BuildCookRun", f"-project={project}", "-noP4", f"-platform={request.platform}",
            f"-clientconfig={request.cook_config}", "-cook", "-skipstage", "-NoCompileEditor", "-unattended", "-utf8output",
        ]
        if os.name != "nt" and not os.access(run_uat, os.X_OK):
            warm_command.insert(0, "sh")
        if request.pack_mode == "io":
            warm_command.append("-iostore")
        _append_additional_cooker_options(warm_command, _shader_format_cooker_args(shader_formats, request.platform))
        if emit:
            emit({
                "event": "phase",
                "phase": "cook_warm_recook",
                "message": f"检测到冷 DDC（{cold_ddc_reason}），正在自动执行热 DDC 复 Cook 以锁定确定性基线…",
            })
            emit({
                "event": "log",
                "level": "INFO",
                "message": f"[热 DDC 复 Cook] 首次全量 Cook 检测到冷 DDC（{cold_ddc_reason}），自动补跑一次热 DDC Cook 以消除后续假变更。",
            })
        warm_start = time.monotonic()
        with log_path.open("a", encoding="utf-8", newline="\n") as log:
            log.write(f"\n========== [Warm DDC Recook] {cold_ddc_reason} ==========\n")
            log.flush()
            warm_code, warm_cooked, warm_recooked, warm_reused, _, _ = _stream_cook_pass(
                warm_command,
                popen_kwargs,
                log,
                emit=emit,
                cancel_event=cancel_event,
                iterate=False,
                progress_phase="cook_warm_recook",
            )
        warm_recook_duration_sec = round(time.monotonic() - warm_start, 3)
        if warm_code:
            raise PackError(f"热 DDC 复 Cook 失败，退出码 {warm_code}", "ERR_COOK_FAILED")
        warm_recook_performed = True
        if warm_cooked:
            cooked = warm_cooked
        if warm_recooked is not None:
            recooked = warm_recooked
        if warm_reused is not None:
            reused = warm_reused
        if emit:
            emit({
                "event": "log",
                "level": "INFO",
                "message": f"[热 DDC 复 Cook] 完成，耗时 {warm_recook_duration_sec:.1f}s，已锁定热 DDC 基线产物。",
            })
    ufs_refreshed = False
    ufs_manifest_path = ""
    ufs_added = 0
    ufs_removed = 0
    if request.refresh_ufs_manifest:
        _, staged_dir = _resolve_staging_dirs(root, request.build_dir, request.platform)
        platform_subdir = _platform_subdir(request.platform)
        manifest_name = f"Manifest_UFSFiles_{request.platform}.txt"
        candidates = [
            staged_dir / manifest_name,
            root / "Saved" / "StagedBuilds" / platform_subdir / manifest_name,
        ]
        if manifest_name.casefold() != "manifest_ufsfiles_win64.txt":
            candidates.extend([
                staged_dir / "Manifest_UFSFiles_Win64.txt",
                root / "Saved" / "StagedBuilds" / platform_subdir / "Manifest_UFSFiles_Win64.txt",
            ])
        cooked_target_dir = root / "Saved" / "Cooked" / platform_subdir
        refresh_res = refresh_ufs_manifest(
            candidates,
            cooked_target_dir,
            engine_root=engine,
            project_root=root,
            project_name=project.stem,
            shader_formats=shader_formats,
            cancel_event=cancel_event,
        )
        if refresh_res.manifest_paths:
            ufs_refreshed = refresh_res.updated
            ufs_manifest_path = refresh_res.manifest_paths[0]
            ufs_added = refresh_res.added
            ufs_removed = refresh_res.removed
            if emit:
                if refresh_res.updated:
                    emit({
                        "event": "log",
                        "level": "INFO",
                        "message": f"[UFS 清单] 已同步刷新 {Path(ufs_manifest_path).name}：新增 {ufs_added} 项，移除 {ufs_removed} 项，当前共 {refresh_res.total} 项",
                    })
                else:
                    emit({
                        "event": "log",
                        "level": "INFO",
                        "message": f"[UFS 清单] {Path(ufs_manifest_path).name} 已是最新（共 {refresh_res.total} 项，无新增或移除）",
                    })
    after_info = inspect_cooked_dir(root, request.platform, cancel_event=cancel_event)
    if emit:
        emit({
            "event": "log",
            "level": "INFO",
            "message": f"[Cook 体积] Saved/Cooked 当前总计 {_format_bytes_human(after_info.total_bytes)}（{after_info.platform_subdir}: {_format_bytes_human(after_info.target_bytes)}，{after_info.target_files} 个文件）",
        })
        if after_info.bloat_warning:
            emit({"event": "log", "level": "WARNING", "message": f"[Cook 体积告警] {after_info.bloat_warning}"})
    return CookResult(
        str(root), str(project), str(engine), str(run_uat), request.cook_config,
        request.pack_mode, request.strategy, iterate, command, code, cooked,
        round(time.monotonic() - start, 3), str(log_path), list(shader_formats),
        effective_mode=effective_mode,
        full_cook_reason=full_cook_reason, recooked_packages=recooked, reused_packages=reused,
        cooked_bytes_before=before_info.total_bytes,
        cooked_bytes_after=after_info.total_bytes,
        cleaned_files=cleaned_files,
        cleaned_bytes=cleaned_bytes,
        extra_platform_dirs=after_info.extra_platform_dirs,
        cooked_bloat_warning=after_info.bloat_warning,
        ufs_manifest_refreshed=ufs_refreshed,
        ufs_manifest_path=ufs_manifest_path,
        ufs_manifest_added=ufs_added,
        ufs_manifest_removed=ufs_removed,
        cold_ddc_detected=cold_ddc_detected,
        warm_recook_performed=warm_recook_performed,
        warm_recook_duration_sec=warm_recook_duration_sec,
        cold_ddc_reason=cold_ddc_reason,
        ddc_stats=ddc_stats.to_dict(),
    )


def _resolve_staging_dirs(root: Path, build_dir: str | Path | None, platform: str) -> tuple[Path, Path]:
    platform_subdir = _platform_subdir(platform)
    if not build_dir:
        return root, root / platform_subdir
    target = Path(build_dir).expanduser().resolve()
    if target.name.casefold() == platform_subdir.casefold():
        return target.parent, target
    return target, target / platform_subdir


def _has_cooked_content(root: Path, platform: str) -> bool:
    platform_subdir = _platform_subdir(platform)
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

    cleaned_files = 0
    cleaned_bytes = 0
    if not skip_cook and request.clean_cooked_before_full_cook:
        clean_res = clean_cooked_dir(
            root,
            request.platform,
            all_platforms=False,
            dry_run=False,
            clear_cook_index=True,
            emit=emit,
            cancel_event=cancel_event,
        )
        cleaned_files = clean_res.removed_files
        cleaned_bytes = clean_res.removed_bytes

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
        command.append("-iostore")
        _append_additional_cooker_options(command, _shader_format_cooker_args(shader_formats, request.platform))
    if emit:
        emit({
            "event": "phase",
            "phase": "stage",
            "message": f"正在无头构建运行时 (Build+Stage，{'跳过 Cook' if skip_cook else '含 Cook · 着色器 ' + ', '.join(shader_formats)})",
        })
    log_path = Path(request.log_file) if request.log_file else default_operation_log_path(root, "stage.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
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
        code, ddc_stats = _stream_stage_pass(
            command,
            popen_kwargs,
            log,
            emit=emit,
            cancel_event=cancel_event,
        )
    if code:
        raise PackError(f"无头构建运行时 (Build+Stage) 失败，退出码 {code}", "ERR_STAGE_FAILED")

    cold_ddc_reason = "" if skip_cook else ddc_stats.cold_reason()
    cold_ddc_detected = bool(cold_ddc_reason)
    warm_recook_performed = False
    warm_recook_duration_sec = 0.0
    if not skip_cook and request.recook_after_cold_ddc and cold_ddc_detected:
        warm_command = ["-skipbuild" if arg == "-build" else arg for arg in command]
        if emit:
            emit({
                "event": "phase",
                "phase": "stage_warm_recook",
                "message": f"检测到冷 DDC（{cold_ddc_reason}），正在自动跳过编译执行热 DDC 复 Cook…",
            })
            emit({
                "event": "log",
                "level": "INFO",
                "message": f"[热 DDC 复 Cook] 首次含 Cook Stage 检测到冷 DDC（{cold_ddc_reason}），自动跳过 C++ 编译补跑一次热 DDC Cook+Stage 以锁定确定性基线。",
            })
        warm_start = time.monotonic()
        with log_path.open("a", encoding="utf-8", newline="\n") as log:
            log.write(f"\n========== [Warm DDC Recook] {cold_ddc_reason} ==========\n")
            log.flush()
            warm_code, _ = _stream_stage_pass(
                warm_command,
                popen_kwargs,
                log,
                emit=emit,
                cancel_event=cancel_event,
            )
        warm_recook_duration_sec = round(time.monotonic() - warm_start, 3)
        if warm_code:
            raise PackError(f"热 DDC 复 Cook (Stage) 失败，退出码 {warm_code}", "ERR_STAGE_FAILED")
        warm_recook_performed = True
        if emit:
            emit({
                "event": "log",
                "level": "INFO",
                "message": f"[热 DDC 复 Cook] 完成，耗时 {warm_recook_duration_sec:.1f}s，已锁定热 DDC 基线产物。",
            })
    non_ufs = staged_dir / "Manifest_NonUFSFiles_Win64.txt"
    ufs = staged_dir / "Manifest_UFSFiles_Win64.txt"
    pruned_orphan_files = 0
    pruned_orphan_bytes = 0
    if request.prune_orphan_cooked_after_stage and ufs.is_file():
        prune_res = prune_orphan_cooked_files(
            root,
            ufs,
            request.platform,
            shader_formats=shader_formats if not skip_cook else None,
            dry_run=False,
            emit=emit,
            cancel_event=cancel_event,
        )
        pruned_orphan_files = prune_res.removed_files
        pruned_orphan_bytes = prune_res.removed_bytes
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
        cleaned_files=cleaned_files,
        cleaned_bytes=cleaned_bytes,
        pruned_orphan_files=pruned_orphan_files,
        pruned_orphan_bytes=pruned_orphan_bytes,
        cold_ddc_detected=cold_ddc_detected,
        warm_recook_performed=warm_recook_performed,
        warm_recook_duration_sec=warm_recook_duration_sec,
        cold_ddc_reason=cold_ddc_reason,
        ddc_stats=ddc_stats.to_dict(),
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

    log_path = Path(request.log_file) if request.log_file else default_operation_log_path(root, "build_editor.log")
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
        def _on_build_line(line: str) -> None:
            log.write(line + "\n")
            log.flush()
            if emit:
                emit({"event": "log", "level": "INFO", "message": line})

        code = _run_streaming_process(command, popen_kwargs, _on_build_line, cancel_event=cancel_event)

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
    "BuildRequest", "BuildResult", "CleanCookedResult", "CookDdcStats", "CookedInspectResult",
    "CookRequest", "CookResult", "DEFAULT_COOKED_BLOAT_WARN_BYTES", "PruneOrphansResult",
    "StageRequest", "StageResult", "clean_cooked_dir", "default_operation_log_path", "inspect_cooked_dir",
    "prune_orphan_cooked_files", "run_build_editor", "run_cook", "run_stage",
]
