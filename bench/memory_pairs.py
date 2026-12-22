"""Two-session memory tasks: request A then a related request B on the same repo state.

A pair = two fix commits that modified the same code file. Both questions are asked
against the parent of the later commit, so the code both requests talk about exists.
Memory-capable arms keep what they learned in session A; the score that matters is
session B's tokens and accuracy (plus the memory system's own hidden spend).

usage: python bench/memory_pairs.py bench/repos/runanywhere-sdks --n 10 > bench/tasks/ra_memory.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodemap.index import EXT_LANG  # noqa: E402

REPOS = Path(__file__).resolve().parent / "repos"
SKIP_MSG = re.compile(r"\b(merge|bump|release|version|format|lint|readme|docs?|typo|rename|revert|wip|chore)\b", re.I)
QUESTION = ("A teammate asked for this change in the repository in the current directory:\n\n"
            "<request>\n{msg}\n</request>\n\n"
            "Find where in the code this change belongs, i.e. the file(s) and function(s) that would "
            "need to be modified. Do not modify any files and do not write the change.")
FORMAT = "one location per line as path::function (path relative to the repo root), most likely first, at most 5 lines"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


def fix_commits(repo: Path, max_files: int) -> list[tuple[str, str, str, list[str]]]:
    log = git(repo, "log", "--no-merges", "--format=%H%x00%P%x00%B%x01", "-n", "3000")
    out = []
    for entry in log.split("\x01"):
        parts = entry.strip("\n").split("\x00")
        if len(parts) != 3 or not parts[1] or " " in parts[1]:
            continue
        sha, parent, msg = parts[0], parts[1], parts[2].strip()
        if len(msg) < 40 or SKIP_MSG.search(msg.splitlines()[0]):
            continue
        status = git(repo, "diff", "--name-status", parent, sha)
        code = [(s, f[-1]) for s, *f in (l.split("\t") for l in status.splitlines() if l)
                if os.path.splitext(f[-1])[1].lower() in EXT_LANG]
        modified = [p for s, p in code if s == "M"]
        if modified and len(code) <= max_files and not any(Path(p).stem.lower() in msg.lower() for p in modified):
            out.append((sha, parent, msg, modified))
    return out  # newest first


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--max-files", type=int, default=4)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    commits = fix_commits(repo, a.max_files)
    by_file = defaultdict(list)
    for i, c in enumerate(commits):
        # Related = same module folder (a follow-up in the same area), not necessarily the same file.
        dirs = {str(Path(x).parent).replace("\\", "/") for x in c[3] if not re.search(r"(^|/)tests?(/|$)", x)}
        for p in dirs - {".", ""}:
            by_file[p].append(i)
    pairs, used = [], set()
    for p, idx in by_file.items():
        idx = sorted(idx)  # index 0 = newest
        for later, earlier in zip(idx, idx[1:]):
            if later in used or earlier in used:
                continue
            pairs.append((commits[earlier], commits[later], p))
            used.update((later, earlier))
    random.Random(a.seed).shuffle(pairs)
    for (sa, _, msg_a, gold_a), (sb, parent_b, msg_b, gold_b), shared in pairs[:a.n]:
        name = f"{repo.name}@{sb[:8]}"
        dest = REPOS / name
        if not dest.exists():
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(dest), parent_b],
                           check=True, capture_output=True)
        print(json.dumps({
            "id": f"memory/{name}",
            "repo": name,
            "type": "memory_pair",
            "shared_dir": shared,
            "a": {"question": QUESTION.format(msg=msg_a[:3000]), "answer_format": FORMAT, "gold": gold_a,
                  "commit": sa},
            "b": {"question": QUESTION.format(msg=msg_b[:3000]), "answer_format": FORMAT, "gold": gold_b,
                  "commit": sb},
        }))
        print(f"{name}: A={msg_a.splitlines()[0][:60]!r} B={msg_b.splitlines()[0][:60]!r} shared={shared}",
              file=sys.stderr)
    print(f"{min(a.n, len(pairs))} of {len(pairs)} pairs", file=sys.stderr)


if __name__ == "__main__":
    main()
