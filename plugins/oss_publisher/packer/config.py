"""打包配置和统一异常。"""

from __future__ import annotations

from dataclasses import dataclass

FAT32_MAX_SIZE = 4294967295
MANIFEST_SCHEMA = 2
IO_RESPONSE_VERSION = 2
IO_CONTAINER_EXTS = frozenset({".uasset", ".umap", ".ubulk", ".uptnl", ".ushaderbytecode"})
IO_COMPRESSION_MIN_BYTES_SAVED = 64
IO_COMPRESSION_MIN_PERCENT_SAVED = 1


class PackError(Exception):
    """可直接转换为 worker.error_event 的打包异常。"""

    def __init__(self, message: str, code: str = "ERR_PACK", details=None):
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass(frozen=True)
class PackConfig:
    pack_mode: str = "io"
    strategy: str = "patch"
    split_size_mb: int = 256
    io_compression_format: str = "Zlib"
    bloat_warn_patch_count: int = 10
    bloat_warn_shadowed_bytes: int = 2 * 1024**3
    bloat_warn_ratio: float = 0.20
    allow_shadowed_deletes: bool = False
    force_full_hash: bool = False
    dry_run: bool = False

    def __post_init__(self) -> None:
        mode = str(self.pack_mode).lower()
        strategy = str(self.strategy).lower()
        if mode not in {"io", "pak"}:
            raise PackError("pack_mode 必须为 io 或 pak", "ERR_INVALID_ARGS")
        if strategy not in {"patch", "compact", "full"}:
            raise PackError("strategy 必须为 patch、compact 或 full", "ERR_INVALID_ARGS")
        if int(self.split_size_mb) < 0:
            raise PackError("split_size_mb 不能为负数", "ERR_INVALID_ARGS")
        for name in (
            "bloat_warn_patch_count",
            "bloat_warn_shadowed_bytes",
        ):
            if int(getattr(self, name)) < 0:
                raise PackError(f"{name} 不能为负数", "ERR_INVALID_ARGS")
        if float(self.bloat_warn_ratio) < 0:
            raise PackError("bloat_warn_ratio 不能为负数", "ERR_INVALID_ARGS")
        object.__setattr__(self, "pack_mode", mode)
        object.__setattr__(self, "strategy", strategy)
        object.__setattr__(self, "split_size_mb", int(self.split_size_mb))
        object.__setattr__(self, "bloat_warn_patch_count", int(self.bloat_warn_patch_count))
        object.__setattr__(self, "bloat_warn_shadowed_bytes", int(self.bloat_warn_shadowed_bytes))
        object.__setattr__(self, "bloat_warn_ratio", float(self.bloat_warn_ratio))
