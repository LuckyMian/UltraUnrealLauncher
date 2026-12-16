"""SVN 命令行封装与标准 XML 输出解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import locale
from pathlib import Path
import sys
import tempfile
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


def needs_cleanup_from_error(stderr_text: str) -> bool:
    lower = (stderr_text or "").lower()
    return (
        "e155004" in lower
        or ("working copy" in lower and "locked" in lower)
        or "run 'svn cleanup'" in lower
        or "svn cleanup" in lower
        or "unable to create pristine install stream" in lower
    )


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
