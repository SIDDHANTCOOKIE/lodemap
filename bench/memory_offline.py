"""Offline (no LLM) memory benchmark: does session A's learned map help session B's ask?

For each pair: session A asks a.question and `show`s the gold locations (an agent that
found the answer). Session B, a fresh engine sharing only memory.db, asks b.question. We
report the rank of b's best gold file with memory vs without, and count memory lines on
questions from unrelated areas (should be zero).

Nothing is written into bench/repos: indexes go to --cache and memory.db to a temp dir.

usage: python bench/memory_offline.py [--tasks bench/tasks/ra_memory.jsonl] [--repos bench/repos] [--raw]
  --raw   pass the whole templated task prompt to ask instead of the request text
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lodemap.ask as ask_mod  # noqa: E402
import lodemap.engine as engine_mod  # noqa: E402
from lodemap import index as index_mod  # noqa: E402
from lodemap import state  # noqa: E402

HERE = Path(__file__).resolve().parent
TRAILER = re.compile(r"^\s*(co-authored-by|signed-off-by|reviewed-by)\b.*$", re.I | re.M)
CACHE = Path(tempfile.gettempdir()) / "codectx_memory_bench"


class CachedIndex(index_mod.Index):
    """Index whose SQLite file lives under CACHE instead of the per-user data dir."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        d = CACHE / self.root.name
        d.mkdir(parents=True, exist_ok=True)
        live = state.index_dir(self.root, create=False) / "index.db"
        if not (d / "index.db").exists() and live.exists():
            shutil.copyfile(live, d / "index.db")  # seed from an existing index (read only)
        self.state_dir = d
        self.db = sqlite3.connect(d / "index.db", check_same_thread=False)
        self.db.executescript(index_mod.SCHEMA)
        row = self.db.execute("SELECT v FROM meta WHERE k='version'").fetchone()
        if not row or row[0] != index_mod.INDEX_VERSION:
            self.db.executescript("DROP TABLE IF EXISTS refs; DROP TABLE IF EXISTS symbols;"
                                  " DROP TABLE IF EXISTS files;" + index_mod.SCHEMA)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('version', ?)", (index_mod.INDEX_VERSION,))
            self.db.commit()
        self.generation = 0
        self._last_refresh = 0.0


class CachedAskIndex(ask_mod.AskIndex):
    def __init__(self, index):
        super().__init__(index)  # index.state_dir is already under CACHE


engine_mod.Index = CachedIndex
ask_mod.AskIndex = CachedAskIndex


def question(task: dict, raw: bool) -> str:
    if raw:
        return task["question"]
    text = task["question"].split("<request>")[1].split("</request>")[0]
    return TRAILER.sub("", text).strip()


def area(t: dict) -> str:
    return "/".join(t["shared_dir"].split("/")[:2])


def gold_rank(eng, q: str, gold: list[str], use_memory: bool) -> int | None:
    locs = eng.asker().rank(q, limit=10_000, use_memory=use_memory)
    return next((i + 1 for i, l in enumerate(locs) if l.path in gold), None)


def has_memory_line(out: str) -> bool:
    return any(l.startswith(("remembered:", "note:")) for l in out.splitlines())


def main() -> None:
    global CACHE
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default=str(HERE / "tasks" / "ra_memory.jsonl"))
    ap.add_argument("--repos", default=str(HERE / "repos"))
    ap.add_argument("--cache", default=str(CACHE))
    ap.add_argument("--raw", action="store_true")
    a = ap.parse_args()
    CACHE = Path(a.cache)
    pairs = [json.loads(l) for l in open(a.tasks, encoding="utf-8")]
    rows, unrelated_lines, unrelated_n, changed = [], 0, 0, 0
    for i, t in enumerate(pairs):
        root = Path(a.repos) / t["repo"]
        memdir = tempfile.mkdtemp(prefix="codectx_mem_")
        os.environ["LODEMAP_MEMORY_DIR"] = memdir
        t0 = time.perf_counter()
        qa, qb = question(t["a"], a.raw), question(t["b"], a.raw)

        # Session A: ask, then show the gold locations (the function ask surfaced there, else the file).
        ea = engine_mod.Engine(str(root), refresh_interval=3600)
        ea.ask(qa)
        best = {l.path: l.best for l in ea.asker().last}
        for g in t["a"]["gold"]:
            d = best.get(g)
            ea.show(f"{g}:{d.start}-{d.end}" if d else g)
        del ea

        # Session B: a fresh engine; only memory.db carries over.
        eb = engine_mod.Engine(str(root), refresh_interval=3600)
        r0 = gold_rank(eb, qb, t["b"]["gold"], use_memory=False)
        r1 = gold_rank(eb, qb, t["b"]["gold"], use_memory=True)
        out = eb.ask(qb)
        line = next((l for l in out.splitlines() if l.startswith("remembered:")), "")
        line_ok = bool(line) and any(g in line for g in t["b"]["gold"])

        # Unrelated: the other pairs' questions from a different area, asked after session A.
        others = [p for p in pairs if area(p) != area(t)]
        for j, o in enumerate(others):
            for side in ("a", "b"):
                q = question(o[side], a.raw)
                unrelated_n += 1
                unrelated_lines += has_memory_line(eb.ask(q))
                if j < 2:  # ranking identity on a subsample (each costs two full ranks)
                    with_m = [(l.path, l.score) for l in eb.asker().rank(q, limit=50)]
                    without = [(l.path, l.score) for l in eb.asker().rank(q, limit=50, use_memory=False)]
                    changed += with_m != without
        rows.append((t["id"], r0, r1, bool(line), line_ok))
        print(f"{t['id']:36} without={r0}  with={r1}  line={'gold' if line_ok else ('other' if line else '-')}"
              f"  ({time.perf_counter() - t0:.0f}s)", flush=True)
        del eb
        gc.collect()
        shutil.rmtree(memdir, ignore_errors=True)

    n = len(rows)
    for name, k in (("without", 1), ("with", 2)):
        rs = [r[k] for r in rows]
        at = lambda c: sum(1 for r in rs if r and r <= c)
        mrr = sum(1 / r for r in rs if r) / n
        print(f"{name:8} top1 {at(1)}/{n}  top3 {at(3)}/{n}  top5 {at(5)}/{n}  MRR {mrr:.3f}")
    better = sum(1 for _, r0, r1, *_ in rows if (r1 or 10**9) < (r0 or 10**9))
    worse = sum(1 for _, r0, r1, *_ in rows if (r1 or 10**9) > (r0 or 10**9))
    print(f"improved {better}/{n}, worse {worse}/{n}; memory line on B: {sum(r[3] for r in rows)}/{n}"
          f" (pointing at gold: {sum(r[4] for r in rows)})")
    print(f"unrelated questions with a memory line: {unrelated_lines}/{unrelated_n};"
          f" rankings changed: {changed}")


if __name__ == "__main__":
    main()
