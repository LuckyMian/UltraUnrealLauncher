"""Git 命令构造、porcelain v2 状态、分支和日志解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

BEIJING_TIME = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class GitRepoInfo:
    repo_root: str = ""
    remote_url: str = ""
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    detached: bool = False
    merging: bool = False
    rebasing: bool = False


@dataclass(frozen=True)
class GitStatusEntry:
    path: str
    full_path: str
    worktree_status: str = " "
    index_status: str = " "
    conflict: bool = False
    untracked: bool = False
    ignored: bool = False
    original_path: str = ""
    submodule: str = ""

    @property
    def is_conflicted(self) -> bool:
        return self.conflict

    @property
    def is_local_change(self) -> bool:
        return self.untracked or self.index_status not in {" ", "."} or self.worktree_status not in {" ", "."}

    @property
    def is_staged(self) -> bool:
        return self.index_status not in {" ", "."}

    @property
    def worktree_label(self) -> str:
        return {"M": "已修改", "D": "已删除", "A": "已新增", "R": "已重命名", "C": "已复制"}.get(
            self.worktree_status, "未跟踪" if self.untracked else self.worktree_status.strip() or "—"
        )

    @property
    def index_label(self) -> str:
        return {"M": "已暂存", "D": "已暂存删除", "A": "已暂存新增", "R": "已暂存重命名"}.get(
            self.index_status, self.index_status.strip() or "—"
        )


@dataclass
class GitStatusSummary:
    entries: list[GitStatusEntry] = field(default_factory=list)
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    detached: bool = False
    merging: bool = False
    rebasing: bool = False
    repo_root: str = ""

    @property
    def local_changes(self) -> list[GitStatusEntry]:
        return [entry for entry in self.entries if entry.is_local_change]

    @property
    def staged_changes(self) -> list[GitStatusEntry]:
        return [entry for entry in self.entries if entry.is_staged]

    @property
    def untracked(self) -> list[GitStatusEntry]:
        return [entry for entry in self.entries if entry.untracked]

    @property
    def conflicts(self) -> list[GitStatusEntry]:
        return [entry for entry in self.entries if entry.conflict]

    @property
    def has_local_changes(self) -> bool:
        return bool(self.local_changes)

    @property
    def has_remote_updates(self) -> bool:
        return self.behind > 0

    @property
    def is_dirty(self) -> bool:
        return self.has_local_changes or bool(self.conflicts)


@dataclass(frozen=True)
class GitBranchInfo:
    name: str
    is_current: bool = False
    is_remote: bool = False
    upstream: str = ""
    commit: str = ""
    subject: str = ""


@dataclass(frozen=True)
class GitLogEntry:
    commit: str
    author: str
    date_beijing: str
    subject: str
    body: str = ""

    @property
    def hash(self) -> str:
        return self.commit

    @property
    def message(self) -> str:
        return self.subject


def _prefix(repo_root: str) -> list[str]:
    return ["-c", "core.quotepath=false", "-C", str(repo_root)]


def build_git_status_args(repo_root: str, *, show_untracked: bool = True) -> list[str]:
    args = _prefix(repo_root) + ["status", "--porcelain=v2", "--branch"]
    if show_untracked:
        args.append("-uall")
    return args


def build_git_fetch_args(repo_root: str, remote: str = "origin") -> list[str]:
    args = _prefix(repo_root) + ["fetch", "--prune"]
    if remote:
        args.append(remote)
    return args


def build_git_pull_args(repo_root: str, remote: str = "", branch: str = "", *, no_edit: bool = True) -> list[str]:
    args = _prefix(repo_root) + ["pull"]
    if no_edit:
        args.append("--no-edit")
    if remote:
        args.append(remote)
    if branch:
        args.append(branch)
    return args


def build_git_push_args(repo_root: str, branch: str = "", *, remote: str = "origin", upstream: str = "") -> list[str]:
    args = _prefix(repo_root) + ["push"]
    if not upstream and branch:
        args.extend(["-u", remote, branch])
    elif remote and branch:
        args.extend([remote, branch])
    return args


def build_git_remote_url_args(repo_root: str, remote: str = "origin") -> list[str]:
    return _prefix(repo_root) + ["remote", "get-url", remote]


def build_git_add_args(repo_root: str, paths: list[str] | tuple[str, ...] | None = None) -> list[str]:
    return _prefix(repo_root) + ["add", "--", *(paths or ["."])]


def build_git_commit_args(repo_root: str, message: str) -> list[str]:
    return _prefix(repo_root) + ["commit", "-m", message]


def build_git_branches_args(repo_root: str) -> list[str]:
    return _prefix(repo_root) + ["branch", "-a", "-vv"]


def build_git_checkout_branch_args(repo_root: str, branch: str, *, remote_branches: set[str] | None = None) -> list[str]:
    name = str(branch).strip()
    remotes = remote_branches or set()
    if name.startswith("remotes/"):
        name = name[len("remotes/"):]
    if name in remotes or name.startswith("origin/") or name.startswith("upstream/"):
        return _prefix(repo_root) + ["checkout", "-t", name]
    return _prefix(repo_root) + ["checkout", name]


def build_git_create_branch_args(repo_root: str, branch: str, start_point: str = "") -> list[str]:
    args = _prefix(repo_root) + ["checkout", "-b", branch]
    if start_point:
        args.append(start_point)
    return args


def build_git_merge_args(repo_root: str, branch: str, *, no_edit: bool = True) -> list[str]:
    args = _prefix(repo_root) + ["merge"]
    if no_edit:
        args.append("--no-edit")
    args.append(branch)
    return args


def build_git_merge_abort_args(repo_root: str) -> list[str]:
    return _prefix(repo_root) + ["merge", "--abort"]


def build_git_merge_continue_args(repo_root: str) -> list[str]:
    return _prefix(repo_root) + ["merge", "--continue"]


def build_git_discard_tracked_args(repo_root: str, paths: list[str] | tuple[str, ...] | str) -> list[str]:
    selected = [paths] if isinstance(paths, str) else list(paths)
    return _prefix(repo_root) + ["checkout", "--", *selected]


def build_git_discard_all_tracked_args(repo_root: str) -> list[str]:
    return _prefix(repo_root) + ["reset", "--hard", "HEAD"]


def build_git_clean_untracked_args(repo_root: str) -> list[str]:
    return _prefix(repo_root) + ["clean", "-fd"]


def build_git_resolve_args(repo_root: str, paths: list[str] | tuple[str, ...] | str, mode: str = "ours") -> list[str]:
    selected = [paths] if isinstance(paths, str) else list(paths)
    choice = "theirs" if str(mode).strip().lower() in {"theirs", "remote", "their"} else "ours"
    return _prefix(repo_root) + ["checkout", f"--{choice}", "--", *selected]


def build_git_log_args(repo_root: str, path: str = "", *, limit: int = 100) -> list[str]:
    fmt = "%H%x09%an%x09%aI%x09%s"
    args = _prefix(repo_root) + ["log", f"-{max(1, int(limit))}", f"--pretty=format:{fmt}", "--date=iso-strict"]
    if path:
        args.extend(["--", path])
    return args


def build_git_show_stage_args(repo_root: str, path: str, stage: int = 2) -> list[str]:
    return _prefix(repo_root) + ["show", f":{int(stage)}:{path}"]


def _status_entry(path: str, repo_root: str, index: str, worktree: str, *, conflict: bool = False, untracked: bool = False, original: str = "", submodule: str = "") -> GitStatusEntry:
    clean_path = path.replace("\\", "/")
    return GitStatusEntry(path=clean_path, full_path=str(Path(repo_root) / Path(clean_path)), index_status=index, worktree_status=worktree, conflict=conflict, untracked=untracked, original_path=original, submodule=submodule)


def parse_git_status_porcelain_v2(output: str, repo_root: str) -> GitStatusSummary:
    summary = GitStatusSummary(repo_root=str(repo_root))
    raw = (output or "").replace("\x00", "\n")
    for line in raw.splitlines():
        if not line:
            continue
        if line.startswith("# "):
            key, _, value = line[2:].partition(" ")
            value = value.strip()
            if key == "branch.head":
                summary.branch = value
                summary.detached = value in {"(detached)", "HEAD"}
            elif key == "branch.upstream":
                summary.upstream = value
            elif key == "branch.ab":
                match = re.search(r"\+(-?\d+)\s+-(-?\d+)", value)
                if match:
                    summary.ahead = int(match.group(1))
                    summary.behind = int(match.group(2))
            continue
        prefix = line[:1]
        if prefix == "1":
            fields = line.split(" ", 8)
            if len(fields) >= 9:
                xy = fields[1]
                summary.entries.append(_status_entry(fields[8], repo_root, xy[0], xy[1], submodule=fields[2]))
        elif prefix == "2":
            fields = line.split(" ", 9)
            if len(fields) >= 10:
                xy = fields[1]
                paths = fields[9].split("\t", 1)
                summary.entries.append(_status_entry(paths[0], repo_root, xy[0], xy[1], original=paths[1] if len(paths) == 2 else "", submodule=fields[2]))
        elif prefix == "u":
            fields = line.split(" ", 10)
            if len(fields) >= 11:
                xy = fields[1]
                summary.entries.append(_status_entry(fields[10], repo_root, xy[0], xy[1], conflict=True, submodule=fields[2]))
        elif prefix == "?":
            summary.entries.append(_status_entry(line[2:], repo_root, " ", "?", untracked=True))
        elif prefix == "!":
            summary.entries.append(_status_entry(line[2:], repo_root, " ", "!"))

    metadata = Path(repo_root) / ".git"
    if metadata.is_file():
        try:
            git_dir = metadata.read_text(encoding="utf-8", errors="replace").strip().split(":", 1)[-1].strip()
            metadata = Path(repo_root) / git_dir
        except OSError:
            pass
    summary.merging = (metadata / "MERGE_HEAD").is_file()
    summary.rebasing = any((metadata / name).is_dir() for name in ("rebase-merge", "rebase-apply"))
    return summary


def parse_git_branches(output: str) -> list[GitBranchInfo]:
    branches: list[GitBranchInfo] = []
    for raw in (output or "").splitlines():
        line = raw.rstrip()
        if not line:
            continue
        current = line.startswith("*")
        text = line[1:].strip() if line[:1] in {"*", " "} else line.strip()
        if text.startswith("remotes/"):
            text = text[len("remotes/"):]
        parts = text.split(None, 1)
        if not parts:
            continue
        name = parts[0]
        if name == "HEAD" and len(parts) > 1 and parts[1].startswith("->"):
            continue
        if name == "HEAD" or name.endswith("->"):
            continue
        rest = parts[1] if len(parts) > 1 else ""
        commit = rest.split(None, 1)[0] if rest else ""
        subject = rest.split(None, 1)[1] if " " in rest else ""
        upstream = ""
        match = re.search(r"\[([^\]]+)", rest)
        if match:
            upstream = match.group(1).split(":", 1)[0]
        branches.append(GitBranchInfo(name=name, is_current=current, is_remote=name.startswith(("origin/", "upstream/", "refs/")), upstream=upstream, commit=commit, subject=subject))
    return branches


def _format_log_date(value: str) -> str:
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BEIJING_TIME).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value.strip()


def parse_git_log(output: str) -> list[GitLogEntry]:
    entries: list[GitLogEntry] = []
    for line in (output or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 3)
        if len(parts) < 4:
            parts = re.split(r"\s+", line.strip(), 3)
        if len(parts) < 4:
            continue
        entries.append(GitLogEntry(parts[0], parts[1], _format_log_date(parts[2]), parts[3]))
    return entries