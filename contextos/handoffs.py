"""Read-only check for handoff notes that never reached this checkout.

Sessions in separate worktrees each write their own dated session file, so an
unmerged note is invisible to the next session. This names such notes. It is
advisory: it never writes, fetches or raises, and an unavailable or slow Git
yields no warning rather than a failed session start.
"""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

from .primitives import SnapshotError, _git_top_candidate, git_command, git_environment

TIME_LIMIT_SECONDS = 3.0
MAX_NOTE_BYTES = 1024 * 1024
MAX_NAMED = 3
NOTE_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.md")
DEFAULT_BRANCHES = (
    "refs/heads/main", "refs/heads/master", "refs/remotes/origin/HEAD",
    "refs/remotes/origin/main", "refs/remotes/origin/master",
)


class _Git:
    """Run read-only Git commands against one shared deadline."""

    def __init__(self) -> None:
        self.deadline = time.monotonic() + TIME_LIMIT_SECONDS

    def __call__(self, root: Path, *args: str, stdin: bytes = b"") -> bytes:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("git", TIME_LIMIT_SECONDS)
        command = git_command(root, safe_root=_git_top_candidate(root))
        return subprocess.run(
            [*command, "--literal-pathspecs", "-c", "core.quotePath=false", *args],
            input=stdin, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=git_environment(), timeout=remaining,
        ).stdout


def _lines(raw: bytes) -> frozenset[str]:
    text = raw.decode("utf-8", errors="replace")
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


def _read_objects(git: _Git, root: Path, names: list[str]) -> dict[str, frozenset[str]]:
    """Return the text lines of each `revision:./path` that exists."""
    output = git(root, "cat-file", "--batch",
                 stdin="".join(f"{name}\n" for name in names).encode("utf-8"))
    found = {}
    offset = 0
    for name in names:
        end = output.index(b"\n", offset)
        header = output[offset:end].split(b" ")
        offset = end + 1
        if header[-1] == b"missing":
            continue
        size = int(header[-1])
        if header[-2] == b"blob" and size <= MAX_NOTE_BYTES:
            found[name] = _lines(output[offset:offset + size])
        offset += size + 1
    return found


def _worktrees(git: _Git, root: Path) -> list[tuple[Path, str, str | None]]:
    """Return (path, commit, branch ref or None) for each checked-out worktree."""
    result = []
    for block in git(root, "worktree", "list", "--porcelain").decode("utf-8").split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.splitlines())
        if "HEAD" in fields and "prunable" not in fields:
            result.append((Path(fields["worktree"]), fields["HEAD"], fields.get("branch")))
    return result


def _find(root: Path, sessions: str) -> list[tuple[str, str]]:
    git = _Git()
    prefix = git(root, "rev-parse", "--show-prefix").decode("utf-8").rstrip("\n")
    refs = git(root, "for-each-ref", "--format=%(refname)",
               "refs/heads", "refs/remotes").decode("utf-8").splitlines()
    merged = ["HEAD", *(ref for ref in DEFAULT_BRANCHES if ref in refs)]
    worktrees = _worktrees(git, root)
    detached = [commit for _, commit, branch in worktrees if branch is None]

    def is_note(path: str) -> bool:
        parent, _, name = path.rpartition("/")
        return parent == sessions and NOTE_NAME.fullmatch(name) is not None

    # (note path, where it is, its lines), local work before remote branches.
    candidates: list[tuple[str, str, frozenset[str]]] = []
    for tree, commit, branch in worktrees:
        folder = tree / prefix
        try:
            if folder.samefile(root):
                continue
            status = git(folder, "status", "--porcelain=v1", "-z", "--no-renames",
                         "--untracked-files=all", "--", sessions)
            where = (f"branch {branch.removeprefix('refs/heads/')}" if branch
                     else f"detached commit {commit[:12]}")
            for record in status.decode("utf-8").split("\0"):
                path = record[3:].removeprefix(prefix)
                note = folder / path
                if (is_note(path) and note.is_file() and not note.is_symlink()
                        and note.stat().st_size <= MAX_NOTE_BYTES):
                    candidates.append((path, f"{where}, uncommitted", _lines(note.read_bytes())))
        except (OSError, SnapshotError, UnicodeError, subprocess.CalledProcessError):
            continue  # One unreadable worktree must not hide the others.

    # Full ref names on stdin come back verbatim as %S, the ref each commit was
    # found from, so one history walk replaces a comparison per branch.
    revisions = [*refs, *detached, *(f"^{base}" for base in merged)]
    log = git(root, "log", "--stdin", "--no-show-signature", "--no-renames", "--relative",
              "--name-only", "--format=commit %S", "--", sessions,
              stdin="".join(f"{item}\n" for item in revisions).encode("utf-8")).decode("utf-8")
    source = ""
    committed: dict[tuple[str, str], None] = {}
    for line in log.splitlines():
        if line.startswith("commit "):
            source = line.removeprefix("commit ")
        elif is_note(line):
            committed[(source, line)] = None
    if not candidates and not committed:
        return []

    paths = sorted({path for path, _, _ in candidates} | {path for _, path in committed})
    objects = _read_objects(git, root, [
        f"{revision}:./{path}" for revision, path in
        [*committed, *((base, path) for base in merged for path in paths)]
    ])
    for revision, path in committed:
        lines = objects.get(f"{revision}:./{path}")
        if lines is not None:
            for kind in ("refs/heads/", "refs/remotes/"):
                if revision.startswith(kind):
                    where = f"branch {revision.removeprefix(kind)}"
                    break
            else:
                where = f"detached commit {revision[:12]}"
            candidates.append((path, where, lines))

    # Session files only grow, so a note whose every line is already in a merged
    # copy has landed, even by squash merge. The same rule folds a branch, its
    # remote copy and branches stacked on it into the fullest version.
    kept: dict[str, list[frozenset[str]]] = {
        path: [objects[name] for base in merged if (name := f"{base}:./{path}") in objects]
        for path in paths
    }
    unmerged = []
    for path, where, lines in sorted(candidates, key=lambda item: -len(item[2])):
        if not any(lines <= other for other in kept[path]):
            kept[path].append(lines)
            unmerged.append((path, where))
    return sorted(unmerged, key=lambda item: item[0], reverse=True)


def unmerged_handoff_warning(root: Path, sessions_dir: Path) -> str | None:
    """Return one line naming unmerged handoff notes, or None."""
    try:
        root = root.resolve()
        unmerged = _find(root, sessions_dir.resolve().relative_to(root).as_posix())
    except (OSError, ValueError, SnapshotError, subprocess.SubprocessError):
        return None
    if not unmerged:
        return None
    named = "; ".join(f"{path} ({where})" for path, where in unmerged[:MAX_NAMED])
    more = f"; and {len(unmerged) - MAX_NAMED} more" if len(unmerged) > MAX_NAMED else ""
    label = "note" if len(unmerged) == 1 else "notes"
    return f"Unmerged handoff {label}: {named}{more}. Review before relying on the latest session here."
