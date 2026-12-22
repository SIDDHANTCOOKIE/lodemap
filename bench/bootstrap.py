"""Paired comparison of benchmark arms with bootstrap confidence intervals.

usage: python bench/bootstrap.py TASKS.jsonl RESULTS.jsonl [RESULTS.jsonl ...] [--set TASKS RESULTS ...]
           [--pairs ARM:BASE,...] [--resamples N] [--seed N] [--json OUT]

The analysis is fixed here so it cannot be chosen after looking at the numbers:

- Unit: one task. Repeated runs of a task in an arm are averaged first, so runs are not counted as
  independent samples.
- Only tasks with a usable session in every compared arm are used (paired design). Sessions that hit
  a usage limit or carry no usage data are dropped; sessions that ended in an error are kept.
- Metrics: dollars (the `cost_usd` Claude Code reports, API list prices), tokens (input + cache write
  + cache read + output), turns, and accuracy (gold file named first). Dollars is the primary metric.
- Effect: mean(arm) - mean(base) and the same as a share of mean(base).
- Interval: 95% percentile bootstrap over tasks (10,000 resamples, seed 0). With --set, tasks are
  resampled within each task set (stratified) and pooled.
- A difference is called significant only when its interval excludes zero.

The default pairs put the configuration people actually run first: `codectx` keeps Grep/Glob/Read
next to the lodemap tools. `codectx-only` (Grep and Glob denied) is reported as a secondary result.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from score import score_where  # noqa: E402

DEFAULT_PAIRS = "codectx:vanilla,codectx:graphify,graphify:vanilla,codectx-only:vanilla,codectx-only:graphify"
METRICS = ("dollars", "tokens", "turns", "hit1")
RESAMPLES, SEED = 10_000, 0


def load(path: str) -> list[dict]:
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]


def sessions(tasks_path: str, result_paths: list[str]) -> dict[str, dict[str, dict[str, float]]]:
    """arm -> task -> metric -> mean over that task's runs."""
    tasks = {t["id"]: t for t in load(tasks_path)}
    runs = defaultdict(lambda: defaultdict(list))
    for path in result_paths:  # each session must be listed once: do not pass a file together with its combined copy
        for r in load(path):
            t = tasks.get(r.get("task"))
            if not t or r.get("limited") or r.get("cost_usd") is None or r.get("num_turns") is None:
                continue
            hit1 = score_where(r["answer"], t["gold"], t.get("gold_funcs", []))["hit1"] if t["type"] == "where" else 0.0
            runs[r["arm"]][r["task"]].append(dict(
                dollars=r["cost_usd"], tokens=r["input"] + r["cache_write"] + r["cache_read"] + r["output"],
                turns=r["num_turns"], hit1=hit1))
    return {arm: {task: {m: st.mean(x[m] for x in xs) for m in METRICS} for task, xs in by_task.items()}
            for arm, by_task in runs.items()}


def compare(strata: list[list[tuple[float, float]]], resamples: int = RESAMPLES, seed: int = SEED) -> dict:
    """strata: per task set, a list of (arm value, base value) per task."""
    flat = [p for s in strata for p in s]
    n = len(flat)
    a, b = sum(x for x, _ in flat) / n, sum(y for _, y in flat) / n
    rng = random.Random(seed)
    diffs, rels = [], []
    for _ in range(resamples):
        sa = sb = 0.0
        for s in strata:
            for x, y in rng.choices(s, k=len(s)):
                sa += x
                sb += y
        diffs.append((sa - sb) / n)
        rels.append((sa - sb) / sb if sb else 0.0)
    diffs.sort()
    rels.sort()
    lo, hi = int(0.025 * resamples), int(0.975 * resamples) - 1
    return dict(n=n, arm_mean=a, base_mean=b, diff=a - b, diff_lo=diffs[lo], diff_hi=diffs[hi],
                rel=(a - b) / b if b else 0.0, rel_lo=rels[lo], rel_hi=rels[hi],
                significant=diffs[lo] > 0 or diffs[hi] < 0)


def analyse(sets: list[tuple[str, list[str]]], pairs: list[tuple[str, str]], resamples: int = RESAMPLES,
            seed: int = SEED) -> list[dict]:
    data = [sessions(t, rs) for t, rs in sets]
    out = []
    for arm, base in pairs:
        common = [sorted(set(d.get(arm, {})) & set(d.get(base, {}))) for d in data]
        if not any(common):
            continue
        for m in METRICS:
            strata = [[(d[arm][t][m], d[base][t][m]) for t in ts] for d, ts in zip(data, common) if ts]
            out.append(dict(arm=arm, base=base, metric=m, **compare(strata, resamples, seed)))
    return out


FMT = {"dollars": lambda v: f"${v:.4f}", "tokens": lambda v: f"{v:,.0f}", "turns": lambda v: f"{v:.2f}",
       "hit1": lambda v: f"{100 * v:.1f}%"}


def render(rows: list[dict]) -> str:
    lines = [f"{'arm vs base':30} {'metric':8} {'n':>3} {'arm':>10} {'base':>10} {'diff':>10} "
             f"{'95% CI of diff':>24} {'rel':>7} {'95% CI of rel':>18}  sig"]
    for r in rows:
        f = FMT[r["metric"]]
        if r["metric"] == "hit1":  # accuracy: percentage points, no relative change
            d, ci, rel, rci = (f"{100 * r['diff']:+.1f}pt", f"{100 * r['diff_lo']:+.1f} .. {100 * r['diff_hi']:+.1f}pt",
                               "", "")
        else:
            sign = lambda v: ("+" if v >= 0 else "-") + f(abs(v))
            d, ci = sign(r["diff"]), f"{sign(r['diff_lo'])} .. {sign(r['diff_hi'])}"
            rel, rci = f"{100 * r['rel']:+.1f}%", f"{100 * r['rel_lo']:+.1f} .. {100 * r['rel_hi']:+.1f}%"
        lines.append(f"{r['arm'] + ' vs ' + r['base']:30} {r['metric']:8} {r['n']:>3} {f(r['arm_mean']):>10} "
                     f"{f(r['base_mean']):>10} {d:>10} {ci:>24} {rel:>7} {rci:>18}  {'yes' if r['significant'] else 'no'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("tasks")
    ap.add_argument("results", nargs="+")
    ap.add_argument("--set", nargs="+", action="append", default=[], metavar="FILE",
                    help="another task set to pool: TASKS RESULTS [RESULTS ...]")
    ap.add_argument("--pairs", default=DEFAULT_PAIRS)
    ap.add_argument("--resamples", type=int, default=RESAMPLES)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--json", help="also write the rows to this file")
    a = ap.parse_args(argv)
    sets = [(a.tasks, a.results)] + [(s[0], s[1:]) for s in a.set]
    pairs = [tuple(p.split(":")) for p in a.pairs.split(",")]
    rows = analyse(sets, pairs, a.resamples, a.seed)
    print(render(rows))
    if a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
