"""Standard-library UnrealPak process execution for the local pack pipeline."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from .config import (
    FAT32_MAX_SIZE,
    IO_COMPRESSION_MIN_BYTES_SAVED,
    IO_COMPRESSION_MIN_PERCENT_SAVED,
    PackError,
)


def _forward(value: str | Path) -> str:
    return str(value).replace("\\", "/")


def find_unrealpak(engine_dir: str | Path | None, explicit_path: str | Path | None = None) -> Path:
    """Resolve an UnrealPak executable, honoring an explicit override."""
    if explicit_path:
        path = Path(explicit_path).expanduser().absolute()
        if path.is_file():
            return path
        raise PackError(f"UnrealPak 不存在: {path}", "ERR_UNREALPAK_MISSING", [str(path)])
    if not engine_dir:
        raise PackError("未指定 engine_dir 或 unrealpak 路径", "ERR_INVALID_ARGS")
    path = Path(engine_dir).expanduser().absolute() / "Engine" / "Binaries" / "Win64" / "UnrealPak.exe"
    if not path.is_file():
        raise PackError(f"UnrealPak 不存在: {path}", "ERR_UNREALPAK_MISSING", [str(path)])
    return path


def find_io_metadata(cooked_root: str | Path) -> tuple[Path, Path]:
    """Locate IoStore metadata and require the asset registry sidecar."""
    root = Path(cooked_root).absolute()
    candidates = sorted(
        [*root.glob("*/Metadata/packagestore.manifest"), *root.glob("Metadata/packagestore.manifest")],
        key=lambda p: p.as_posix().lower(),
    )
    for package_manifest in candidates:
        metadata = package_manifest.parent
        script_objects = metadata / "scriptobjects.bin"
        registry = metadata / "DevelopmentAssetRegistry.bin"
        if script_objects.is_file() and registry.is_file():
            return package_manifest, script_objects
    raise PackError(
        f"Cooked 目录缺少 IoStore 元数据: {root}",
        "ERR_IO_METADATA_MISSING",
        [str(root)],
    )


def format_response_line(source: str | Path, rel: str, compress: bool = True) -> str:
    """Format one UnrealPak response-file line."""
    src = _forward(Path(source).absolute()).replace('"', '\\"')
    destination = "../../../" + str(rel).replace("\\", "/").lstrip("/")
    line = f'"{src}" "{destination}"'
    return line + " -compress" if compress else line


@dataclass
class BuildOutput:
    artifacts: dict[str, list[Path]] = field(default_factory=dict)
    responses: list[Path] = field(default_factory=list)
    commands: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _source_map(sources):
    return {str(getattr(item, "rel", "")).replace("\\", "/"): item for item in sources}


class UnrealPakExecutor:
    """Build the artifacts selected by a T11A PackPlan."""

    def __init__(self, unrealpak: str | Path, *, emit=None, cancel_event=None):
        self.unrealpak = Path(unrealpak).absolute()
        self.emit = emit or (lambda _event: None)
        self.cancel_event = cancel_event

    def _log(self, message: str) -> None:
        self.emit({"event": "log", "phase": "unrealpak", "message": message})

    def _command(self, args: list[str]) -> list[str]:
        if self.unrealpak.suffix.lower() in {".cmd", ".bat"}:
            return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(self.unrealpak), *args]
        if self.unrealpak.suffix.lower() == ".py":
            return [sys.executable, str(self.unrealpak), *args]
        return [str(self.unrealpak), *args]

    def run(self, args: list[str]) -> None:
        if not self.unrealpak.is_file():
            raise PackError(f"UnrealPak 不存在: {self.unrealpak}", "ERR_UNREALPAK_MISSING")
        command = self._command(args)
        self._log("> " + " ".join(command))
        output: list[str] = []
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                ),
            )
        except OSError as exc:
            raise PackError(f"UnrealPak 启动失败: {exc}", "ERR_UNREALPAK_START") from exc

        def drain() -> None:
            if process.stdout is None:
                return
            for line in process.stdout:
                text = line.rstrip()
                if text:
                    output.append(text)
                    self._log(text)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        while process.poll() is None:
            if self.cancel_event is not None and self.cancel_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=0.8)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        try:
                            subprocess.run(
                                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                check=False,
                            )
                        except OSError:
                            pass
                    process.kill()
                    process.wait(timeout=2)
                reader.join(timeout=0.5)
                if process.stdout is not None:
                    process.stdout.close()
                raise PackError("操作已取消", "ERR_CANCELLED")
            time.sleep(0.03)
        reader.join(timeout=1)
        if process.stdout is not None:
            process.stdout.close()
        if process.returncode != 0:
            detail = "\n".join(output[-80:])
            raise PackError(
                f"UnrealPak 命令失败(exit {process.returncode}){(': ' + detail) if detail else ''}",
                "ERR_UNREALPAK_FAILED",
            )

    def _write_response(self, path: Path, rels: list[str], source_by_rel: dict[str, object]) -> None:
        lines = [
            format_response_line(source_by_rel[rel].src, rel)
            for rel in sorted(rels, key=str.lower)
            if rel in source_by_rel
        ]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8", newline="\n")

    @staticmethod
    def _check_file(path: Path, label: str) -> None:
        if not path.is_file() or path.stat().st_size <= 0:
            raise PackError(f"{label} 未生成: {path}", "ERR_UNREALPAK_OUTPUT", [str(path)])
        if path.stat().st_size > FAT32_MAX_SIZE:
            raise PackError(f"产物超过 FAT32 上限: {path}", "ERR_FILE_TOO_LARGE", [str(path)])

    def _build_classic(self, entry, rels: list[str], source_by_rel: dict[str, object], out_root: Path, output: BuildOutput) -> list[Path]:
        artifact = out_root / entry.artifacts[0].replace("\\", "/")
        response = out_root / f"{entry.id}.resp.txt"
        self._write_response(response, rels, source_by_rel)
        output.responses.append(response)
        artifact.parent.mkdir(parents=True, exist_ok=True)
        self.run([_forward(artifact), f"-Create={_forward(response)}", "-compress"])
        self._check_file(artifact, f"PAK {entry.id}")
        return [artifact]

    def build(self, *, plan, sources, out_root: str | Path, cooked_root: str | Path, project_name: str, io_compression_format: str = "Zlib") -> BuildOutput:
        out_root = Path(out_root).absolute()
        out_root.mkdir(parents=True, exist_ok=True)
        source_by_rel = _source_map(sources)
        output = BuildOutput()
        entries = [entry for entry in plan.manifest.paks if entry.id in plan.rebuilt_ids]
        containers = [entry for entry in entries if entry.is_container]
        companions = [entry for entry in entries if not entry.is_container]

        if plan.manifest.mode == "io" and containers:
            package_manifest, script_objects = find_io_metadata(cooked_root)
            max_entry = max((record.size for entry in containers for record in entry.files.values()), default=0)
            if max_entry > FAT32_MAX_SIZE:
                raise PackError("IoStore 单文件超过 FAT32 上限", "ERR_FILE_TOO_LARGE")
            split_limit = int(plan.manifest.split_size_mb) * 1024 * 1024 or FAT32_MAX_SIZE
            partition_limit = max(split_limit, max_entry)
            global_utoc = out_root / f"{project_name}/Content/Paks/global.utoc"
            commands = out_root / "IoStoreCommands.txt"
            command_lines: list[str] = []
            container_responses: dict[str, Path] = {}
            for entry in containers:
                response = out_root / f"{entry.id}.ioresp.txt"
                self._write_response(response, plan.responses.get(entry.id, []), source_by_rel)
                output.responses.append(response)
                container_responses[entry.id] = response
                utoc = out_root / entry.artifacts[1].replace("\\", "/")
                utoc.parent.mkdir(parents=True, exist_ok=True)
                command_lines.append(
                    f"-Output={_forward(utoc)} -ContainerName={entry.id} -ResponseFile={_forward(response)}"
                )
            commands.write_text("\n".join(command_lines) + ("\n" if command_lines else ""), encoding="utf-8", newline="\n")
            output.commands.append(commands)
            args = [
                f"-CreateGlobalContainer={_forward(global_utoc)}",
                f"-CookedDirectory={_forward(Path(cooked_root).absolute())}",
                f"-PackageStoreManifest={_forward(package_manifest)}",
                f"-ScriptObjects={_forward(script_objects)}",
                f"-Commands={_forward(commands)}",
                f"-compressionformats={io_compression_format}",
                f"-maxPartitionSize={partition_limit}",
                f"-compressionMinBytesSaved={IO_COMPRESSION_MIN_BYTES_SAVED}",
                f"-compressionMinPercentSaved={IO_COMPRESSION_MIN_PERCENT_SAVED}",
            ]
            self.run(args)
            self._check_file(global_utoc, "Global UTOC")
            global_ucas = sorted(global_utoc.parent.glob("global.ucas")) + sorted(global_utoc.parent.glob("global_s*.ucas"))
            if not global_ucas:
                raise PackError("未生成 global.ucas", "ERR_UNREALPAK_OUTPUT")
            global_rel = sorted(
                [str(path.relative_to(out_root)).replace("\\", "/") for path in [global_utoc, *global_ucas]],
                key=str.lower,
            )
            plan.manifest.global_artifacts = global_rel
            output.artifacts["__global__"] = [global_utoc, *global_ucas]
            for entry in containers:
                utoc = out_root / entry.artifacts[1].replace("\\", "/")
                self._check_file(utoc, f"UTOC {entry.id}")
                ucas = sorted(utoc.parent.glob(f"{utoc.stem}.ucas")) + sorted(utoc.parent.glob(f"{utoc.stem}_s*.ucas"))
                if not ucas:
                    raise PackError(f"IoStore 容器未生成 .ucas: {entry.id}", "ERR_UNREALPAK_OUTPUT")
                rels = [str(path.relative_to(out_root)).replace("\\", "/") for path in [utoc, *ucas]]
                entry.artifacts = sorted([
                    f"{project_name}/Content/Paks/{entry.id}.pak",
                    *rels,
                ], key=str.lower)
                output.artifacts[entry.id] = [utoc, *ucas]
                sibling = self._build_classic(entry, plan.sibling_rels.get(entry.id, []), source_by_rel, out_root, output)
                output.artifacts[entry.id].extend(sibling)
        for entry in companions:
            output.artifacts[entry.id] = self._build_classic(entry, plan.responses.get(entry.id, []), source_by_rel, out_root, output)
        if plan.manifest.mode == "pak":
            for entry in entries:
                if entry.id not in output.artifacts:
                    output.artifacts[entry.id] = self._build_classic(entry, plan.responses.get(entry.id, []), source_by_rel, out_root, output)
        limit = int(plan.manifest.split_size_mb) * 1024 * 1024
        if limit:
            for entry_id, paths in output.artifacts.items():
                if entry_id == "__global__":
                    continue
                for path in paths:
                    if path.suffix.lower() != ".pak" or not path.is_file() or path.stat().st_size <= limit:
                        continue
                    if any(record.size > limit for entry in entries if entry.id == entry_id for record in entry.files.values()):
                        output.warnings.append(f"{entry_id} 含有超过分包上限的单文件，保留当前产物")
                    else:
                        output.warnings.append(f"{entry_id} 压缩后超过分包上限: {path.stat().st_size}")
        return output


def build_plan(plan, sources, *, unrealpak, out_root, cooked_root, project_name, io_compression_format="Zlib", emit=None, cancel_event=None) -> BuildOutput:
    return UnrealPakExecutor(unrealpak, emit=emit, cancel_event=cancel_event).build(
        plan=plan,
        sources=sources,
        out_root=out_root,
        cooked_root=cooked_root,
        project_name=project_name,
        io_compression_format=io_compression_format,
    )


__all__ = [
    "BuildOutput",
    "UnrealPakExecutor",
    "build_plan",
    "find_io_metadata",
    "find_unrealpak",
    "format_response_line",
]
