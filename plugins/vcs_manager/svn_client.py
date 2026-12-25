"""SVN 命令行封装与标准 XML 输出解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import locale
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any, Iterable
import xml.etree.ElementTree as ET


BEIJING_TIME = timezone(timedelta(hours=8))
SVN_TARGETS_COUNT_THRESHOLD = 10
SVN_TARGETS_CHAR_THRESHOLD = 2000

LOCAL_STATUS_LABELS = {
    "normal": "正常",
    "modified": "已修改 (M)",
    "added": "已新增 (A)",
    "deleted": "已删除 (D)",
    "replaced": "已替换 (R)",
    "conflicted": "冲突 (C)",
    "unversioned": "未版本化 (?)",
    "missing": "本地缺失 (!)",
    "obstructed": "类型阻塞 (~)",
    "ignored": "已忽略 (I)",
    "external": "外部引用 (X)",
    "incomplete": "不完整",
    "none": "—",
}

REMOTE_STATUS_LABELS = {
    "modified": "远端已更新",
    "added": "远端新增",
    "deleted": "远端已删除",
    "replaced": "远端已替换",
    "none": "—",
    "normal": "—",
}


@dataclass(frozen=True)
class SvnRepoInfo:
    wc_root: str = ""
    url: str = ""
    revision: str = ""
    repository_root: str = ""
    last_changed_rev: str = ""
    last_changed_author: str = ""
    last_changed_date: str = ""


@dataclass(frozen=True)
class SvnStatusEntry:
    path: str
    full_path: str
    item_status: str
    props_status: str = "none"
    repos_item_status: str = "none"
    repos_props_status: str = "none"
    wc_locked: bool = False
    tree_conflicted: bool = False
    conflicted: bool = False
    conflict_types: tuple[str, ...] = ()
    revision: str = ""
    repos_rev: str = ""

    @property
    def is_local_change(self) -> bool:
        return (
            self.item_status in {"modified", "added", "deleted", "replaced", "missing", "obstructed"}
            or self.props_status in {"modified", "conflicted"}
        )

    @property
    def is_unversioned(self) -> bool:
        return self.item_status == "unversioned"

    @property
    def is_incomplete(self) -> bool:
        return self.item_status == "incomplete"

    @property
    def is_remote_update(self) -> bool:
        return (
            self.repos_item_status not in {"none", "normal", ""}
            or self.repos_props_status not in {"none", "normal", ""}
        )

    @property
    def local_label(self) -> str:
        base = LOCAL_STATUS_LABELS.get(self.item_status, self.item_status)
        if self.props_status in {"modified", "conflicted"}:
            prop_txt = "属性冲突" if self.props_status == "conflicted" else "属性已改"
            if self.item_status in {"normal", "none"}:
                return prop_txt
            return f"{base} / {prop_txt}"
        return base

    @property
    def remote_label(self) -> str:
        if self.repos_item_status not in {"none", "normal", ""}:
            return REMOTE_STATUS_LABELS.get(self.repos_item_status, self.repos_item_status)
        if self.repos_props_status not in {"none", "normal", ""}:
            return "远端属性更新"
        return "—"

    @property
    def conflict_label(self) -> str:
        if not self.conflicted:
            return "—"
        return " / ".join(self.conflict_types) if self.conflict_types else "冲突"


@dataclass
class SvnStatusSummary:
    entries: list[SvnStatusEntry] = field(default_factory=list)
    locked: bool = False

    @property
    def conflicts(self) -> list[SvnStatusEntry]:
        return [e for e in self.entries if e.conflicted]

    @property
    def local_changes(self) -> list[SvnStatusEntry]:
        return [e for e in self.entries if e.is_local_change]

    @property
    def unversioned(self) -> list[SvnStatusEntry]:
        return [e for e in self.entries if e.is_unversioned]

    @property
    def committable(self) -> list[SvnStatusEntry]:
        return [e for e in self.entries if (e.is_local_change or e.is_unversioned) and not e.conflicted]

    @property
    def remote_updates(self) -> list[SvnStatusEntry]:
        return [e for e in self.entries if e.is_remote_update]

    @property
    def incomplete_entries(self) -> list[SvnStatusEntry]:
        return [e for e in self.entries if e.is_incomplete]

    @property
    def has_incomplete(self) -> bool:
        return bool(self.incomplete_entries)

    @property
    def has_local_changes(self) -> bool:
        return bool(self.local_changes or self.unversioned)

    @property
    def has_remote_updates(self) -> bool:
        return bool(self.remote_updates)


@dataclass(frozen=True)
class SvnLogEntry:
    revision: str
    author: str
    date_beijing: str
    message: str
    changed_paths: tuple[tuple[str, str], ...] = ()


def format_svn_iso_date(iso_text: str) -> str:
    text = (iso_text or "").strip()
    if not text:
        return "—"
    try:
        normalized = text.replace("Z", "+00:00")
        if "." in normalized:
            head, tail = normalized.split(".", 1)
            tz_index = max(tail.find("+"), tail.find("-"))
            if tz_index != -1:
                frac = tail[:tz_index][:6]
                tz = tail[tz_index:]
                normalized = f"{head}.{frac}{tz}"
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BEIJING_TIME).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


def _extract_xml_fragment(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    idx = raw.find("<?xml")
    if idx != -1:
        return raw[idx:]
    idx = raw.find("<")
    return raw[idx:] if idx != -1 else raw


def parse_svn_info_xml(xml_text: str) -> SvnRepoInfo:
    fragment = _extract_xml_fragment(xml_text)
    if not fragment:
        return SvnRepoInfo()
    root = ET.fromstring(fragment)
    entry = root.find("entry")
    if entry is None:
        return SvnRepoInfo()
    wc_root = (entry.findtext("wc-info/wcroot-abspath") or "").strip()
    if wc_root:
        wc_root = str(Path(wc_root))
    url = (entry.findtext("url") or "").strip()
    repo_root = (entry.findtext("repository/root") or "").strip()
    revision = entry.attrib.get("revision", "").strip()
    commit = entry.find("commit")
    last_rev = commit.attrib.get("revision", "").strip() if commit is not None else ""
    last_author = (commit.findtext("author") or "").strip() if commit is not None else ""
    last_date = format_svn_iso_date(commit.findtext("date") or "") if commit is not None else ""
    return SvnRepoInfo(
        wc_root=wc_root,
        url=url,
        revision=revision,
        repository_root=repo_root,
        last_changed_rev=last_rev,
        last_changed_author=last_author,
        last_changed_date=last_date,
    )


def parse_svn_status_xml(xml_text: str, wc_root: str) -> SvnStatusSummary:
    fragment = _extract_xml_fragment(xml_text)
    if not fragment:
        return SvnStatusSummary()
    root = ET.fromstring(fragment)
    base_dir = Path(wc_root)
    entries: list[SvnStatusEntry] = []
    any_locked = False

    for entry in root.findall(".//entry"):
        raw_path = entry.attrib.get("path", "").strip()
        if not raw_path:
            continue
        p = Path(raw_path)
        full_path = str(p if p.is_absolute() else (base_dir / p))
        try:
            rel_path = str(Path(full_path).resolve().relative_to(base_dir.resolve()))
        except (ValueError, OSError):
            rel_path = raw_path
        if rel_path == ".":
            rel_path = "."

        wc_status = entry.find("wc-status")
        item_status = wc_status.attrib.get("item", "none") if wc_status is not None else "none"
        props_status = wc_status.attrib.get("props", "none") if wc_status is not None else "none"
        wc_locked = (wc_status.attrib.get("wc-locked", "false").lower() == "true") if wc_status is not None else False
        tree_conflicted = (
            wc_status.attrib.get("tree-conflicted", "false").lower() == "true"
        ) if wc_status is not None else False
        revision = wc_status.attrib.get("revision", "") if wc_status is not None else ""

        repos_status = entry.find("repos-status")
        repos_item = repos_status.attrib.get("item", "none") if repos_status is not None else "none"
        repos_props = repos_status.attrib.get("props", "none") if repos_status is not None else "none"
        repos_rev = ""
        if repos_status is not None:
            commit_el = repos_status.find("commit")
            if commit_el is not None:
                repos_rev = commit_el.attrib.get("revision", "")

        conflict_types: list[str] = []
        if item_status == "conflicted":
            conflict_types.append("内容冲突")
        if props_status == "conflicted":
            conflict_types.append("属性冲突")
        if tree_conflicted:
            conflict_types.append("树冲突")
        conflicted = bool(conflict_types)
        if wc_locked:
            any_locked = True

        # 过滤掉纯 normal 且无远端更新、无锁定、无冲突的条目
        if (
            item_status in {"normal", "none"}
            and props_status in {"normal", "none"}
            and repos_item in {"normal", "none"}
            and repos_props in {"normal", "none"}
            and not wc_locked
            and not conflicted
        ):
            continue

        entries.append(
            SvnStatusEntry(
                path=rel_path,
                full_path=full_path,
                item_status=item_status,
                props_status=props_status,
                repos_item_status=repos_item,
                repos_props_status=repos_props,
                wc_locked=wc_locked,
                tree_conflicted=tree_conflicted,
                conflicted=conflicted,
                conflict_types=tuple(conflict_types),
                revision=revision,
                repos_rev=repos_rev,
            )
        )

    return SvnStatusSummary(entries=entries, locked=any_locked)


def parse_svn_log_xml(xml_text: str) -> list[SvnLogEntry]:
    fragment = _extract_xml_fragment(xml_text)
    if not fragment:
        return []
    root = ET.fromstring(fragment)
    result: list[SvnLogEntry] = []
    for item in root.findall("logentry"):
        rev = item.attrib.get("revision", "").strip()
        author = (item.findtext("author") or "—").strip()
        date_str = format_svn_iso_date(item.findtext("date") or "")
        msg = (item.findtext("msg") or "").strip()
        changed: list[tuple[str, str]] = []
        paths_el = item.find("paths")
        if paths_el is not None:
            for p_el in paths_el.findall("path"):
                action = p_el.attrib.get("action", "").strip()
                p_text = (p_el.text or "").strip()
                if p_text:
                    changed.append((action, p_text))
        result.append(
            SvnLogEntry(
                revision=rev,
                author=author,
                date_beijing=date_str,
                message=msg,
                changed_paths=tuple(changed),
            )
        )
    return result


_E720005_WC_CONTEXT_HINTS = (
    ".svn",
    "move",
    "work queue",
    "wc db",
    "cleanup",
    "pristine",
    "can't set file",
    "can't open file",
    "can't remove file",
    "工作队列",
    "移动",
)

_SVN_ERROR_CODE_RE = re.compile(r"\bE\d{6}\b", re.IGNORECASE)
_SVN_MOVE_PATHS_RE = re.compile(
    r"Can't\s+move\s+'([^']+)'\s+to\s+'([^']+)'",
    re.IGNORECASE,
)
_SVN_QUOTED_PATH_RE = re.compile(r"'([^'\r\n]+)'")


def needs_cleanup_from_error(stderr_text: str) -> bool:
    lower = (stderr_text or "").lower()
    if (
        "e155004" in lower
        or "e155037" in lower
        or "e155009" in lower
        or ("working copy" in lower and "locked" in lower)
        or "run 'svn cleanup'" in lower
        or "svn cleanup" in lower
        or "previous operation has not finished" in lower
        or "failed to run the wc db work queue" in lower
        or "unable to create pristine install stream" in lower
    ):
        return True
    if "e720005" in lower and any(hint in lower for hint in _E720005_WC_CONTEXT_HINTS):
        return True
    return False


def _looks_like_fs_path(token: str) -> bool:
    text = (token or "").strip()
    if not text or len(text) < 2:
        return False
    low = text.lower()
    if low.startswith(("svn ", "http://", "https://", "svn://")):
        return False
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("\\\\") or text.startswith("/"):
        return True
    if ("\\" in text or "/" in text) and not low.startswith("e1"):
        return True
    return False


def _to_sanitized_rel_path(raw_path: str, wc_root: str) -> str:
    text = (raw_path or "").strip()
    if not text:
        return ""
    if wc_root:
        try:
            root_path = Path(wc_root).resolve()
            cand = Path(text)
            cand_resolved = (cand if cand.is_absolute() else (root_path / cand)).resolve()
            if cand_resolved.is_relative_to(root_path):
                rel = cand_resolved.relative_to(root_path).as_posix()
                return rel if rel else "."
        except (OSError, ValueError):
            pass
        # 回退字符串前缀匹配（兼容单测中构造的虚拟 Windows 盘符路径）
        norm_root = os.path.normpath(wc_root).replace("/", "\\").rstrip("\\").lower()
        norm_cand = os.path.normpath(text).replace("/", "\\")
        if norm_cand.lower() == norm_root:
            return "."
        prefix = norm_root + "\\"
        if norm_cand.lower().startswith(prefix):
            return norm_cand[len(prefix) :].replace("\\", "/")
    # 不在 wc_root 内时仅保留文件名，避免泄露本机绝对路径
    return Path(text.replace("\\", "/")).name or text


def parse_svn_error_details(
    stderr: str,
    stdout: str = "",
    wc_root: str = "",
) -> dict[str, Any]:
    """解析 SVN 错误输出，提取去重错误码、阻塞路径与脱敏相对路径。"""
    combined = "\n".join(part for part in (stderr or "", stdout or "") if part)
    lower = combined.lower()

    error_codes: list[str] = []
    for match in _SVN_ERROR_CODE_RE.finditer(combined):
        code = match.group(0).upper()
        if code not in error_codes:
            error_codes.append(code)

    blocked_paths: list[str] = []
    seen_norm: set[str] = set()

    def _add_path(raw: str) -> None:
        cleaned = (raw or "").strip()
        if not _looks_like_fs_path(cleaned):
            return
        key = os.path.normcase(os.path.normpath(cleaned))
        if key not in seen_norm:
            seen_norm.add(key)
            blocked_paths.append(cleaned)

    # 优先提取 move 'src' to 'dst'，并将目标文件排在前面便于定位业务资产
    for mv in _SVN_MOVE_PATHS_RE.finditer(combined):
        _add_path(mv.group(2))
        _add_path(mv.group(1))

    for quoted in _SVN_QUOTED_PATH_RE.finditer(combined):
        _add_path(quoted.group(1))

    blocked_rel_paths: list[str] = []
    seen_rel: set[str] = set()
    for p in blocked_paths:
        rel = _to_sanitized_rel_path(p, wc_root)
        if not rel or rel == ".":
            continue
        key = rel.lower()
        if key not in seen_rel:
            seen_rel.add(key)
            blocked_rel_paths.append(rel)

    access_denied = (
        "E720005" in error_codes
        or "access is denied" in lower
        or "拒绝访问" in combined
        or "permission denied" in lower
    )
    work_queue_stuck = (
        "E155009" in error_codes
        or "E155037" in error_codes
        or "wc db work queue" in lower
        or "previous operation has not finished" in lower
    )
    return {
        "error_codes": error_codes,
        "blocked_paths": blocked_paths,
        "blocked_rel_paths": blocked_rel_paths,
        "access_denied": access_denied,
        "work_queue_stuck": work_queue_stuck,
    }


def resolve_wc_root_fallback(target_path: str) -> str:
    """向上查找最近的包含 .svn 目录的祖先目录作为工作副本根目录（避免误清父仓库）。"""
    raw = str(target_path or "").strip()
    if not raw:
        return ""
    try:
        current = Path(raw)
        if current.is_file():
            current = current.parent
        for candidate in (current, *current.parents):
            if (candidate / ".svn").is_dir():
                return str(candidate)
    except OSError:
        pass
    return raw


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):
            return True
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        if attrs & reparse_flag:
            return True
    except OSError:
        return True
    return False


def _has_reparse_in_chain(path: Path, stop_at: Path) -> bool:
    """检查 path 及位于 stop_at 之下的每一级父目录是否包含 symlink/junction/重解析点。"""
    cur = path
    while True:
        if _is_reparse_or_symlink(cur):
            return True
        if cur == stop_at or cur.parent == cur:
            break
        cur = cur.parent
    return False


def clear_readonly_for_paths(wc_root: str, paths: Iterable[str]) -> list[str]:
    """仅对严格位于 wc_root 内的普通阻塞文件或 .svn/tmp/svn-* 解除只读位。

    安全边界：
    - 严格校验 `resolved.is_relative_to(root_resolved)`，拒绝路径逃逸；
    - 拒绝目录、符号链接/junction/重解析点；
    - 拒绝 `.svn/wc.db*` 及除 `.svn/tmp/svn-*` 外的全部 `.svn` 元数据文件。
    """
    raw_root = str(wc_root or "").strip()
    if not raw_root:
        return []
    try:
        root_path = Path(raw_root)
        if not root_path.is_dir() or _is_reparse_or_symlink(root_path):
            return []
        root_resolved = root_path.resolve()
    except OSError:
        return []

    cleared: list[str] = []
    seen: set[str] = set()
    for raw in paths or ():
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            cand = Path(text)
            if not cand.is_absolute():
                cand = root_resolved / cand
            # 先在不解析符号链接的状态下检测路径及其中间目录是否含重解析点
            if not cand.exists() and not cand.is_symlink():
                continue
            if _is_reparse_or_symlink(cand):
                continue
            resolved = cand.resolve()
            if not resolved.is_relative_to(root_resolved):
                continue
            if _has_reparse_in_chain(cand, root_resolved):
                continue
            if not resolved.is_file():
                continue

            rel = resolved.relative_to(root_resolved)
            parts_lower = [part.lower() for part in rel.parts]
            if not parts_lower:
                continue
            if parts_lower[0] == ".svn":
                # 仅允许 .svn/tmp/svn-* 临时文件，明确禁止 .svn/wc.db* 与其他元数据
                if not (
                    len(parts_lower) == 3
                    and parts_lower[1] == "tmp"
                    and parts_lower[2].startswith("svn-")
                ):
                    continue

            st = os.lstat(resolved)
            attrs = getattr(st, "st_file_attributes", 0)
            readonly_flag = getattr(stat, "FILE_ATTRIBUTE_READONLY", 0x1)
            is_readonly = (not bool(st.st_mode & stat.S_IWRITE)) or bool(attrs & readonly_flag)
            if not is_readonly:
                continue

            os.chmod(resolved, st.st_mode | stat.S_IWRITE)
            rel_posix = rel.as_posix()
            if rel_posix not in seen:
                seen.add(rel_posix)
                cleared.append(rel_posix)
        except (OSError, ValueError):
            continue
    return cleared


def ensure_svn_tmp_dir(target_path: str) -> bool:
    """确保 SVN 工作副本的 .svn/tmp 目录存在，避免因空目录缺失触发 E720003。

    若补建了缺失的 .svn/tmp 目录返回 True，否则返回 False。
    """
    raw = str(target_path or "").strip()
    if not raw:
        return False
    try:
        current = Path(raw)
        if current.is_file():
            current = current.parent
        if not current.is_dir():
            return False
        for candidate in (current, *current.parents):
            svn_dir = candidate / ".svn"
            if svn_dir.is_dir():
                tmp_dir = svn_dir / "tmp"
                if not tmp_dir.exists():
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    return True
                return False
    except OSError:
        return False
    return False


def is_out_of_date_error(stderr_text: str) -> bool:
    lower = (stderr_text or "").lower()
    return (
        "out of date" in lower
        or "e155011" in lower
        or "e160028" in lower
        or "e170004" in lower
        or "过期" in (stderr_text or "")
    )


def _escape_svn_peg_path(path: str) -> str:
    text = str(path).strip()
    if "@" in text and not text.endswith("@"):
        return f"{text}@"
    return text


def _should_use_targets_file(file_paths: list[str]) -> bool:
    if len(file_paths) > SVN_TARGETS_COUNT_THRESHOLD:
        return True
    total_chars = sum(len(str(p)) + 3 for p in file_paths)
    return total_chars > SVN_TARGETS_CHAR_THRESHOLD


def write_svn_targets_file(file_paths: list[str]) -> str:
    """将目标路径写入临时文件供 SVN `--targets` 读取，规避 Windows 命令行长度限制。"""
    lines = [_escape_svn_peg_path(p) for p in file_paths if str(p).strip()]
    payload_text = "\n".join(lines) + ("\n" if lines else "")
    # Windows 下 svn.exe 按系统 ANSI 代码页（GetACP -> mbcs）解析 --targets，不受 PYTHONUTF8 影响
    encoding = "mbcs" if sys.platform == "win32" else (locale.getpreferredencoding(False) or "utf-8")
    try:
        payload_bytes = payload_text.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        payload_bytes = payload_text.encode("utf-8")
    with tempfile.NamedTemporaryFile(
        mode="wb",
        prefix="uul_svn_targets_",
        suffix=".txt",
        delete=False,
    ) as fp:
        fp.write(payload_bytes)
        return fp.name


def build_info_args(target_path: str) -> list[str]:
    return ["info", "--xml", "--non-interactive", target_path]


def build_status_args(target_path: str, show_updates: bool = True) -> list[str]:
    args = ["status", "--xml", "--non-interactive"]
    if show_updates:
        args.append("--show-updates")
    args.append(target_path)
    return args


def build_cleanup_args(target_path: str) -> list[str]:
    return ["cleanup", "--non-interactive", target_path]


def build_add_args(file_paths: list[str], *, targets_file: str | None = None) -> list[str]:
    if targets_file:
        return ["add", "--parents", "--force", "--non-interactive", "--targets", targets_file]
    return ["add", "--parents", "--force", "--non-interactive", *file_paths]


def build_commit_args(
    file_paths: list[str],
    message: str,
    *,
    targets_file: str | None = None,
) -> list[str]:
    if targets_file:
        return ["commit", "--non-interactive", "-m", message, "--targets", targets_file]
    return ["commit", "--non-interactive", "-m", message, *file_paths]


def build_update_args(target_path: str) -> list[str]:
    return ["update", "--non-interactive", "--accept", "postpone", target_path]


def build_resolve_args(
    file_paths: list[str],
    accept_mode: str,
    *,
    targets_file: str | None = None,
) -> list[str]:
    if accept_mode not in {"theirs-full", "mine-full", "working", "base"}:
        raise ValueError(f"不支持的冲突解决策略：{accept_mode}")
    if targets_file:
        return ["resolve", "--non-interactive", "--accept", accept_mode, "--targets", targets_file]
    return ["resolve", "--non-interactive", "--accept", accept_mode, *file_paths]


def prepare_add_command(file_paths: list[str]) -> tuple[list[str], list[str]]:
    if _should_use_targets_file(file_paths):
        targets_file = write_svn_targets_file(file_paths)
        return build_add_args(file_paths, targets_file=targets_file), [targets_file]
    return build_add_args(file_paths), []


def prepare_commit_command(file_paths: list[str], message: str) -> tuple[list[str], list[str]]:
    if _should_use_targets_file(file_paths):
        targets_file = write_svn_targets_file(file_paths)
        return build_commit_args(file_paths, message, targets_file=targets_file), [targets_file]
    return build_commit_args(file_paths, message), []


def prepare_resolve_command(file_paths: list[str], accept_mode: str) -> tuple[list[str], list[str]]:
    if accept_mode not in {"theirs-full", "mine-full", "working", "base"}:
        raise ValueError(f"不支持的冲突解决策略：{accept_mode}")
    if _should_use_targets_file(file_paths):
        targets_file = write_svn_targets_file(file_paths)
        return build_resolve_args(file_paths, accept_mode, targets_file=targets_file), [targets_file]
    return build_resolve_args(file_paths, accept_mode), []


def build_log_args(file_path: str, limit: int = 50) -> list[str]:
    return ["log", "-v", "--xml", "--non-interactive", "-l", str(max(1, int(limit))), file_path]


def build_cat_head_args(file_path: str) -> list[str]:
    return ["cat", "-r", "HEAD", "--non-interactive", file_path]


def build_propget_args(prop_name: str, target_path: str) -> list[str]:
    return ["propget", prop_name, "--non-interactive", target_path]
