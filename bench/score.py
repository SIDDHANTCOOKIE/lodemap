"""Score benchmark results against gold and summarize per arm.

usage: python bench/score.py bench/tasks/requests_callsite.jsonl bench/results/<file>.jsonl
"""
from __future__ import annotations

import json
import re
import statistics as st
import sys
from collections import defaultdict

LOC = re.compile(r"([\w./\\-]+\.\w+):(\d+)")


def parse_answer(text: str) -> set[tuple[str, int]]:
    tail = text.rsplit("ANSWER:", 1)[-1] if "ANSWER:" in text else text
    return {(p.replace("\\", "/").lstrip("./"), int(n)) for p, n in LOC.findall(tail)}


def score_callsite(answer: str, gold: list[str], tol: int = 1) -> tuple[float, float]:
    pred = parse_answer(answer)
    g = {(p, int(n)) for p, n in (x.rsplit(":", 1) for x in gold)}

    def match(a, pool):
        return any(a[0] == b[0] and abs(a[1] - b[1]) <= tol for b in pool)

    tp_p = sum(match(x, g) for x in pred)
    tp_r = sum(match(x, pred) for x in g)
    precision = tp_p / len(pred) if pred else 0.0
    recall = tp_r / len(g) if g else 1.0
    return precision, recall


# Every extension codectx indexes (lodemap.index.EXT_LANG); .dart/.kt/.kts/.swift gold occurs in ra_memory.
FILE = re.compile(r"([\w./\-]+\.(?:pyi?|[mc]?jsx?|[mc]?ts|tsx|go|rs|java|c|h|cc|cpp|cxx|hh|hpp|hxx|rb|php|cs|"
                  r"kts?|swift|dart|scala))\b")


def score_where(answer: str, gold: list[str], gold_funcs: list[str]) -> dict:
    tail = answer.rsplit("ANSWER:", 1)[-1] if "ANSWER:" in answer else answer
    files = list(dict.fromkeys(f.replace("\\", "/").lstrip("./") for f in FILE.findall(tail)))
    g = set(gold)
    hit1 = float(bool(files) and files[0] in g)
    recall = len(g & set(files)) / len(g) if g else 1.0
    precision = len(g & set(files)) / len(files) if files else 0.0
    fn = float(any(re.search(r"\b" + re.escape(f) + r"\b", tail) for f in gold_funcs)) if gold_funcs else recall
    return dict(hit1=hit1, p=precision, r=recall, fn=fn)


def main() -> None:
    tasks = {t["id"]: t for t in (json.loads(l) for l in open(sys.argv[1], encoding="utf-8") if l.strip())}
    rows = [json.loads(l) for l in open(sys.argv[2], encoding="utf-8") if l.strip()]
    per_arm = defaultdict(list)
    for r in rows:
        t = tasks.get(r["task"])
        if not t:
            continue
        if t["type"] == "where":
            w = score_where(r["answer"], t["gold"], t.get("gold_funcs", []))
            p, rc, f1 = w["p"], w["r"], w["hit1"]  # F1 column shows file hit@1 for "where" tasks
            fn = w["fn"]
        else:
            p, rc = score_callsite(r["answer"], t["gold"])
            f1 = 2 * p * rc / (p + rc) if p + rc else 0.0
            fn = f1
        total = r["input"] + r["cache_write"] + r["cache_read"] + r["output"]
        uncached = r["input"] + r["cache_write"] + r["output"]
        per_arm[r["arm"]].append(dict(f1=f1, p=p, r=rc, fn=fn, total=total, uncached=uncached,
                                      cost=r["cost_usd"] or 0, turns=r["num_turns"] or 0,
                                      wall=r["wall_s"], tool_chars=r["tool_result_chars"], err=r["is_error"]))
    print(f"{'arm':10} {'n':>3} {'F1':>5} {'P':>5} {'R':>5} {'tokens(med)':>12} {'uncached(med)':>13} "
          f"{'cost$(sum)':>10} {'turns(med)':>10} {'wall(med)':>9} {'toolchars(med)':>14} {'err':>3} {'fn':>5}")
    for arm, xs in per_arm.items():
        med = lambda k: st.median(x[k] for x in xs)
        mean = lambda k: st.mean(x[k] for x in xs)
        print(f"{arm:10} {len(xs):>3} {mean('f1'):5.2f} {mean('p'):5.2f} {mean('r'):5.2f} {med('total'):12.0f} "
              f"{med('uncached'):13.0f} {sum(x['cost'] for x in xs):10.3f} {med('turns'):10.1f} {med('wall'):9.1f} "
              f"{med('tool_chars'):14.0f} {sum(x['err'] for x in xs):>3} {mean('fn'):5.2f}")
    print("callsite: F1 = call-site F1 (±1 line). where: F1 = gold file ranked first; R = gold-file recall; fn = gold function named.")


if __name__ == "__main__":
    main()
