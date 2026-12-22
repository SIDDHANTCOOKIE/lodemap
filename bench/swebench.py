"""Build "where is this handled" localization tasks from SWE-bench Lite.

Gold = files (and enclosing functions, from hunk headers) touched by the human fix.
Each instance gets its own checkout at the base commit under bench/repos/<instance_id>.

usage: python bench/swebench.py lite_all.json --repos psf/requests,pallets/flask --per-repo 6 \
         > bench/tasks/lite_where.jsonl
lite_all.json is the SWE-bench Lite test split as a JSON list of rows (datasets-server /rows API).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOS = HERE / "repos"
HUNK_FN = re.compile(r"^@@ .*? @@\s*(?:async\s+)?(?:def|class)\s+(\w+)")


def gold_from_patch(patch: str) -> tuple[list[str], list[str]]:
    files, funcs = [], []
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            files.append(line[6:])
        m = HUNK_FN.match(line)
        if m:
            funcs.append(m.group(1))
    return files, list(dict.fromkeys(funcs))


def checkout(repo: str, commit: str, dest: Path) -> None:
    if dest.exists():
        return
    mirror = REPOS / "_mirrors" / repo.replace("/", "__")
    if not mirror.exists():
        mirror.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--bare", "--filter=blob:none", f"https://github.com/{repo}", str(mirror)],
                       check=True)
    subprocess.run(["git", "-C", str(mirror), "worktree", "add", "--detach", str(dest), commit], check=True,
                   capture_output=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("rows")
    ap.add_argument("--repos", default="psf/requests,pallets/flask")
    ap.add_argument("--per-repo", type=int, default=6)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--no-checkout", action="store_true")
    a = ap.parse_args()
    rows = json.load(open(a.rows, encoding="utf-8"))
    rnd = random.Random(a.seed)
    for repo in a.repos.split(","):
        inst = [r for r in rows if r["repo"] == repo]
        rnd.shuffle(inst)
        for r in inst[:a.per_repo]:
            files, funcs = gold_from_patch(r["patch"])
            if not a.no_checkout:
                checkout(repo, r["base_commit"], REPOS / r["instance_id"])
            print(json.dumps({
                "id": f"lite/{r['instance_id']}",
                "repo": r["instance_id"],
                "type": "where",
                "question": ("A user filed this issue against the repository in the current directory:\n\n"
                             f"<issue>\n{r['problem_statement'].strip()}\n</issue>\n\n"
                             "Find where in the code this behaviour is handled, i.e. the file(s) and function(s) "
                             "a fix would change. Do not modify any files and do not write a fix."),
                "answer_format": ("one location per line as path::function (path relative to the repo root), "
                                  "most likely first, at most 5 lines"),
                "gold": files,
                "gold_funcs": funcs,
            }))
            print(f"{r['instance_id']}: {files} {funcs}", file=sys.stderr)


if __name__ == "__main__":
    main()
