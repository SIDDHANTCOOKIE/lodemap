"""Localization tasks from a repo's own git history (for code the model has not memorized).

Each task: checkout the parent of a small fix commit, ask "where would this change go?"
with the commit message as the request, gold = code files the commit modified.

usage: python bench/commits.py bench/repos/runanywhere-sdks --n 12 > bench/tasks/ra_where.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodemap.index import EXT_LANG  # noqa: E402

REPOS = Path(__file__).resolve().parent / "repos"
SKIP_MSG = re.compile(r"\b(merge|bump|release|version|format|lint|readme|docs?|typo|rename|revert|wip|chore)\b", re.I)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--max-files", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--since", default="", help="only commits after this date (e.g. 2026-07-20): post-training-cutoff changes")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    log = git(repo, "log", "--no-merges", "--format=%H%x00%P%x00%B%x01", "-n", "3000",
              *([f"--since={a.since}"] if a.since else []))
    cands = []
    for entry in log.split("\x01"):
        parts = entry.strip("\n").split("\x00")
        if len(parts) != 3 or not parts[1] or " " in parts[1]:
            continue
        sha, parent, msg = parts[0], parts[1], parts[2].strip()
        subject = msg.splitlines()[0] if msg else ""
        if len(msg) < 40 or SKIP_MSG.search(subject):
            continue
        status = git(repo, "diff", "--name-status", parent, sha)
        changed = [l.split("\t") for l in status.splitlines() if l]
        code = [(s, f[-1]) for s, *f in changed if os.path.splitext(f[-1])[1].lower() in EXT_LANG]
        modified = [p for s, p in code if s == "M"]
        if not modified or len(code) > a.max_files:
            continue
        # The message must not simply name the file to change.
        stems = {Path(p).stem.lower() for p in modified}
        if any(s in msg.lower() for s in stems):
            continue
        cands.append((sha, parent, msg, modified))
    random.Random(a.seed).shuffle(cands)
    for sha, parent, msg, modified in cands[:a.n]:
        name = f"{repo.name}@{sha[:8]}"
        dest = REPOS / name
        if not dest.exists():
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(dest), parent],
                           check=True, capture_output=True)
        print(json.dumps({
            "id": f"commit/{name}",
            "repo": name,
            "type": "where",
            "question": ("A teammate asked for this change in the repository in the current directory:\n\n"
                         f"<request>\n{msg[:3000]}\n</request>\n\n"
                         "Find where in the code this change belongs, i.e. the file(s) and function(s) that would "
                         "need to be modified. Do not modify any files and do not write the change."),
            "answer_format": ("one location per line as path::function (path relative to the repo root), "
                              "most likely first, at most 5 lines"),
            "gold": modified,
            "gold_funcs": [],
        }))
        print(f"{name}: {msg.splitlines()[0][:80]} -> {modified}", file=sys.stderr)
    print(f"{min(a.n, len(cands))} of {len(cands)} candidates", file=sys.stderr)


if __name__ == "__main__":
    main()
