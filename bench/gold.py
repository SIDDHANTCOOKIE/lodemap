"""Generate call-site lookup tasks with gold answers.

Candidates (functions defined exactly once) come from the codectx index, but the gold
answer is computed independently with a plain regex over the source text, so the
benchmark does not grade codectx against its own parser.

usage: python bench/gold.py bench/repos/requests --n 30 > bench/tasks/requests_callsite.jsonl
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodemap.index import Index, list_files  # noqa: E402

DEF_LINE = re.compile(r"^\s*(async\s+)?(def|function|func|fn|class)\b")


def grep_calls(root: Path, files: list[str], name: str) -> list[str]:
    pat = re.compile(r"(?<![\w$])" + re.escape(name) + r"\s*\(")
    hits = []
    for rel in files:
        try:
            lines = (root / rel).read_text("utf-8", "replace").splitlines()
        except OSError:
            continue
        in_doc = False
        for i, line in enumerate(lines, 1):
            code = line
            if rel.endswith(".py"):
                # Skip docstrings/doctests and comments: they mention calls but are not calls.
                quotes = code.count('"""') + code.count("'''")
                was_doc = in_doc
                if quotes % 2:
                    in_doc = not in_doc
                if was_doc or quotes:
                    continue
                code = code.split("#", 1)[0]
            if pat.search(code) and not DEF_LINE.match(code):
                hits.append(f"{rel}:{i}")
    return hits


def regold(tasks_path: str, repo: str) -> None:
    """Recompute gold for an existing task file (same task ids)."""
    root = Path(repo).resolve()
    files = list_files(root)
    for line in open(tasks_path, encoding="utf-8"):
        if line.strip():
            t = json.loads(line)
            t["gold"] = grep_calls(root, files, t["id"].rsplit("/", 1)[-1].split(".")[-1])
            print(json.dumps(t))


def main() -> None:
    if sys.argv[1:2] == ["--regold"]:
        return regold(sys.argv[2], sys.argv[3])
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--min", type=int, default=2)
    ap.add_argument("--max", type=int, default=12)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    root = Path(a.repo).resolve()
    idx = Index(root)
    idx.refresh()
    files = list_files(root)
    rows = idx.db.execute(
        "SELECT s.name, s.qname, f.path, s.start FROM symbols s JOIN files f ON f.id = s.file_id"
        " WHERE s.kind IN ('function','method') AND length(s.name) >= 6 AND s.name NOT LIKE 'test%'"
        " AND s.name NOT LIKE '\\_\\_%' ESCAPE '\\'"
        " AND s.name IN (SELECT name FROM symbols GROUP BY name HAVING COUNT(*) = 1)").fetchall()
    rnd = random.Random(a.seed)
    rnd.shuffle(rows)
    out = 0
    for name, qname, path, start in rows:
        gold = grep_calls(root, files, name)
        if not (a.min <= len(gold) <= a.max):
            continue
        task = {
            "id": f"{root.name}/callsite/{qname}",
            "repo": root.name,
            "type": "callsite",
            "question": (f"List every place in this repository where the function `{qname}` "
                         f"(defined at {path}:{start}) is called, including tests. Do not modify any files."),
            "answer_format": "one call site per line as path:line (path relative to the repo root)",
            "gold": gold,
        }
        print(json.dumps(task))
        out += 1
        if out >= a.n:
            break
    print(f"{out} tasks", file=sys.stderr)


if __name__ == "__main__":
    main()
