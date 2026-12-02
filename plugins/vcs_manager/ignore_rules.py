"""SVN 过滤规则（svn:global-ignores / svn:ignore）读取、检查与 bat 初始化封装。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


STANDARD_UE_IGNORES: tuple[str, ...] = (
    "Binaries",
    "DerivedDataCache",
    "Intermediate",
    "Saved",
    ".vs",
    ".vsconfig",
    "*.sln",
)

IGNORE_BAT_FILENAME = "ue_svn_ignore_v1.1.bat"


@dataclass(frozen=True)
class IgnoreRuleReport:
    global_ignores: tuple[str, ...]
    local_ignores: tuple[str, ...]
    all_rules: tuple[str, ...]
    missing_standard: tuple[str, ...]
    status: str  # "ok" | "incomplete" | "empty"

    @property
    def status_text(self) -> str:
        if self.status == "ok":
            return "正常（已覆盖标准 UE 规则）"
        if self.status == "empty":
            return "未配置过滤规则"
        return f"不完整（缺失：{', '.join(self.missing_standard)}）"


def _split_rules(text: str) -> list[str]:
    rules: list[str] = []
    seen: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        key = line.casefold()
        if key not in seen:
            seen.add(key)
            rules.append(line)
    return rules


def parse_ignore_rules(global_text: str, local_text: str = "") -> IgnoreRuleReport:
    global_rules = tuple(_split_rules(global_text))
    local_rules = tuple(_split_rules(local_text))
    merged: list[str] = []
    seen: set[str] = set()
    for rule in (*global_rules, *local_rules):
        key = rule.casefold()
        if key not in seen:
            seen.add(key)
            merged.append(rule)
    missing = tuple(item for item in STANDARD_UE_IGNORES if item.casefold() not in seen)
    if not merged:
        status = "empty"
    elif missing:
        status = "incomplete"
    else:
        status = "ok"
    return IgnoreRuleReport(
        global_ignores=global_rules,
        local_ignores=local_rules,
        all_rules=tuple(merged),
        missing_standard=missing,
        status=status,
    )


def resolve_ignore_bat_path(project_root: Path | str | None = None) -> Path | None:
    candidates: list[Path] = []
    if project_root:
        candidates.append(Path(project_root) / IGNORE_BAT_FILENAME)
    candidates.append(Path(__file__).resolve().parents[2] / IGNORE_BAT_FILENAME)
    for path in candidates:
        if path.is_file():
            return path
    return None


def build_ignore_bat_command(bat_path: Path, wc_root: str, mode: str = "fix") -> tuple[str, list[str]]:
    normalized_mode = "/ignore" if str(mode).strip().lower() in {"ignore", "/ignore"} else "/fix"
    # 使用 cmd /d /c call 执行 bat；配合 CommandRunner 写入换行并关闭 stdin，可确保脚本末尾 pause 立即退出。
    return "cmd.exe", ["/d", "/c", "call", str(bat_path), "/path", str(wc_root), normalized_mode]
