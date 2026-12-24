---
description: Clean up, log the session, and propose memory changes before closing
disable-model-invocation: true
---

# Close this session

First, only look. Then show me one plan that covers all five steps below. Do
not commit, push, open an issue, edit a file, or remove anything until I approve
that step.

1. **Finished work.** List uncommitted files and unpushed commits. Propose a
   commit with only the files this session changed. If you cannot tell which
   files those are, ask me. Propose the push separately, to a branch that is not
   the default branch.
2. **Open work.** Propose a title and a short description of an issue for each
   thing still unfinished. If this project does not use issues, put the list in
   the session log. Leave out secrets and private details.
3. **Session log.** Draft an entry for `sessions/YYYY-MM-DD.md`, using today's
   date from the system. Record the decisions and why, what worked, what was
   checked and the actual result, and what comes next. Once I approve it, create
   the folder or file if it is missing, and append if the file already exists.
4. **Cleanup.** List the worktrees and branches that are no longer needed. Propose
   removing one only if its work is merged or I say to drop it. Check its pull
   request, because a squash merge can make a merged branch look unmerged. Keep
   anything with uncommitted, untracked, or unpushed work, the default branch, the
   worktree we are in, and anything another session may be using. Name any ignored
   files a worktree holds, such as `.env`, because removing it deletes them too.
   Never force a removal without asking me about that one.
5. **Memory.** Propose at most two changes to what this project remembers. Each
   one adds, corrects, or retires a single fact. Name its source and the file it
   goes in. If the fact changes often, save a pointer to where it lives instead.

Do only the steps I approve. Then finish with two lines: what was saved, and
where to resume.
