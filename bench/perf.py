"""Time the index on a git checkout: cold build, refresh with nothing changed, and a search right after an edit.

usage: python bench/perf.py CHECKOUT [--rounds 30] [--json OUT]

The checkout must be a git working tree you can write to: each round appends a comment line to one
source file (a different file each round) and the file is restored at the end. State goes to a
temporary LODEMAP_HOME, so the numbers are a cold start and your real index is not touched.
Targets (benchmarks/PERFORMANCE.md): p95 of "search after an edit" under 300 ms.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics as st
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("checkout")
    ap.add_argument("--rounds", type=int, default=30)
    ap.add_argument("--json")
    a = ap.parse_args()
    root = Path(a.checkout).resolve()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        os.environ["LODEMAP_HOME"] = home
        os.environ["LODEMAP_MEMORY"] = "0"
        from lodemap.engine import Engine

        t = time.perf_counter()
        eng = Engine(str(root), refresh_interval=0)
        stats = eng.index.refresh()
        cold = time.perf_counter() - t
        t = time.perf_counter()
        eng.ask("where is the request handled")  # builds the body-term cache
        first_ask = time.perf_counter() - t

        idle, edit, git_status = [], [], []
        files = [p for (p,) in eng.index.db.execute(
            "SELECT path FROM files WHERE lang IS NOT NULL AND size BETWEEN 2000 AND 40000 ORDER BY hash LIMIT ?",
            (a.rounds,))]
        for _ in range(a.rounds):
            t = time.perf_counter()
            eng.index.refresh()
            idle.append(time.perf_counter() - t)
            t = time.perf_counter()
            subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-z"], capture_output=True)
            git_status.append(time.perf_counter() - t)
        originals = {}
        try:
            for rel in files:
                p = root / rel
                originals[rel] = p.read_bytes()
                comment = b"\n// perf probe\n" if not rel.endswith((".py", ".rb")) else b"\n# perf probe\n"
                p.write_bytes(originals[rel] + comment)
                t = time.perf_counter()
                eng.ask("where is the session cookie validated")
                edit.append(time.perf_counter() - t)
        finally:
            for rel, data in originals.items():
                (root / rel).write_bytes(data)
        n_sym, = eng.index.db.execute("SELECT COUNT(*) FROM symbols").fetchone()
        eng.index.db.close()

    ms = lambda xs, q: round(1000 * pct(xs, q), 1)
    res = {"checkout": root.name, "files_indexed": stats["files"], "symbols": n_sym, "cold_index_s": round(cold, 1),
           "first_ask_s": round(first_ask, 1),
           "refresh_nothing_changed_ms": {"median": round(1000 * st.median(idle), 1), "p95": ms(idle, 0.95)},
           "of_which_git_status_ms": {"median": round(1000 * st.median(git_status), 1)},
           "ask_after_an_edit_ms": {"median": round(1000 * st.median(edit), 1), "p95": ms(edit, 0.95)},
           "rounds": a.rounds, "python": sys.version.split()[0], "platform": sys.platform}
    print(json.dumps(res, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
