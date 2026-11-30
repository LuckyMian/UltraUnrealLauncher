"""Headless Unreal BuildCookRun wrapper with streaming logs and cancellation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import signal
import subprocess
import time

from .config import PackError

_COOK_PROGRESS = re.compile(r"Cooked packages\s+(\d+)\s+Packages Remain\s+(\d+)", re.IGNORECASE)


@dataclass
class CookRequest:
    project_root: str | Path
    engine_dir: str | Path = ""
    cook_config: str = "Shipping"
    pack_mode: str = "io"
    strategy: str = "patch"
    iterate: bool | None = None
    platform: str = "Win64"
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
    command = [str(run_uat), "BuildCookRun", f"-project={project}", "-noP4", f"-platform={request.platform}",
               f"-clientconfig={request.cook_config}", "-cook", "-skipstage", "-NoCompileEditor", "-unattended", "-utf8output"]
    if os.name != "nt" and not os.access(run_uat, os.X_OK):
        command.insert(0, "sh")
    if request.pack_mode == "io":
        command.append("-iostore")
    if iterate:
        command.append("-iterate")
    log_path = Path(request.log_file) if request.log_file else root / "cook.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    cooked = 0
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
                      round(time.monotonic() - start, 3), str(log_path))


__all__ = ["CookRequest", "CookResult", "run_cook"]
