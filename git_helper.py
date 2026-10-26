"""
Git integration helper.
Provides the same public interface as svn_helper so server.py can dispatch
between the two via a common set of function names.

First-phase scope: read-only comparison features only (no merge / update).
"""
import subprocess
import os
import re
from typing import Optional

import vcs_common

# ── VCS interface constants ──────────────────────────────────────────────────
BASE_LABEL = "Git HEAD"

_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")


def parse_revision(rev) -> str:
    """Validate and return a Git revision (hex SHA).

    Raises ValueError for anything that is not a 4-40 hex-char string,
    which prevents command-injection via crafted revision parameters.
    """
    s = str(rev).strip()
    if not _SHA_RE.match(s):
        raise ValueError(f"Invalid Git revision: {s!r}")
    return s


def revision_label(entry: dict) -> str:
    """Human-readable label for a log entry (first 7 chars of SHA)."""
    rev = entry.get("revision", "?")
    return rev[:7] if len(rev) > 7 else rev


# ── Git detection ────────────────────────────────────────────────────────────

_git_path: Optional[str] = None
_git_checked = False
_git_announced = False

# Prevent git from prompting for credentials or locking the index during
# background polling (file-mtime / modified-classify every few seconds).
_GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}


def _find_git() -> Optional[str]:
    global _git_path, _git_checked
    if _git_checked:
        return _git_path
    _git_checked = True
    try:
        r = subprocess.run(
            ["git", "--version"],
            capture_output=True, timeout=5,
            env=_GIT_ENV, **vcs_common.hidden_kwargs(),
        )
        if r.returncode == 0:
            _git_path = "git"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return _git_path


def is_available() -> bool:
    global _git_announced
    git = _find_git()
    if git and not _git_announced:
        print(f"[Git] Using: {git}", flush=True)
        _git_announced = True
    return git is not None


def get_version() -> Optional[str]:
    """Get git version string (e.g. '2.49.0')."""
    git = _find_git()
    if not git:
        return None
    try:
        r = subprocess.run(
            [git, "--version"],
            capture_output=True, timeout=5,
            env=_GIT_ENV, **vcs_common.hidden_kwargs(),
        )
        if r.returncode == 0:
            text = vcs_common.decode_output(r.stdout).strip()
            # "git version 2.49.0.windows.1" -> "2.49.0"
            parts = text.split()
            for p in parts:
                if p and p[0].isdigit():
                    return p.split(".windows")[0]
            return text
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


# ── Low-level runners ────────────────────────────────────────────────────────

def _run(*args, cwd=None, timeout=30) -> tuple:
    """Run git command, return (returncode, stdout_str, stderr_str)."""
    git = _find_git()
    if not git:
        return (-1, "", "git not found")
    cmd = [git] + list(args)
    try:
        r = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            cwd=cwd, env=_GIT_ENV, **vcs_common.hidden_kwargs(),
        )
        stdout = vcs_common.decode_output(r.stdout)
        stderr = vcs_common.decode_output(r.stderr)
        return (r.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        return (-1, "", "timeout")
    except Exception as e:
        return (-1, "", str(e))


def _run_raw(*args, cwd=None, timeout=30) -> tuple:
    """Run git command, return (returncode, stdout_bytes, stderr_str)."""
    git = _find_git()
    if not git:
        return (-1, b"", "git not found")
    cmd = [git] + list(args)
    try:
        r = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            cwd=cwd, env=_GIT_ENV, **vcs_common.hidden_kwargs(),
        )
        stderr = vcs_common.decode_output(r.stderr)
        return (r.returncode, r.stdout, stderr)
    except subprocess.TimeoutExpired:
        return (-1, b"", "timeout")
    except Exception as e:
        return (-1, b"", str(e))


# ── Repository info ──────────────────────────────────────────────────────────

def get_repo_info(path: str) -> Optional[dict]:
    """Detect whether *path* is inside a git repository.

    Returns {"toplevel": ..., "prefix": ...} or None.
    *prefix* is the path of *path* relative to the repo root, ending with '/'
    for subdirectories or '' for the root itself.
    """
    rc, out, err = _run("rev-parse", "--show-toplevel", "--show-prefix", cwd=path)
    if rc != 0:
        return None
    lines = out.strip().splitlines()
    if len(lines) < 1:
        return None
    toplevel = lines[0].strip()
    prefix = lines[1].strip() if len(lines) > 1 else ""
    return {"toplevel": toplevel, "prefix": prefix}


def _has_commits(cwd: str) -> bool:
    """Check whether the repository has at least one commit."""
    rc, _, _ = _run("rev-parse", "HEAD", cwd=cwd)
    return rc == 0


# ── Modified files ───────────────────────────────────────────────────────────

_STATUS_MAP = {
    "M": "modified",
    "A": "added",
    "D": "deleted",
    "R": "modified",
    "C": "modified",
    "T": "modified",
    "??": "added",
}


def get_modified_files(working_dir: str,
                       extensions: tuple = (".xml", ".xlsx", ".xls")) -> list:
    """Get list of files with uncommitted changes (staged + unstaged + untracked).

    Only files below *working_dir* are reported. ``name`` is relative to
    *working_dir* and ``path`` is rooted at it, also when *working_dir* is just
    a subdirectory of the repository.
    """
    info = get_repo_info(working_dir)
    if info is None or not _has_commits(working_dir):
        return []
    rc, out, err = _run(
        "status", "--porcelain=v1", "-z", "--no-renames",
        "--untracked-files=all", "--", ".",
        cwd=working_dir, timeout=60,
    )
    if rc != 0:
        return []
    return _parse_status_z(out, working_dir, extensions, info["prefix"])


def _workspace_relative(fpath: str, prefix: str) -> Optional[str]:
    """Convert a repo-root-relative path into one relative to the workspace.

    ``git status --porcelain`` always prints paths relative to the repository
    root, whatever directory it runs in. When the workspace is a subdirectory
    of the repository, *prefix* (e.g. ``"config/xml/"``) has to be stripped,
    otherwise joining the result onto the workspace path doubles the
    directories. Returns None for paths outside the workspace.
    """
    if not prefix:
        return fpath
    # The prefix follows the case the workspace path was opened with, the
    # index paths the case stored in the repository: compare case-insensitively
    # (they only differ on case-insensitive filesystems).
    if fpath[:len(prefix)].lower() != prefix.lower():
        return None
    return fpath[len(prefix):]


def _iter_status_z(raw: str, prefix: str):
    """Yield ``(XY, workspace-relative path)`` for each ``status -z`` entry."""
    for entry in raw.split("\0"):
        if len(entry) < 4:
            continue
        rel = _workspace_relative(entry[3:], prefix)
        if rel:
            yield entry[:2], rel


def _parse_status_z(raw: str, working_dir: str,
                     extensions: tuple, prefix: str = "") -> list:
    """Parse NUL-delimited ``git status -z`` output.

    *prefix* is the workspace's position inside the repository (see
    ``get_repo_info``); leave it empty when *working_dir* is the repo root.
    """
    result = []
    for xy, rel in _iter_status_z(raw, prefix):
        if not any(rel.lower().endswith(e) for e in extensions):
            continue

        # Determine effective status
        if xy == "??":
            status = "added"
        elif "U" in xy or xy in ("AA", "DD"):
            status = "conflicted"
        elif "D" in xy:
            status = "deleted"
        elif "A" in xy:
            status = "added"
        else:
            status = "modified"

        result.append({
            "path": os.path.join(working_dir, rel.replace("/", os.sep)),
            "status": status,
            "name": rel.replace("\\", "/"),
        })
    return result


# ── Conflicted files ─────────────────────────────────────────────────────────

def get_conflicted_files(working_dir: str) -> list:
    """List paths (below *working_dir*) currently in a merge/rebase conflict state."""
    info = get_repo_info(working_dir)
    if info is None or not _has_commits(working_dir):
        return []
    rc, out, _ = _run(
        "status", "--porcelain=v1", "-z", "--no-renames",
        "--untracked-files=no", "--", ".",
        cwd=working_dir, timeout=60,
    )
    if rc != 0:
        return []
    return [
        os.path.join(working_dir, rel.replace("/", os.sep))
        for xy, rel in _iter_status_z(out, info["prefix"])
        if "U" in xy or xy in ("AA", "DD")
    ]


# ── File content at revision ─────────────────────────────────────────────────

def get_base_content_raw(filepath: str) -> Optional[bytes]:
    """Get file content at HEAD as raw bytes."""
    return get_file_at_revision_raw(filepath, "HEAD")


def get_base_content(filepath: str) -> Optional[str]:
    """Get file content at HEAD as text."""
    raw = get_base_content_raw(filepath)
    if raw is None:
        return None
    return vcs_common.decode_output(raw)


def get_file_at_revision_raw(filepath: str, revision) -> Optional[bytes]:
    """Get file content at a specific Git revision as raw bytes.

    *revision* must be a valid hex SHA or the literal string 'HEAD'.
    """
    if str(revision).upper() == "HEAD":
        revision = "HEAD"
    else:
        revision = parse_revision(revision)

    abs_file = os.path.abspath(filepath)
    # The directory may no longer exist in the working tree (deleted file /
    # folder); run git from the closest existing ancestor instead.
    cwd = os.path.dirname(abs_file)
    while not os.path.isdir(cwd):
        parent = os.path.dirname(cwd)
        if parent == cwd:  # reached the root of a missing drive / share
            return None
        cwd = parent

    # "<rev>:./<path>" is resolved by git relative to its current directory, so
    # there is no need to know the repository root or to compare path strings
    # (which breaks on 8.3 short names, symlinks and drive-letter case).
    rel = os.path.relpath(abs_file, cwd).replace("\\", "/")
    rc, out, _ = _run_raw("cat-file", "blob", f"{revision}:./{rel}",
                          cwd=cwd, timeout=60)
    return out if rc == 0 else None


def get_file_at_revision(filepath: str, revision) -> Optional[str]:
    """Get file content at a specific Git revision as text."""
    raw = get_file_at_revision_raw(filepath, revision)
    if raw is None:
        return None
    return vcs_common.decode_output(raw)


# ── Log ──────────────────────────────────────────────────────────────────────

_LOG_FORMAT = "%H\x1f%an\x1f%aI\x1f%s"


def get_log(path: str, limit: int = 20) -> list:
    """Get git log entries for a file."""
    cwd = os.path.dirname(os.path.abspath(path)) or "."
    if not os.path.isdir(cwd):
        cwd = "."
    if not _has_commits(cwd):
        return []
    rc, out, _ = _run(
        "log", f"-n{limit}", f"--format={_LOG_FORMAT}",
        "--", os.path.basename(path),
        cwd=cwd, timeout=60,
    )
    if rc != 0:
        return []
    return _parse_log_output(out)


def get_dir_log(path: str, limit: int = 50) -> list:
    """Get git log for a directory."""
    if not os.path.isdir(path):
        return []
    if not _has_commits(path):
        return []
    rc, out, _ = _run(
        "log", f"-n{limit}", f"--format={_LOG_FORMAT}",
        "--", ".",
        cwd=path, timeout=120,
    )
    if rc != 0:
        return []
    return _parse_log_output(out)


def _parse_log_output(raw: str) -> list:
    entries = []
    for line in raw.splitlines():
        parts = line.split("\x1f", 3)
        if len(parts) < 4:
            continue
        sha, author, date_str, message = parts
        entries.append({
            "revision": sha.strip(),
            "author": author.strip(),
            "date": date_str.strip(),
            "message": message.strip(),
            "label": sha.strip()[:7],
        })
    return entries


# ── Changed files between revisions ─────────────────────────────────────────

def get_changed_files_between_revisions(
        path: str, rev_old, rev_new,
        extensions: tuple = (".xml", ".xlsx", ".xls")) -> list:
    """Get list of files changed between two Git revisions."""
    rev_old = parse_revision(rev_old)
    rev_new = parse_revision(rev_new)
    if not os.path.isdir(path):
        return []
    rc, out, _ = _run(
        "diff", "--name-status", "-z", "--no-renames",
        "--relative", rev_old, rev_new, "--", ".",
        cwd=path, timeout=120,
    )
    if rc != 0:
        return []
    return _parse_diff_name_status_z(out, path, extensions)


def _parse_diff_name_status_z(raw: str, base_path: str,
                                extensions: tuple) -> list:
    """Parse NUL-delimited ``git diff --name-status -z`` output.

    Format: status<NUL>filename<NUL>status<NUL>filename<NUL>...
    """
    result = []
    parts = raw.split("\0")
    i = 0
    while i < len(parts) - 1:
        status_char = parts[i].strip()
        fname = parts[i + 1].strip()
        i += 2
        if not status_char or not fname:
            continue
        if not any(fname.lower().endswith(e) for e in extensions):
            continue
        status = {"M": "modified", "A": "added", "D": "deleted"}.get(
            status_char[0], "modified")
        result.append({
            "path": os.path.join(base_path, fname.replace("/", os.sep)),
            "name": fname.replace("\\", "/"),
            "status": status,
        })
    return result


# ── SVN-compatible stubs (not supported in git mode phase 1) ─────────────────

def get_svn_info(path: str) -> Optional[dict]:
    """Not applicable for git; returns None."""
    return None


def get_remote_head_revision(url: str) -> Optional[int]:
    """Not supported in git mode phase 1."""
    return None


def get_remote_update_status(path: str, extensions=None):
    """Not supported in git mode phase 1."""
    return None


def get_remote_changed_files(path: str, extensions=None) -> list:
    """Not supported in git mode phase 1."""
    return []


def get_conflict_info(filepath: str) -> Optional[dict]:
    """Not supported in git mode phase 1."""
    return None


def smart_update(path, skip_files, theirs_files, mine_files, semantic_files=None):
    """Not supported in git mode phase 1."""
    return {"errors": ["Git mode does not support smart_update"]}
