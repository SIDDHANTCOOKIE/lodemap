"""Free (no LLM) retrieval scorecard: gold-file rank for find(title) vs ask(full request).

usage: python bench/retrieval_ask.py bench/tasks/lite_where.jsonl bench/tasks/lite_where_django.jsonl bench/tasks/ra_where.jsonl
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodemap.ask import Asker  # noqa: E402
from lodemap.engine import Engine  # noqa: E402

REPOS = Path(__file__).resolve().parent / "repos"


def request_text(t: dict) -> str:
    tag = "issue" if "<issue>" in t["question"] else "request"
    return t["question"].split(f"<{tag}>")[1].split(f"</{tag}>")[0].strip()


def summary(name: str, ranks: list) -> str:
    n = len(ranks)
    at = lambda k: sum(1 for r in ranks if r and r <= k)
    return f"{name:6} top1 {at(1)}/{n}  top3 {at(3)}/{n}  top5 {at(5)}/{n}"


def main() -> None:
    rf, ra = [], []
    for path in sys.argv[1:]:
        for t in map(json.loads, open(path, encoding="utf-8")):
            text = request_text(t)
            eng = Engine(str(REPOS / t["repo"]), refresh_interval=600)
            out = eng.find(text.splitlines()[0][:200])
            files = [l for l in out.splitlines() if l and not l.startswith((" ", "+"))]
            r1 = next((i + 1 for i, f in enumerate(files) if f in t["gold"]), None)
            t0 = time.perf_counter()
            locs = Asker(eng.index, eng._fresh).rank(text, limit=10)
            dt = time.perf_counter() - t0
            r2 = next((i + 1 for i, l in enumerate(locs) if l.path in t["gold"]), None)
            rf.append(r1)
            ra.append(r2)
            print(f"{t['id']:42} find={r1}  ask={r2}  ({dt:.1f}s)", flush=True)
    print(summary("find", rf))
    print(summary("ask", ra))


if __name__ == "__main__":
    main()
