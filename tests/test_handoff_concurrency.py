"""What two sessions that start from the same state leave for the next one.

Both sessions start from the same committed workspace. The first class shares
one checkout, where the kernel protects the write. The second gives each
session its own branch and worktree, where the kernel cannot see the other
write. Those tests record today's behavior, including the gap in issue #259.
The applies run one after the other; the lock that refuses overlapping applies
is tested in test_contextos_kernel.py.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from contextos.continuity import briefing_report
from contextos.kernel import ContextOSError, apply_proposal, create_proposal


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

    def test_unmerged_fork_is_silent_to_the_next_session(self) -> None:
        # Known gap (#259): both applies succeed, and a session started on one
        # branch gets no sign that the other handoff exists. The control is a
        # clone that never had the other branch: any warning in the fork, however
        # worded, would make the two reports differ. If a guard is added, this
        # test should change with it.
        for who in ("A", "B"):
            with self.subTest(branch=who):
                control = self.base / f"control-{who}"
                git(self.base, "clone", "-q", "--single-branch", "--branch", f"session-{who}",
                    str(self.root), str(control))
                report = json.dumps(briefing_report(self.trees[who], NEXT))
                self.assertIn(f"Session {who} resumes here", report)
                # Error text holds absolute paths, so give both the same folder name.
                expected = json.dumps(briefing_report(control, NEXT)).replace(control.name, who)
                self.assertEqual(expected, report)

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


if __name__ == "__main__":
    unittest.main()
