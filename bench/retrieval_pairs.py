"""Free retrieval check on memory pairs: gold-file rank in ask.rank() with and without a channel.

Runs one checkout per child process so memory is released between repos (in one process the
indexes of 40 checkouts accumulate). Appends one JSON line per query to --out.

usage: python bench/retrieval_pairs.py bench/tasks/ra_memory40.jsonl --out bench/results/retrieval_def.jsonl
       python bench/retrieval_pairs.py --summary bench/results/retrieval_def.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHILD = r"""
import json, sys
sys.path.insert(0, sys.argv[3])
import lodemap.ask as ask
from lodemap.engine import Engine
from lodemap.memory import core
pair = json.loads(sys.argv[1])
asker = Engine(sys.argv[2], refresh_interval=600).asker()
for s in "ab":
    gold, q = pair[s]["gold"], core(pair[s]["question"])
    for w in (0.0, 1.0):
        ask.DEF_W = w
        locs = [l.path for l in asker.rank(q, limit=10)]
        rank = next((i + 1 for i, x in enumerate(locs) if x in gold), None)
        print(json.dumps({"pair": pair["id"], "s": s, "def_w": w, "rank": rank}))
"""


def summary(path: str) -> None:
    by = defaultdict(list)
    for line in open(path, encoding="utf-8"):
        r = json.loads(line)
        by[r["def_w"]].append(r["rank"])
    for w, rs in sorted(by.items()):
        n = len(rs)
        at = lambda k: sum(1 for r in rs if r and r <= k)
        print(f"DEF_W={w}: n={n} top1 {at(1)} top3 {at(3)} top5 {at(5)} miss10 {sum(r is None for r in rs)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="?")
    ap.add_argument("--out", default="")
    ap.add_argument("--summary", default="")
    a = ap.parse_args()
    if a.summary:
        return summary(a.summary)
    env = {**os.environ, "LODEMAP_MEMORY": "0", "PYTHONIOENCODING": "utf-8"}
    with open(a.out, "a", encoding="utf-8") as f:
        for line in open(a.tasks, encoding="utf-8"):
            pair = json.loads(line)
            repo = str(ROOT / "bench" / "repos" / pair["repo"])
            p = subprocess.run([sys.executable, "-c", CHILD, json.dumps(pair), repo, str(ROOT)],
                               capture_output=True, text=True, encoding="utf-8", env=env, timeout=1800)
            f.write(p.stdout)
            f.flush()
            print(pair["id"], "ok" if p.returncode == 0 else p.stderr[-300:], flush=True)
    summary(a.out)


if __name__ == "__main__":
    main()
