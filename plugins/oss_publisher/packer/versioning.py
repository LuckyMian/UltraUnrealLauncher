"""Deterministic version and build fingerprint helpers for local packaging."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_DOWN
import hashlib
import json
import re
from typing import Iterable, Mapping

_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", re.ASCII)
_DECIMAL_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", re.IGNORECASE)


def parse_version(value: str | None) -> Decimal | None:
    """Parse legacy versions into a non-negative Decimal with two places."""
    if not isinstance(value, str) or not value.strip():
        return None
    match = _DECIMAL_VERSION.match(value.strip())
    if not match:
        return None
    try:
        major = Decimal(match.group(1))
        minor = match.group(2) or "0"
        if match.group(3) is not None:
            return (major + Decimal(minor) / Decimal("10") + Decimal(match.group(3)) / Decimal("100")).quantize(Decimal("0.01"))
        scale = Decimal("10") if len(minor) == 1 else Decimal("100")
        return (major + Decimal(minor) / scale).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def format_version(value: Decimal | int | str) -> str:
    parsed = value if isinstance(value, Decimal) else parse_version(str(value))
    if parsed is None:
        raise ValueError("版本号无效")
    if parsed < 0:
        raise ValueError("版本号不能为负数")
    return format(parsed.quantize(Decimal("0.01"), rounding=ROUND_DOWN), ".2f")


def validate_version(value: str) -> str:
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError("版本号无效")
    return value


def compute_version(previous_version: str | None = None, *, strategy: str = "patch",
                    effective_strategy: str | None = None, no_changes: bool = False,
                    override: str = "") -> str:
    """Return the next two-decimal version using the effective strategy."""
    if strategy not in {"patch", "compact", "full"}:
        raise ValueError("策略必须为 patch、compact 或 full")
    effective = effective_strategy or strategy
    if effective not in {"patch", "compact", "full"}:
        raise ValueError("生效策略无效")
    if override:
        return validate_version(override)
    previous = parse_version(previous_version)
    if previous is None:
        return "1.00"
    previous_text = format_version(previous)
    if no_changes:
        return previous_text
    if effective == "patch":
        return format_version(previous + Decimal("0.01"))
    if effective == "compact":
        tenth = (previous * Decimal("10")).to_integral_value(rounding=ROUND_DOWN) / Decimal("10")
        return format_version(tenth + Decimal("0.1"))
    return format_version(previous.to_integral_value(rounding=ROUND_DOWN) + Decimal("1"))


def _records(values: Iterable | Mapping | None, hash_name: str) -> list[list]:
    result = []
    if values is None:
        return result
    iterable = values.items() if isinstance(values, Mapping) else values
    for item in iterable:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], Mapping):
            rel, record = item
            row = [str(rel), int(record.get("size", 0)), str(record.get(hash_name, ""))]
        elif isinstance(item, Mapping):
            row = [str(item.get("rel", item.get("path", ""))), int(item.get("size", 0)), str(item.get(hash_name, ""))]
        else:
            rel, size, digest = item
            row = [str(rel), int(size), str(digest)]
        result.append(row)
    return sorted(result, key=lambda row: row[0])


def compute_build_fingerprint(project_name: str, mode: str, split_size_mb: int,
                              effective_strategy: str, artifacts: Iterable | Mapping | None = None,
                              logical_files: Iterable | Mapping | None = None,
                              final_artifacts: Iterable | Mapping | None = None) -> str:
    payload = {
        "fingerprint_schema": 1,
        "project_name": project_name,
        "mode": mode,
        "split_size_mb": int(split_size_mb),
        "effective_strategy": effective_strategy,
        "artifacts": _records(final_artifacts if final_artifacts is not None else artifacts, "sha256"),
        "logical_files": _records(logical_files, "sha1"),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


next_version = compute_version
calculate_version = compute_version

__all__ = ["calculate_version", "compute_build_fingerprint", "compute_version", "format_version", "next_version", "parse_version", "validate_version"]
