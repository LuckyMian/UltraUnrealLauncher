"""schema=2 PakManifest 的可扩展本地模型。"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import IO_RESPONSE_VERSION, MANIFEST_SCHEMA
from .stage_sync import SourceFile


@dataclass(frozen=True)
class FileRecord:
    size: int
    sha1: str = ""


@dataclass
class PakEntry:
    id: str
    artifacts: list[str] = field(default_factory=list)
    files: dict[str, FileRecord] = field(default_factory=dict)
    role: str = "base"
    patch_seq: int = 0
    created_at: str | None = None

    @property
    def total_size(self) -> int:
        return sum(record.size for record in self.files.values())

    @property
    def is_container(self) -> bool:
        return any(path.lower().endswith(".utoc") for path in self.artifacts)


@dataclass
class PakManifest:
    schema: int = MANIFEST_SCHEMA
    mode: str = "io"
    split_size_mb: int = 256
    paks: list[PakEntry] = field(default_factory=list)
    global_artifacts: list[str] = field(default_factory=list)
    io_response_version: int = IO_RESPONSE_VERSION
    io_compression_format: str | None = None
    pack_strategy: str | None = None
    next_patch_seq: int = 1
    deleted_files: list[str] = field(default_factory=list)
    bloat_stats: dict = field(default_factory=dict)
    version: str | None = None
    previous_version: str | None = None
    built_at: str | None = None
    build_fingerprint: str | None = None
    artifact_hashes: dict[str, dict] = field(default_factory=dict)
    remote_reused_artifacts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = {
            "schema": self.schema,
            "mode": self.mode,
            "split_size_mb": self.split_size_mb,
            "global_artifacts": list(self.global_artifacts),
            "io_response_version": self.io_response_version,
            "paks": [
                {
                    "id": entry.id,
                    "artifacts": list(entry.artifacts),
                    "files": {rel: asdict(record) for rel, record in sorted(entry.files.items())},
                    "role": entry.role,
                    "patch_seq": entry.patch_seq,
                    **({"created_at": entry.created_at} if entry.created_at else {}),
                }
                for entry in self.paks
            ],
        }
        optional = {
            "io_compression_format": self.io_compression_format,
            "pack_strategy": self.pack_strategy,
            "next_patch_seq": self.next_patch_seq,
            "deleted_files": list(self.deleted_files),
            "bloat_stats": dict(self.bloat_stats),
            "version": self.version,
            "previous_version": self.previous_version,
            "built_at": self.built_at,
            "build_fingerprint": self.build_fingerprint,
            "artifact_hashes": {rel: dict(value) for rel, value in sorted(self.artifact_hashes.items())},
            "remote_reused_artifacts": sorted({str(item).replace("\\", "/") for item in self.remote_reused_artifacts if str(item).strip()}) or None,
        }
        for key, value in optional.items():
            if value is not None and value != {}:
                data[key] = value
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "PakManifest":
        entries = []
        for raw in data.get("paks", []) or []:
            if not isinstance(raw, dict):
                continue
            files = {}
            for rel, record in (raw.get("files", {}) or {}).items():
                if not isinstance(record, dict):
                    continue
                try:
                    files[str(rel)] = FileRecord(int(record["size"]), str(record.get("sha1", "")))
                except (KeyError, TypeError, ValueError):
                    continue
            role = str(raw.get("role", "base"))
            patch_seq = int(raw.get("patch_seq", 0) or 0)
            entries.append(PakEntry(
                id=str(raw.get("id", "")),
                artifacts=[str(item) for item in raw.get("artifacts", []) or []],
                files=files,
                role=role if role in {"base", "patch"} else "base",
                patch_seq=patch_seq,
                created_at=raw.get("created_at"),
            ))
        max_seq = max((entry.patch_seq for entry in entries if entry.role == "patch"), default=0)
        return cls(
            schema=int(data.get("schema", MANIFEST_SCHEMA)),
            mode=str(data.get("mode", "pak")),
            split_size_mb=int(data.get("split_size_mb", 0)),
            paks=entries,
            global_artifacts=[str(item) for item in data.get("global_artifacts", []) or []],
            # 老版 HotpackPublisher 未写入该字段，按 v1 处理并触发一次升级重排。
            io_response_version=int(data.get("io_response_version", 1)),
            io_compression_format=data.get("io_compression_format"),
            pack_strategy=data.get("pack_strategy"),
            next_patch_seq=int(data.get("next_patch_seq", max_seq + 1) or max_seq + 1),
            deleted_files=[str(item) for item in data.get("deleted_files", []) or []],
            bloat_stats=dict(data.get("bloat_stats", {}) or {}),
            version=data.get("version"),
            previous_version=data.get("previous_version"),
            built_at=data.get("built_at"),
            build_fingerprint=data.get("build_fingerprint"),
            artifact_hashes={str(rel): dict(value) for rel, value in (data.get("artifact_hashes", {}) or {}).items() if isinstance(value, dict)},
            remote_reused_artifacts=sorted({str(item).replace("\\", "/") for item in (data.get("remote_reused_artifacts", []) or []) if str(item).strip()}),
        )

    @classmethod
    def load(cls, path: str | Path) -> "PakManifest | None":
        target = Path(path)
        if not target.is_file():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"PakManifest.json 解析失败: {target}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("PakManifest.json 根节点必须为对象")
        return cls.from_dict(data)

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, target)

    def effective_files(self) -> dict[str, FileRecord]:
        effective: dict[str, FileRecord] = {}
        ordered = sorted(
            enumerate(self.paks),
            key=lambda item: (0 if item[1].role == "base" else 1, item[1].patch_seq, item[0]),
        )
        for _, entry in ordered:
            effective.update(entry.files)
        for rel in self.deleted_files:
            effective.pop(rel, None)
        return effective

    def validate(self) -> None:
        if self.schema != MANIFEST_SCHEMA:
            raise ValueError("PakManifest schema 必须为 2")
        if self.mode not in {"pak", "io"}:
            raise ValueError("PakManifest mode 必须为 pak 或 io")
        if self.split_size_mb < 0:
            raise ValueError("split_size_mb 不能为负数")
        if self.mode == "io" and self.io_response_version < 1:
            raise ValueError("io_response_version 无效")
        if self.version is not None:
            from .versioning import validate_version
            validate_version(self.version)
        if self.previous_version is not None:
            from .versioning import validate_version
            validate_version(self.previous_version)
        if self.built_at is not None:
            datetime.strptime(self.built_at, "%Y-%m-%dT%H:%M:%SZ")
        if self.build_fingerprint is not None and not __import__("re").fullmatch(r"[0-9a-f]{64}", self.build_fingerprint):
            raise ValueError("build_fingerprint 无效")
        for entry in self.paks:
            if entry.role not in {"base", "patch"} or entry.patch_seq < 0:
                raise ValueError("PakEntry role 或 patch_seq 无效")
            if entry.role == "base" and entry.patch_seq != 0:
                raise ValueError("base PakEntry 的 patch_seq 必须为 0")
            if entry.role == "patch" and entry.patch_seq < 1:
                raise ValueError("patch PakEntry 的 patch_seq 必须至少为 1")

    def compute_bloat_stats(self, *, patch_count_threshold: int = 10, shadowed_bytes_threshold: int = 2 * 1024**3, ratio_threshold: float = 0.20) -> dict:
        effective = self.effective_files()
        latest_seen: dict[str, FileRecord] = {}
        shadowed_files = 0
        shadowed_bytes = 0
        shadowed_rels: set[str] = set()
        ordered = sorted(self.paks, key=lambda entry: (0 if entry.role == "base" else 1, entry.patch_seq))
        for entry in ordered:
            for rel, record in entry.files.items():
                if rel in latest_seen:
                    shadowed_files += 1
                    shadowed_bytes += latest_seen[rel].size
                    shadowed_rels.add(rel)
                latest_seen[rel] = record
        for rel in self.deleted_files:
            if rel in latest_seen and rel not in shadowed_rels:
                shadowed_files += 1
                shadowed_bytes += latest_seen[rel].size
        physical = sum(record.size for entry in self.paks for record in entry.files.values())
        cooked = sum(record.size for record in effective.values())
        ratio = shadowed_bytes / (cooked + shadowed_bytes) if cooked + shadowed_bytes else 0.0
        reasons = []
        patch_count = sum(1 for entry in self.paks if entry.role == "patch")
        if patch_count >= patch_count_threshold:
            reasons.append(f"patch_pak_count >= {patch_count_threshold}")
        if shadowed_bytes >= shadowed_bytes_threshold:
            reasons.append(f"shadowed_cooked_bytes >= {shadowed_bytes_threshold}")
        if ratio >= ratio_threshold:
            reasons.append(f"bloat_ratio >= {ratio_threshold:.2f}")
        stats = {
            "base_pak_count": sum(1 for entry in self.paks if entry.role == "base"),
            "patch_pak_count": patch_count,
            "effective_files": len(effective),
            "effective_cooked_bytes": cooked,
            "physical_pak_bytes": physical,
            "shadowed_files": shadowed_files,
            "shadowed_cooked_bytes": shadowed_bytes,
            "bloat_ratio": ratio,
            "compact_recommended": bool(reasons),
            "reasons": reasons,
        }
        self.bloat_stats = stats
        return stats


def now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_bloat_stats(manifest: PakManifest, **kwargs) -> dict:
    """函数式调用别名，便于发布端报告模块直接使用。"""
    return manifest.compute_bloat_stats(**kwargs)


__all__ = ["FileRecord", "PakEntry", "PakManifest", "SourceFile", "compute_bloat_stats", "now_utc"]
