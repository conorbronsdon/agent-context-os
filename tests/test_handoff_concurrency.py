"""What two sessions that start from the same state leave for the next one.

Both sessions start from the same committed workspace. The first class shares
one checkout, where the kernel protects the write. The second gives each
session its own branch and worktree, where neither apply can see the other
write, so the next session must be warned about the unmerged note (#259).
The applies run one after the other; the lock that refuses overlapping applies
is tested in test_contextos_kernel.py.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from contextos import handoffs
from contextos.continuity import briefing_report, render_briefing
from contextos.kernel import (
    ContextOSError, apply_proposal, create_proposal, hook_report, start_report,
)


ROOT = Path(__file__).resolve().parents[1]
SESSION = "sessions/2026-08-23.md"
A_TIME = datetime.fromisoformat("2026-08-23T14:30:00-07:00")
B_TIME = datetime.fromisoformat("2026-08-23T14:31:00-07:00")
NEXT = datetime.fromisoformat("2026-08-24T09:00:00-07:00")


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Example", "-c", "user.email=example@example.com",
         "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args],
        cwd=root, text=True, encoding="utf-8", capture_output=True, check=check,
    )


class TwoWriterCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "main"
        (self.root / "state").mkdir(parents=True)
        (self.root / "sessions").mkdir()
        for name in ("runtimes", "components"):
            shutil.copytree(ROOT / name, self.root / name)
        for name in ("AGENTS.md", "ROUTING.md", "TODO.md"):
            (self.root / name).write_text(f"# {name}\n", encoding="utf-8")
        (self.root / "state/decisions.md").write_text(
            "# Decisions\n\n| Date | Decision | Rationale | Rejected |\n|---|---|---|---|\n",
            encoding="utf-8")
        (self.root / "state/current.md").write_text(
            "# Current State\n\n**Last Updated:** 2026-08-22\n\n- Shared start\n", encoding="utf-8")
        (self.root / ".gitignore").write_text(".context-os/\n", encoding="utf-8")
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "start")

    @staticmethod
    def propose(root: Path, who: str, now: datetime):
        return create_proposal(root, "end", {
            "what_happened": [f"{who} finished"],
            "next_time": [f"{who} resumes here"],
            "current_markdown": (
                f"# Current State\n\n**Last Updated:** 2026-08-22\n\n- Priority from {who}\n"),
        }, now)

    @staticmethod
    def apply(root: Path, proposed) -> None:
        path, document = proposed
        apply_proposal(root, path, document["proposal_digest"], "codex")


class SharedCheckoutTest(TwoWriterCase):
    def test_second_handoff_from_the_same_base_is_refused_then_kept(self) -> None:
        first = self.propose(self.root, "Session A", A_TIME)
        second = self.propose(self.root, "Session B", B_TIME)
        self.apply(self.root, first)
        saved = (self.root / SESSION).read_bytes()
        with self.assertRaisesRegex(ContextOSError, "refusing stale proposal; file changed"):
            self.apply(self.root, second)
        self.assertEqual(saved, (self.root / SESSION).read_bytes())
        self.assertTrue(second[0].is_file())

        self.apply(self.root, self.propose(self.root, "Session B", B_TIME))
        handoff = (self.root / SESSION).read_text(encoding="utf-8")
        self.assertIn("Session A resumes here", handoff)
        self.assertIn("Session B resumes here", handoff)


class SeparateWorktreeTest(TwoWriterCase):
    def setUp(self) -> None:
        super().setUp()
        self.trees = {}
        for who, now in (("A", A_TIME), ("B", B_TIME)):
            tree = self.base / who
            git(self.root, "worktree", "add", "-q", "-b", f"session-{who}", str(tree))
            self.apply(tree, self.propose(tree, f"Session {who}", now))
            git(tree, "add", "-A")
            git(tree, "commit", "-qm", f"handoff {who}")
            self.trees[who] = tree

    def test_unmerged_fork_warns_the_next_session(self) -> None:
        self.assertEqual("", git(self.root, "remote").stdout)
        for who, other in (("A", "B"), ("B", "A")):
            with self.subTest(branch=who):
                report = briefing_report(self.trees[who], NEXT)
                self.assertIn(f"Session {who} resumes here", json.dumps(report))
                self.assertEqual(
                    f"Unmerged handoff note: {SESSION} (branch session-{other}). "
                    "Review before relying on the latest session here.",
                    report["handoff_warning"])
                self.assertIn(report["handoff_warning"], render_briefing(report))
                findings = hook_report(self.trees[who], "session-start", {}, today=NEXT.date())
                self.assertIn({"severity": "warning", "message": report["handoff_warning"]},
                              findings["findings"])

    def test_merging_the_fork_conflicts_instead_of_dropping_a_handoff(self) -> None:
        tree = self.trees["A"]
        merged = git(tree, "merge", "session-B", check=False)
        self.assertEqual(1, merged.returncode, merged.stdout + merged.stderr)
        unmerged = git(tree, "diff", "--name-only", "--diff-filter=U").stdout.split()
        self.assertEqual([SESSION, "state/current.md"], sorted(unmerged))
        for text in ((tree / SESSION).read_text(encoding="utf-8"),
                     json.dumps(briefing_report(tree, NEXT))):
            self.assertIn("<<<<<<<", text)
            self.assertIn("Session A resumes here", text)
            self.assertIn("Session B resumes here", text)


class HandoffWarningTest(TwoWriterCase):
    """Session B leaves a note on its own branch; `self.root` is the next session."""

    def setUp(self) -> None:
        super().setUp()
        self.tree = self.base / "B"
        git(self.root, "worktree", "add", "-q", "-b", "session-B", str(self.tree))
        self.apply(self.tree, self.propose(self.tree, "Session B", B_TIME))

    def commit(self) -> None:
        git(self.tree, "add", "-A")
        git(self.tree, "commit", "-qm", "handoff B")

    def warning(self, root: Path | None = None) -> str | None:
        return start_report(root or self.root, NEXT)["handoff_warning"]

    def test_merged_note_is_quiet(self) -> None:
        self.commit()
        self.assertIsNotNone(self.warning())
        git(self.root, "merge", "-q", "--no-ff", "-m", "merge", "session-B")
        self.assertIsNone(self.warning())
        self.assertNotIn("Unmerged", json.dumps(
            hook_report(self.root, "session-start", {}, today=NEXT.date())))

    def test_squash_merged_note_is_quiet_even_after_main_adds_to_it(self) -> None:
        self.commit()
        git(self.root, "merge", "-q", "--squash", "session-B")
        git(self.root, "commit", "-qm", "squash")
        self.assertIsNone(self.warning())
        self.apply(self.root, self.propose(self.root, "Session C", NEXT.replace(day=23)))
        git(self.root, "commit", "-qam", "later session")
        self.assertIsNone(self.warning())

    def test_note_merged_to_main_is_quiet_on_an_older_branch(self) -> None:
        self.commit()
        older = self.base / "older"
        git(self.root, "worktree", "add", "-q", "-b", "older", str(older))
        self.assertIsNotNone(self.warning(older))
        git(self.root, "merge", "-q", "session-B")
        self.assertIsNone(self.warning(older))

    def test_uncommitted_note_in_another_worktree_warns(self) -> None:
        self.assertIn(f"{SESSION} (branch session-B, uncommitted)", self.warning())
        # Its own session already reads it.
        self.assertIsNone(self.warning(self.tree))

    def test_detached_worktree_note_warns(self) -> None:
        git(self.tree, "checkout", "-q", "--detach")
        self.commit()
        self.assertIn(f"{SESSION} (detached commit ", self.warning())

    def test_branch_without_a_note_is_quiet(self) -> None:
        shutil.rmtree(self.tree / "sessions")
        git(self.tree, "checkout", "-q", "--", "state")
        (self.tree / "notes.md").write_text("unrelated\n", encoding="utf-8")
        self.commit()
        self.assertIsNone(self.warning())

    def test_fetched_remote_branch_warns_and_its_copies_count_once(self) -> None:
        self.commit()
        # A branch where `sessions` is not a folder must not hide the others.
        git(self.root, "checkout", "-q", "-b", "odd")
        (self.root / "sessions").rmdir()
        (self.root / "sessions").write_text("a file\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "odd")
        git(self.root, "checkout", "-q", "main")
        clone = self.base / "clone"
        git(self.base, "clone", "-q", str(self.root), str(clone))
        self.assertIn(f"{SESSION} (branch origin/session-B)", self.warning(clone))
        git(clone, "branch", "-q", "session-B", "origin/session-B")
        git(clone, "branch", "-q", "stacked", "origin/session-B")
        self.assertEqual(1, self.warning(clone).count(SESSION))

    def test_workspace_below_the_repository_top_level(self) -> None:
        outer = self.base / "outer"
        shutil.copytree(self.root, outer / "context", ignore=shutil.ignore_patterns(".git"))
        git(outer, "init", "-q", "-b", "main")
        git(outer, "add", "-A")
        git(outer, "commit", "-qm", "start")
        tree = self.base / "outer-B"
        git(outer, "worktree", "add", "-q", "-b", "nested", str(tree))
        (tree / "context/sessions").mkdir(exist_ok=True)
        (tree / "context" / SESSION).write_text("nested note\n", encoding="utf-8")
        self.assertIn(f"{SESSION} (branch nested, uncommitted)", self.warning(outer / "context"))
        git(tree, "add", "-A")
        git(tree, "commit", "-qm", "note")
        self.assertIn(f"{SESSION} (branch nested)", self.warning(outer / "context"))

    def test_many_notes_stay_on_one_bounded_line(self) -> None:
        for day in range(10, 15):
            (self.tree / f"sessions/2026-08-{day}.md").write_text(f"note {day}\n", encoding="utf-8")
        self.commit()
        warning = self.warning()
        self.assertNotIn("\n", warning)
        self.assertEqual(3, warning.count("(branch session-B)"))
        self.assertIn("; and 3 more", warning)

    def test_unavailable_or_slow_git_never_fails_the_session(self) -> None:
        self.commit()
        with mock.patch.dict(os.environ, {"PATH": str(self.base / "empty")}):
            self.assertIsNone(self.warning())
        with mock.patch.object(handoffs, "TIME_LIMIT_SECONDS", 0):
            self.assertIsNone(self.warning())
        plain = self.base / "plain"
        shutil.copytree(self.root, plain, ignore=shutil.ignore_patterns(".git"))
        self.assertIsNone(self.warning(plain))
        # A deleted worktree directory still leaves its branch readable.
        shutil.rmtree(self.tree)
        self.assertIn("(branch session-B)", self.warning())

    def test_note_dropped_on_a_newer_stacked_branch_still_warns(self) -> None:
        # History credits the shared commit to one branch only; the newest is
        # walked first, and there the note is gone.
        def commit(branch: str, day: int, message: str) -> None:
            git(self.tree, "add", "-A")
            with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": f"2026-09-{day:02d}T00:00:00Z"}):
                git(self.tree, "commit", "-qm", message)
            self.assertEqual(branch, git(self.tree, "branch", "--show-current").stdout.strip())

        commit("session-B", 1, "handoff B")
        git(self.tree, "branch", "newer")
        (self.tree / "other.md").write_text("unrelated\n", encoding="utf-8")
        commit("session-B", 2, "later work")
        git(self.tree, "checkout", "-q", "newer")
        (self.tree / SESSION).unlink()
        commit("newer", 3, "drop the note")
        self.assertIn(f"{SESSION} (branch session-B)", self.warning())

    def test_note_from_a_conflict_resolution_warns(self) -> None:
        self.commit()
        self.apply(self.root, self.propose(self.root, "Session A", A_TIME))
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "handoff A")
        self.assertEqual(1, git(self.tree, "merge", "main", check=False).returncode)
        for name in (SESSION, "state/current.md"):
            text = (self.tree / name).read_text(encoding="utf-8")
            (self.tree / name).write_text("".join(
                line for line in text.splitlines(keepends=True)
                if not line.startswith(("<<<<<<<", "=======", ">>>>>>>"))), encoding="utf-8")
        self.commit()
        for setting in ("separate", "combined", "off"):
            with self.subTest(diff_merges=setting):
                git(self.root, "config", "log.diffMerges", setting)
                self.assertIn(f"{SESSION} (branch session-B)", self.warning())

    def test_unprintable_characters_in_a_branch_name_are_shown_as_question_marks(self) -> None:
        self.commit()
        # Right-to-left override, zero-width space and a C1 control, all legal in
        # a Git ref; `?` is not, so it cannot be mistaken for the real name.
        git(self.tree, "branch", "-m", "caf\u00e9-\u202eniam\u200b\u0085x")
        self.assertIn(f"{SESSION} (branch caf\u00e9-?niam??x)", self.warning())

    def test_invisible_characters_python_calls_printable_are_replaced(self) -> None:
        for character in "\u034f\u115f\u2800\u3164\ufe0f\uffa0\U000e0100":
            with self.subTest(character=f"U+{ord(character):04X}"):
                self.assertTrue(character.isprintable())
                self.assertEqual("session-B?", handoffs._visible(f"session-B{character}"))
        self.commit()
        git(self.tree, "branch", "-m", "session-B\u034f\ufe0f\u2800")
        self.assertIn(f"{SESSION} (branch session-B???)", self.warning())

    def test_missing_git_object_skips_only_that_note(self) -> None:
        merged, readable = "sessions/2026-08-20.md", "sessions/2026-08-19.md"
        for note in (merged, readable):
            (self.tree / note).write_text(f"{note} on the branch\n", encoding="utf-8")
        self.commit()
        (self.root / "sessions").mkdir(exist_ok=True)
        (self.root / merged).write_text("merged copy\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "merged copy")
        self.assertEqual(3, self.warning().count("sessions/"))
        for revision, left in ((f"session-B:{SESSION}", 2), (f"main:{merged}", 1)):
            with self.subTest(missing=revision):
                blob = git(self.root, "rev-parse", revision).stdout.strip()
                path = self.root / ".git/objects" / blob[:2] / blob[2:]
                path.chmod(0o600)
                path.unlink()
                self.assertEqual(left, self.warning().count("sessions/"))
        self.assertIn(f"{readable} (branch session-B)", self.warning())

    @unittest.skipIf(os.name == "nt" or sys.platform == "darwin", "needs byte-preserving ref names")
    def test_branch_name_that_is_not_utf8_does_not_hide_other_notes(self) -> None:
        self.commit()
        name = os.fsdecode(b"refs/heads/caf\xe9")
        git(self.root, "update-ref", name, "main")
        self.assertIn(f"{SESSION} (branch session-B)", self.warning())
        git(self.tree, "checkout", "-q", "--detach")
        git(self.root, "update-ref", name, "session-B")
        git(self.root, "branch", "-q", "-D", "session-B")
        self.assertIn(f"{SESSION} (branch caf?)", self.warning())

    def test_branch_with_an_old_copy_of_a_merged_note_is_quiet(self) -> None:
        # Another branch's edit makes the path a candidate; "old" never wrote it.
        self.commit()
        git(self.root, "merge", "-q", "session-B")
        git(self.root, "checkout", "-q", "-b", "old")
        (self.root / "other.md").write_text("unrelated\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "unrelated")
        git(self.root, "checkout", "-q", "main")
        (self.root / SESSION).write_text("reworded\n", encoding="utf-8")
        git(self.root, "commit", "-qam", "reword")
        (self.tree / SESSION).write_text("new note\n", encoding="utf-8")
        self.commit()
        warning = self.warning()
        self.assertIn("(branch session-B)", warning)
        self.assertNotIn("old", warning)

    def test_oversized_merged_copy_says_nothing_about_that_note(self) -> None:
        self.commit()
        git(self.root, "merge", "-q", "--squash", "session-B")
        with (self.root / SESSION).open("a", encoding="utf-8") as handle:
            handle.write("later line\n" * 200)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "squash and grow")
        size = (self.tree / SESSION).stat().st_size
        with mock.patch.object(handoffs, "MAX_NOTE_BYTES", size + 100):
            self.assertIsNone(self.warning())

    def test_check_changes_no_file_or_git_state(self) -> None:
        self.commit()
        # A changed timestamp is what makes a plain `git status` rewrite the index.
        os.utime(self.tree / "AGENTS.md", (1_700_000_000, 1_700_000_000))

        def snapshot() -> dict[str, bytes]:
            return {str(path): path.read_bytes() for path in self.base.rglob("*") if path.is_file()}

        before = snapshot()
        self.assertIsNotNone(self.warning())
        self.assertEqual(before, snapshot())
        # Control: the same status without the no-refresh setting does write.
        git(self.tree, "status")
        self.assertNotEqual(before, snapshot())

    def test_start_command_prints_the_warning_and_succeeds(self) -> None:
        self.commit()
        result = subprocess.run(
            [sys.executable, "-m", "contextos", "--root", str(self.root), "start"],
            cwd=ROOT, text=True, encoding="utf-8", capture_output=True,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(f"{SESSION} (branch session-B)", json.loads(result.stdout)["handoff_warning"])


if __name__ == "__main__":
    unittest.main()
