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
from collections.abc import Iterable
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

# Unicode's Default_Ignorable_Code_Point ranges, plus the blank braille pattern.
# `str.isprintable` accepts some of these although they normally show nothing.
INVISIBLE = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
    r"\u202a-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8"
    r"\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


class _Git:
    """Run read-only Git commands against one shared deadline."""

    def __init__(self) -> None:
        self.deadline = time.monotonic() + TIME_LIMIT_SECONDS

    def __call__(self, root: Path, *args: str, stdin: Iterable[str] = ()) -> bytes:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("git", TIME_LIMIT_SECONDS)
        command = git_command(root, safe_root=_git_top_candidate(root))
        return subprocess.run(
            [*command, "--literal-pathspecs", "-c", "core.quotePath=false",
             "-c", "log.diffMerges=separate", *args],
            input="".join(f"{line}\n" for line in stdin).encode("utf-8", "surrogateescape"),
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=git_environment(), timeout=remaining,
        ).stdout


def _rows(raw: bytes) -> list[str]:
    """Split Git output on newlines only.

    Branch names may hold characters that `str.splitlines` also splits on, or
    bytes that are not UTF-8. Neither may hide the other branches.
    """
    return raw.decode("utf-8", "surrogateescape").split("\n")


def _visible(text: str) -> str:
    """Show invisible and text-reversing characters, which Git allows, as `?`.

    Git forbids `?` in branch names, so a replaced character stays noticeable.
    Visible look-alikes, such as Cyrillic letters, are not detected.
    """
    return "".join("?" if INVISIBLE.match(character) or not character.isprintable()
                   else character for character in text)


def _lines(raw: bytes) -> frozenset[str]:
    text = raw.decode("utf-8", errors="replace")
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


def _read_objects(git: _Git, root: Path, names: list[str]) -> dict[str, tuple[list[bytes], bytes]]:
    """Return ([object ID, type, size], content) for each named object that exists."""
    output = git(root, "cat-file", "--batch", stdin=names)
    found = {}
    offset = 0
    for name in names:
        start = output.index(b"\n", offset) + 1
        header = output[offset:start].split()
        offset = start
        if header[-1] != b"missing":
            offset += int(header[-1]) + 1
            found[name] = (header, output[start:offset - 1])
    return found


def _list_notes(git: _Git, root: Path, sessions: str,
                revisions: list[str]) -> dict[str, dict[str, str]]:
    """Return {note path: blob ID} at each revision, from its sessions folder."""
    names = {f"{revision}:./{sessions}": revision for revision in revisions}
    result: dict[str, dict[str, str]] = {revision: {} for revision in revisions}
    for name, (header, tree) in _read_objects(git, root, list(names)).items():
        # Tree entries are `<mode> <name>\0<binary object ID>`.
        if header[1] != b"tree":
            continue
        width = len(header[0]) // 2
        offset = 0
        while offset < len(tree):
            end = tree.index(b"\0", offset)
            mode, _, entry = tree[offset:end].partition(b" ")
            offset = end + 1 + width
            note = entry.decode("utf-8", errors="replace")
            if mode.startswith(b"100") and NOTE_NAME.fullmatch(note):
                result[names[name]][f"{sessions}/{note}"] = tree[end + 1:offset].hex()
    return result


def _readable(git: _Git, root: Path, blobs: list[str]) -> list[str]:
    """Drop blobs that are too large to compare or missing from the object store."""
    sizes = _rows(git(root, "cat-file", "--batch-check=%(objectname) %(objectsize)", stdin=blobs))
    result = []
    for blob, row in zip(blobs, sizes):
        size = row.rpartition(" ")[2]  # `missing` for an absent object
        if size.isdecimal() and int(size) <= MAX_NOTE_BYTES:
            result.append(blob)
    return result


def _worktrees(git: _Git, root: Path) -> list[tuple[Path, str, str | None]]:
    """Return (path, commit, branch ref or None) for each checked-out worktree."""
    result = []
    listing = "\n".join(_rows(git(root, "worktree", "list", "--porcelain")))
    for block in listing.split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.split("\n"))
        if "HEAD" in fields and "prunable" not in fields:
            result.append((Path(fields["worktree"]), fields["HEAD"], fields.get("branch")))
    return result


def _find(root: Path, sessions: str) -> list[tuple[str, str]]:
    git = _Git()
    prefix = git(root, "rev-parse", "--show-prefix").decode("utf-8").rstrip("\n")
    refs = [ref for ref in _rows(git(root, "for-each-ref", "--format=%(refname)",
                                     "refs/heads", "refs/remotes")) if ref]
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

    # One walk finds every version of a note that unmerged commits wrote. Which
    # branch still holds a version is read from the tips below, because a commit
    # shared by several branches is listed only once.
    tips = [*refs, *detached]
    log = git(root, "log", "--stdin", "--no-show-signature", "--no-renames", "--relative",
              "-m", "--raw", "--no-abbrev", "--format=", "--", sessions,
              stdin=[*tips, *(f"^{base}" for base in merged)])
    written: set[tuple[str, str]] = set()
    for line in _rows(log):
        change, _, path = line.partition("\t")
        if is_note(path):
            written.add((path, change.split(" ")[3]))
    if not candidates and not written:
        return []

    paths = {path for path, _, _ in candidates} | {path for path, _ in written}
    notes = _list_notes(git, root, sessions, list(dict.fromkeys([*merged, *tips])))
    landed = {path: {notes[base][path] for base in merged if path in notes[base]}
              for path in paths}
    held = [(path, tip, blob) for tip in tips for path, blob in notes[tip].items()
            if (path, blob) in written]
    wanted = sorted({blob for _, _, blob in held}.union(*landed.values()))
    contents = {blob: _lines(raw) for blob, (_, raw) in
                _read_objects(git, root, _readable(git, root, wanted)).items()}
    for path, tip, blob in held:
        for kind in ("refs/heads/", "refs/remotes/"):
            if tip.startswith(kind):
                where = f"branch {tip.removeprefix(kind)}"
                break
        else:
            where = f"detached commit {tip[:12]}"
        if blob in contents:
            candidates.append((path, where, contents[blob]))

    # Session files only grow, so a note whose every line is already in a merged
    # copy has landed, even by squash merge. The same rule folds a branch, its
    # remote copy and branches stacked on it into the fullest version.
    kept: dict[str, list[frozenset[str]]] = {
        path: [contents[blob] for blob in blobs]
        # A merged copy that cannot be compared could hold anything, so say nothing.
        for path, blobs in landed.items() if blobs <= contents.keys()
    }
    unmerged = []
    for path, where, lines in sorted(candidates, key=lambda item: -len(item[2])):
        if path in kept and not any(lines <= other for other in kept[path]):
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
    return f"Unmerged handoff {label}: {_visible(named)}{more}. Review before relying on the latest session here."
