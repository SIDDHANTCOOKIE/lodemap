"""Offline check of edit memory on the v2 pairs: no agent sessions, no API spend.

For every pair in a split, session A is simulated and session B's question is ranked on B's checkout
(the parent of commit B), with and without memory. Memory here is the prototype of the planned
"where" memory: it stores, per past request, the symbols that were edited, and says nothing unless it
is confident.

Two ways to simulate session A:
  gold     the edits are the real commit A's hunks (perfect capture: the upper bound, kill criterion 2)
  ranked   the edit is the one location lodemap itself ranks first for request A (a session that
           edited the wrong place still gets remembered: the realistic bound, kill criterion 3)

What a repository's memory holds when B is asked: every A-session of that split whose commit is older
than B, as a real user's memory would. Remembered symbols are re-checked against B's checkout (same
text, changed, moved away, file gone), so staleness is part of the measurement.

Unrelated queries: every question from the *other* repositories is asked against each repository's
memory. A confident hit there is always wrong.

usage: python bench/memory_offline2.py collect --split dev        # slow: checks out and indexes
       python bench/memory_offline2.py report  --split dev        # fast: thresholds, criteria
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

TASKS = HERE / "tasks" / "v2"
REPOS = Path(os.environ.get("LODEMAP_BENCH_REPOS") or HERE / "repos")
OUT = HERE / "results" / "v2"
TRAILER = re.compile(r"^(signed-off-by|co-authored-by|change-id|reviewed-by|closes|fixes|refs?|pr|see)\b.*$", re.I | re.M)
STALE = {"same": 1.0, "changed": 0.6, "symbol_gone": 0.3}  # multipliers from the plan's staleness table
SIM_FLOOR = 0.05  # below this a past request is not even a candidate


def load(path: Path) -> list[dict]:
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]


def request(question: str) -> str:
    text = question.split("<request>")[1].split("</request>")[0] if "<request>" in question else question
    return TRAILER.sub("", text).strip()


def span_hash(lines: list[str]) -> str:
    """Hash of a symbol's text with whitespace collapsed, so a formatter does not make it look changed."""
    return hashlib.blake2b(" ".join(" ".join(lines).split()).encode("utf-8", "replace"), digest_size=8).hexdigest()


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout


def checkout(clone: Path, repo: str, sha: str) -> Path:
    """One working tree per repository, moved from commit to commit: pairs are visited in history order,
    so each move changes few files and the index only re-parses those."""
    dest = REPOS / "v2" / repo
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        git(clone, "worktree", "add", "--detach", str(dest), sha)
    else:
        git(dest, "checkout", "-q", "--detach", "--force", sha)
    return dest


def edited_symbols(clone: Path, sha: str, hunks: list[dict]) -> list[dict]:
    """The innermost symbol around each hunk, read from the file as it is in commit `sha`."""
    from lodemap import index as ix
    by_path = defaultdict(list)
    for h in hunks:
        by_path[h["path"]].append(h)
    out = []
    for path, hs in by_path.items():
        try:
            src = subprocess.run(["git", "-C", str(clone), "show", f"{sha}:{path}"], capture_output=True, check=True).stdout
        except subprocess.CalledProcessError:
            continue
        lines = src.decode("utf-8", "replace").splitlines()
        lang = ix.lang_for(path, src[:262144])
        try:
            syms = ix.parse_file(src, lang)[0] if lang else []
        except Exception:
            syms = []
        syms = [s for s in syms if s.kind not in ("constant", "variable")]
        seen = set()
        for h in hs:
            inner = [s for s in syms if s.start <= h["end"] and s.end >= h["start"]]
            s = max(inner, key=lambda s: s.depth) if inner else None
            key = s.qname if s else ""
            if key in seen:
                continue
            seen.add(key)
            out.append({"path": path, "qname": key,
                        "hash": span_hash(lines[s.start - 1:s.end]) if s else ""})
    return out


class EditMemory:
    """Prototype of the planned `links` table: past request -> symbols that were edited for it."""

    def __init__(self):
        self.sessions: list[dict] = []  # {id, ts, terms, edits: [{path, qname, hash}]}

    def record(self, sid: str, ts: int, text: str, edits: list[dict]) -> None:
        from lodemap import memory as mem
        if edits:
            self.sessions.append({"id": sid, "ts": ts, "terms": mem.terms(text), "edits": edits})

    def candidates(self, question: str, eng, before_ts: int | None = None, limit: int = 5) -> list[dict]:
        """Remembered files for a question, best first: similarity to the past request x how well the
        remembered symbol still matches the code x 1/(1+ln(files edited in that session))."""
        from lodemap import memory as mem
        q = mem.terms(question)
        sessions = [s for s in self.sessions if before_ts is None or s["ts"] < before_ts]
        if not q or not sessions:
            return []
        idf = eng.asker().ai.fidf
        w = mem.Memory._weigher(idf, [s["terms"] for s in sessions])
        best: dict[str, dict] = {}
        for s in sessions:
            sim = mem.Memory._sim(q, s["terms"], w)
            if sim < SIM_FLOOR:
                continue
            spread = 1 + math.log(len({e["path"] for e in s["edits"]}))
            for e in s["edits"]:
                state = stale_state(eng, e)
                if state is None:
                    continue
                score = sim * STALE[state] / spread
                if e["path"] not in best or score > best[e["path"]]["score"]:
                    best[e["path"]] = {"path": e["path"], "qname": e["qname"], "score": round(score, 4),
                                       "sim": round(sim, 4), "state": state, "session": s["id"]}
        return sorted(best.values(), key=lambda c: -c["score"])[:limit]


def stale_state(eng, edit: dict) -> str | None:
    """same / changed / symbol_gone, or None when the file is no longer in the code."""
    index = eng.index
    if not index.db.execute("SELECT 1 FROM files WHERE path=?", (edit["path"],)).fetchone():
        return None
    if not edit["qname"]:
        return "symbol_gone"  # file-level memory only
    row = index.db.execute(
        "SELECT s.start, s.end FROM symbols s JOIN files f ON f.id = s.file_id WHERE f.path=? AND s.qname=?"
        " ORDER BY s.depth LIMIT 1", (edit["path"], edit["qname"])).fetchone()
    if not row:
        return "symbol_gone"
    lines = index.file_lines(edit["path"])
    return "same" if span_hash(lines[row[0] - 1:row[1]]) == edit["hash"] else "changed"


# ---- collect ---------------------------------------------------------------------------------------

def collect(split: str, clones: dict[str, Path], limit: int | None = None) -> Path:
    os.environ["LODEMAP_HOME"] = str(REPOS / "_state")
    os.environ["LODEMAP_MEMORY"] = "0"
    from lodemap.engine import Engine

    pairs = load(TASKS / f"{split}.jsonl")
    by_repo = defaultdict(list)
    for p in pairs:
        by_repo[p["repo"]].append(p)
    OUT.mkdir(parents=True, exist_ok=True)
    out_path = OUT / f"offline.{split}.jsonl"
    done = {r["id"] for r in load(out_path)} if out_path.exists() else set()
    with open(out_path, "a", encoding="utf-8") as out:
        for repo, ps in by_repo.items():
            clone = clones[repo]
            ps = sorted(ps, key=lambda p: p["b"]["ts"])[:limit]
            stores = {"gold": EditMemory(), "ranked": EditMemory()}
            ranked_edit: dict[str, list[dict]] = {}
            for p in ps:  # gold edits need no checkout
                stores["gold"].record(p["id"], p["a"]["ts"], request(p["a"]["question"]),
                                      edited_symbols(clone, p["a"]["commit"], p["a"]["hunks"]))
            eng = None
            for n, p in enumerate(ps):
                root = checkout(clone, repo, p["b"]["checkout"])
                eng = Engine(str(root), refresh_interval=3600)
                qa, qb = request(p["a"]["question"]), request(p["b"]["question"])
                # The location lodemap would send session A to: what a session that trusted it would edit.
                top = eng.asker().rank(qa, limit=1, use_memory=False)
                if top:
                    d = top[0].best
                    lines = eng.index.file_lines(top[0].path)
                    ranked_edit[p["id"]] = [{"path": top[0].path, "qname": d.qname if d else "",
                                             "hash": span_hash(lines[d.start - 1:d.end]) if d else ""}]
                stores["ranked"].sessions = []
                for o in ps:
                    if o["id"] in ranked_edit:
                        stores["ranked"].record(o["id"], o["a"]["ts"], request(o["a"]["question"]), ranked_edit[o["id"]])
                if p["id"] not in done:
                    fresh = [l.path for l in eng.asker().rank(qb, limit=10, use_memory=False)]
                    row = {"id": p["id"], "repo": repo, "kind": p["kind"], "gold_files": p["b"]["gold"],
                           "names_gold": p["names_gold"]["b"], "fresh": fresh, "query": "b"}
                    for mode, store in stores.items():
                        row[mode] = store.candidates(qb, eng, before_ts=p["b"]["ts"])
                    out.write(json.dumps(row) + "\n")
                    out.flush()
                print(f"{repo} {n + 1}/{len(ps)} {p['kind']}", file=sys.stderr)
                if n < len(ps) - 1:
                    eng.index.db.close()
            # Unrelated: questions from the other repositories against this repository's full memory.
            if eng is not None and f"cross/{repo}" not in done:
                hits = {m: [] for m in stores}
                n_q = 0
                for other, ops in by_repo.items():
                    if other == repo:
                        continue
                    for o in ops:
                        for side in ("a", "b"):
                            n_q += 1
                            q = request(o[side]["question"])
                            for mode, store in stores.items():
                                c = store.candidates(q, eng, limit=1)
                                hits[mode].append(c[0]["score"] if c else 0.0)
                out.write(json.dumps({"id": f"cross/{repo}", "repo": repo, "query": "cross", "n": n_q, **hits}) + "\n")
                eng.index.db.close()
    return out_path


# ---- report ----------------------------------------------------------------------------------------

def wilson_low(k: int, n: int, z: float = 1.96) -> float:
    if not n:
        return 0.0
    p = k / n
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)


def evaluate(rows: list[dict], mode: str, threshold: float) -> dict:
    """Single band: a remembered file scoring at least `threshold` becomes result #1; anything below is invisible."""
    res = {"threshold": threshold, "kinds": {}}
    hits = right = worse = 0
    for kind in ("file", "dir", "none"):
        ks = [r for r in rows if r["query"] == "b" and r["kind"] == kind]
        before = after = k_hits = k_right = 0
        for r in ks:
            gold = set(r["gold_files"])
            f1 = bool(r["fresh"]) and r["fresh"][0] in gold
            c = r[mode][0] if r[mode] and r[mode][0]["score"] >= threshold else None
            m1 = (c["path"] in gold) if c else f1
            before += f1
            after += m1
            k_hits += c is not None
            k_right += bool(c and c["path"] in gold)
            worse += f1 and not m1
        res["kinds"][kind] = {"n": len(ks), "top1_without": before, "top1_with": after, "hits": k_hits, "hits_right": k_right}
        hits += k_hits
        right += k_right
    cross = [s for r in rows if r["query"] == "cross" for s in r[mode]]
    res.update(hits=hits, hits_right=right, precision=right / hits if hits else None,
               precision_low=wilson_low(right, hits), made_worse=worse,
               cross_queries=len(cross), cross_hits=sum(s >= threshold for s in cross))
    return res


def criteria(gold: dict, ranked: dict) -> dict:
    f = gold["kinds"]["file"]
    return {
        "2 upper bound: right file first on >=70% of related pairs, none made worse":
            bool(f["n"]) and f["top1_with"] / f["n"] >= 0.70 and gold["made_worse"] == 0,
        "3 realistic: precision >=0.8 (lower bound >=0.6), zero hits on >=500 unrelated queries":
            ranked["hits"] > 0 and ranked["precision"] >= 0.8 and ranked["precision_low"] >= 0.6
            and ranked["cross_hits"] == 0 and ranked["cross_queries"] >= 500,
    }


def pick_threshold(rows: list[dict], mode: str) -> float:
    """Lowest threshold (most hits) with no unrelated hit, nothing made worse and precision >= 0.8; chosen on dev only."""
    scores = sorted({c["score"] for r in rows if r["query"] == "b" for c in r[mode][:1]})
    for t in scores:
        e = evaluate(rows, mode, t)
        if e["cross_hits"] == 0 and e["made_worse"] == 0 and e["hits"] and e["precision"] >= 0.8:
            return t
    return float("inf")


def report(split: str, thresholds: dict | None = None) -> dict:
    rows = load(OUT / f"offline.{split}.jsonl")
    files = {p["id"]: p["b"]["gold"] for p in load(TASKS / f"{split}.jsonl")}
    for r in rows:  # the files commit B changed always come from the task file
        if r["query"] == "b":
            r["gold_files"] = files[r["id"]]
    thresholds = thresholds or {m: pick_threshold(rows, m) for m in ("gold", "ranked")}
    res = {m: evaluate(rows, m, thresholds[m]) for m in ("gold", "ranked")}
    res["criteria"] = criteria(res["gold"], res["ranked"])
    res["split"], res["thresholds"] = split, thresholds
    return res


def render(res: dict) -> str:
    lines = [f"split: {res['split']}"]
    for mode in ("gold", "ranked"):
        e = res[mode]
        lines.append(f"\n[{mode}] threshold {e['threshold']:.4f}")
        for kind, k in e["kinds"].items():
            if k["n"]:
                lines.append(f"  {kind:5} n={k['n']:3}  right file first: {k['top1_without']:3} -> {k['top1_with']:3} "
                             f"({100 * k['top1_without'] / k['n']:.0f}% -> {100 * k['top1_with'] / k['n']:.0f}%)  "
                             f"confident hits {k['hits']} (right {k['hits_right']})")
        prec = "n/a" if e["precision"] is None else f"{e['precision']:.2f} (95% lower bound {e['precision_low']:.2f})"
        lines.append(f"  hits {e['hits']}, precision {prec}, made worse {e['made_worse']}, "
                     f"unrelated hits {e['cross_hits']} of {e['cross_queries']} queries")
    lines.append("")
    lines += [f"{'PASS' if ok else 'FAIL'}  criterion {name}" for name, ok in res["criteria"].items()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("collect", "report"))
    ap.add_argument("--split", default="dev", choices=("dev", "val", "test"))
    ap.add_argument("--clones", default=str(REPOS / "_src"), help="folder holding one full clone per repository")
    ap.add_argument("--limit", type=int, help="collect: at most this many pairs per repository")
    ap.add_argument("--thresholds", help="report: JSON file with thresholds chosen on dev (required for val/test)")
    a = ap.parse_args(argv)
    if a.cmd == "collect":
        clones = {p.name: p for p in Path(a.clones).iterdir() if p.is_dir()}
        print(collect(a.split, clones, a.limit))
        return
    if a.split != "dev" and not a.thresholds:
        sys.exit("thresholds are chosen on dev only: pass --thresholds bench/results/v2/thresholds.json")
    th = json.loads(Path(a.thresholds).read_text()) if a.thresholds else None
    res = report(a.split, th)
    print(render(res))
    if a.split == "dev" and not a.thresholds:
        (OUT / "thresholds.json").write_text(json.dumps(res["thresholds"]), encoding="utf-8")
    (OUT / f"offline.{a.split}.report.json").write_text(json.dumps(res, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
