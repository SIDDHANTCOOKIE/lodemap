"""Free (no LLM) retrieval check: rank of the gold file in codectx find(<issue title>).

usage: python bench/retrieval.py bench/tasks/lite_where.jsonl bench/tasks/lite_where_django.jsonl
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodemap.engine import Engine  # noqa: E402

REPOS = Path(__file__).resolve().parent / "repos"


def main() -> None:
    ranks = []
    for path in sys.argv[1:]:
        for t in map(json.loads, open(path, encoding="utf-8")):
            tag = "issue" if "<issue>" in t["question"] else "request"
            issue = t["question"].split(f"<{tag}>")[1].split(f"</{tag}>")[0].strip()
            title = issue.splitlines()[0][:200]
            out = Engine(str(REPOS / t["repo"]), refresh_interval=60).find(title)
            files = [l for l in out.splitlines() if l and not l.startswith((" ", "+"))]
            rank = next((i + 1 for i, f in enumerate(files) if f in t["gold"]), None)
            ranks.append(rank)
            print(f"{t['id']:42} rank={rank}")
    n = len(ranks)
    print(f"top1 {sum(r == 1 for r in ranks)}/{n}  top3 {sum(bool(r) and r <= 3 for r in ranks)}/{n}  "
          f"page1 {sum(r is not None for r in ranks)}/{n}")


if __name__ == "__main__":
    main()
