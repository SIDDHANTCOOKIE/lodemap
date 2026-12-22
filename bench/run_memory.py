"""Two-session memory benchmark: session A then a related session B on the same repo (memory_pairs.py).

Arms (same model, prompt, permissions and limit handling as run.py; sessions go through run.run_one):
  vanilla      A then B, nothing carried over
  mem0         Mem0 OSS as its Claude Code plugin behaves (bench/mem0_arm.py): add() after A,
               search(B's prompt, top 5) injected as <mem0-memories> before B. Mem0's LLM is
               Claude haiku through bench/claude_bridge.py; its tokens and cost are reported as hidden.
  codectx      run.py's codectx-only arm (codectx MCP + Read), no memory
  codectx-mem  same server with LODEMAP_MEMORY=1 and a per-pair LODEMAP_MEMORY_DIR kept from A to B

Memory state lives in bench/results/memory-state/<out>/<arm>/<pair>__run<k>, fresh for each (arm, pair, run)
and kept for resume. The score that matters is session B: tokens and accuracy, plus the memory
system's hidden spend.

usage:
  python bench/run_memory.py bench/tasks/ra_memory.jsonl --arms vanilla,mem0 --limit 1
  python bench/run_memory.py bench/tasks/ra_memory.jsonl --out bench/results/<file>.jsonl   # resume
  python bench/run_memory.py bench/tasks/ra_memory.jsonl --summary bench/results/<file>.jsonl
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import statistics as st
import sys
import time
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402
from mem0_arm import Bridge, Mem0Arm  # noqa: E402
from supermemory_arm import CodectxFactsArm, SupermemoryArm  # noqa: E402
from score import score_where  # noqa: E402

BASE_ARM = {"vanilla": "vanilla", "mem0": "vanilla", "supermemory": "vanilla", "vanilla-facts": "vanilla",
            "codectx": "codectx-only", "codectx-mem": "codectx-only", "codectx-facts": "codectx-only"}
MEMORY_ARMS = {"mem0", "supermemory", "codectx-mem", "vanilla-facts", "codectx-facts"}


def tokens(r: dict) -> int:
    return r["input"] + r["cache_write"] + r["cache_read"] + r["output"]


def run_session(pair: dict, s: str, arm: str, a: argparse.Namespace, state: Path,
                mem0: Mem0Arm | None) -> dict:
    """One session (s = "a" or "b") of a pair for one arm, with that arm's memory hooks around it."""
    spec = pair[s]
    task = {"id": f"{pair['id']}/{s}", "repo": pair["repo"], "question": spec["question"],
            "answer_format": spec["answer_format"]}
    server_env = None
    if arm == "codectx-mem":
        server_env = {"LODEMAP_MEMORY": "1", "LODEMAP_MEMORY_DIR": str(state / "codectx-memory")}
    recall = None
    if mem0 and s == "b":
        block, recall = mem0.recall(pair["repo"], spec["question"])
        task["question"] = block + spec["question"]
    r = run.run_with_retry(task, BASE_ARM[arm], a.model, a.max_usd, server_env)
    stored = None
    if mem0 and s == "a" and r.get("answer"):
        prompt = run.PROMPT.format(question=spec["question"], answer_format=spec["answer_format"])
        stored = mem0.remember(pair["repo"], prompt, r["answer"], r.get("transcript"))
    mem = stored or recall
    r.pop("model_usage", None)
    r.update(arm=arm, pair=pair["id"], session=s, tokens=tokens(r),
             uncached=r["input"] + r["cache_write"] + r["output"],
             score=score_where(r.get("answer") or "", spec["gold"], []), memory=mem,
             hidden_tokens=(mem or {}).get("hidden", {}).get("tokens", 0),
             hidden_cost_usd=(mem or {}).get("hidden", {}).get("cost_usd", 0.0),
             injected_tokens_est=(recall or {}).get("injected_tokens_est", 0))
    return r


def summarize(path: Path, pairs: list[dict]) -> None:
    gold = {p["id"]: p for p in pairs}
    last: dict = {}
    for line in open(path, encoding="utf-8"):
        r = json.loads(line)
        if not r.get("limited"):
            if r["pair"] in gold:  # rescore from the stored answer so scorer fixes apply to old files
                r["score"] = score_where(r.get("answer") or "", gold[r["pair"]][r["session"]]["gold"], [])
            last[(r["pair"], r["arm"], r.get("run", 0), r["session"])] = r
    by_arm = defaultdict(lambda: defaultdict(list))
    for (pair, arm, k, s), r in last.items():
        by_arm[arm][s].append(r)
    print(f"{'arm':12} {'n':>3} {'B tok(med)':>10} {'B uncached':>10} {'B hit1':>6} {'B rec':>5} {'B turns':>7} "
          f"{'A tok(med)':>10} {'inject':>6} {'hidden tok':>10} {'sess $':>7} {'hidden $':>8} {'total $':>7}")
    for arm, ss in by_arm.items():
        b, both = ss.get("b", []), ss.get("a", []) + ss.get("b", [])
        if not b:
            continue
        med = lambda xs, f: st.median(f(x) for x in xs) if xs else 0
        mean = lambda xs, f: st.mean(f(x) for x in xs) if xs else 0
        sess = sum(x["cost_usd"] or 0 for x in both)
        hidden = sum(x.get("hidden_cost_usd") or 0 for x in both)
        print(f"{arm:12} {len(b):>3} {med(b, lambda x: x['tokens']):10.0f} {med(b, lambda x: x['uncached']):10.0f} "
              f"{mean(b, lambda x: x['score']['hit1']):6.2f} {mean(b, lambda x: x['score']['r']):5.2f} "
              f"{med(b, lambda x: x['num_turns'] or 0):7.1f} {med(ss.get('a', []), lambda x: x['tokens']):10.0f} "
              f"{mean(b, lambda x: x.get('injected_tokens_est', 0)):6.0f} "
              f"{sum(x.get('hidden_tokens', 0) for x in both):10d} {sess:7.3f} {hidden:8.4f} {sess + hidden:7.3f}")
    print("B = session B (after memory). hit1 = gold file ranked first; rec = gold-file recall; inject = est. "
          "injected memory tokens; hidden = memory system's own LLM spend (Mem0 via the Claude bridge).")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pairs")
    ap.add_argument("--arms", default="vanilla,mem0,codectx,codectx-mem")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start", type=int, default=0, help="skip the first N pairs")
    ap.add_argument("--max-usd", type=float, default=1.0, help="per-session budget cap")
    ap.add_argument("--mem0-model", default="haiku", help="model behind the bridge for Mem0's LLM")
    ap.add_argument("--mem0-store", default="qdrant", choices=["qdrant", "faiss"])
    ap.add_argument("--out", default="")
    ap.add_argument("--summary", default="", help="only summarize this results file")
    a = ap.parse_args()
    pairs = [json.loads(l) for l in open(a.pairs, encoding="utf-8") if l.strip()]
    if a.summary:
        summarize(Path(a.summary), pairs)
        return
    pairs = pairs[a.start:]
    if a.limit:
        pairs = pairs[:a.limit]
    arms = a.arms.split(",")
    for arm in arms:
        if arm not in BASE_ARM:
            raise SystemExit(f"unknown arm {arm}")
    out = Path(a.out or run.RESULTS / f"{Path(a.pairs).stem}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    states = run.RESULTS / "memory-state" / out.stem
    done = set()
    if out.exists():  # resume: skip sessions already recorded
        for line in open(out, encoding="utf-8"):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not r.get("limited"):
                done.add((r["pair"], r["arm"], r.get("run", 0), r["session"]))
    if done:
        print(f"resuming: {len(done)} sessions already recorded in {out}", flush=True)
    # The bridge runs only while this process does: stopped on exit, error or Ctrl-C.
    bridge_cm = Bridge(out.with_suffix(".bridge.jsonl"), a.mem0_model) if "mem0" in arms else nullcontext()
    with bridge_cm as bridge:
        for k in range(a.runs):
            for pair in pairs:
                order = list(arms)
                random.Random(f"{pair['id']}/{k}").shuffle(order)  # same arm-order randomization as run.py
                for arm in order:
                    key = (pair["id"], arm, k)
                    state = states / arm / f"{pair['id'].replace('/', '__')}__run{k}"
                    need_a = (*key, "a") not in done
                    need_b = (*key, "b") not in done
                    if need_b and not need_a and arm in MEMORY_ARMS and not (state / "a.ok").exists():
                        need_a = True  # memory from A is gone: redo A so B sees it
                    if not (need_a or need_b):
                        continue
                    mem0 = (Mem0Arm(state / "mem0", bridge, a.mem0_store) if arm == "mem0" else
                            SupermemoryArm(f"{pair['id']}-run{k}") if arm == "supermemory" else
                            CodectxFactsArm(state / "facts", (run.REPOS / pair["repo"]).resolve())
                            if arm.endswith("-facts") else None)
                    for s in ("a", "b"):
                        if s == "a" and not need_a or s == "b" and not need_b:
                            continue
                        if s == "a":
                            shutil.rmtree(state, ignore_errors=True)
                            state.mkdir(parents=True)
                        r = run_session(pair, s, arm, a, state, mem0)
                        if s == "a":
                            (state / "a.ok").write_text(str(time.time()))
                        r["run"] = k
                        # Reopen per row, as in run.py: a rebase replaces this file (new inode)
                        # whenever the remote moved, and a held handle keeps appending to the deleted copy.
                        with open(out, "a", encoding="utf-8") as f:
                            f.write(json.dumps(r) + "\n")
                        mem = r["memory"] or {}
                        print(f"{pair['id']} [{arm}] {s.upper()} turns={r['num_turns']} tokens={r['tokens']} "
                              f"cost=${r['cost_usd']} hit1={r['score']['hit1']:.0f} r={r['score']['r']:.2f} "
                              f"{r['wall_s']}s"
                              + (f" mem0 {mem.get('op')} {mem.get('op_s')}s hidden={r['hidden_tokens']}tok "
                                 f"${r['hidden_cost_usd']:.4f} inject~{r['injected_tokens_est']}tok" if mem else ""),
                              flush=True)
    print(f"wrote {out}")
    summarize(out, pairs)


if __name__ == "__main__":
    try:
        main()
    except run.LimitReached as e:  # LODEMAP_BENCH_ON_LIMIT=exit: progress is saved; exit code 75 = limit
        print(f"stopping: {e}", flush=True)
        sys.exit(75)
