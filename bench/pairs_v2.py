"""Memory benchmark v2: pairs of real commits where session A can actually change the code.

A pair is two fix commits A (earlier) and B (later) from one repository's history.

  session A   checkout = parent(A). The agent is asked to MAKE change A, so it edits files. That is what a
              memory system gets to learn from: the request and what was really touched.
  session B   the checkout moves to parent(B), which contains the real commit A (and whatever landed in
              between, so remembered locations may have moved: staleness is part of the test). The agent
              is asked WHERE change B belongs. Gold = the code files commit B modified.

v1 (memory_pairs.py) asked both questions on parent(B), where A's fix was already in the code, so
no system could learn anything from session A.

Three kinds of pair, so that helping and not-hurting are both measured:
  file   A and B modified at least one common file      (memory should help)
  dir    same folder, no common file                    (memory may help)
  none   no common top-level area                       (memory must change nothing)

Rules that keep the test honest:
- A must be an ancestor of parent(B); each commit is used in one pair only.
- History visible to any arm in session B is HEAD = parent(B): commit B itself is never reachable.
- `names_gold` marks requests whose text contains a gold file's stem or a changed function's name, so
  results can be reported with and without them.
- The dev / val / test split is by a hash of the pair id (50 / 20 / 30). `SPLIT.json` records the sha256
  of each file; the test file's hash is committed before any memory code is written or tuned.

usage: python bench/pairs_v2.py CLONE [CLONE ...] --out bench/tasks/v2 [--per-repo 120] [--since DATE]
       (each CLONE is a full, non-shallow clone; nothing is checked out or modified)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodemap.index import EXT_LANG  # noqa: E402

SKIP_MSG = re.compile(r"\b(merge|bump|release|version|format|lint|readme|docs?|typo|rename|revert|wip|chore)\b", re.I)
TEST_DIR = re.compile(r"(^|/)(tests?|__tests__|spec|testing)(/|$)", re.I)
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@(.*)$")
FUNC_NAME = re.compile(r"([A-Za-z_][A-Za-z0-9_]{3,})\s*\(")
ASK_A = ("A teammate asked for this change in the repository in the current directory:\n\n"
         "<request>\n{msg}\n</request>\n\n"
         "Make the change: edit the code so the request is fulfilled. Keep the change small and do not "
         "commit. When you are done, list the locations you changed.")
ASK_B = ("A teammate asked for this change in the repository in the current directory:\n\n"
         "<request>\n{msg}\n</request>\n\n"
         "Find where in the code this change belongs, i.e. the file(s) and function(s) that would "
         "need to be modified. Do not modify any files and do not write the change.")
FORMAT = "one location per line as path::function (path relative to the repo root), most likely first, at most 5 lines"
SPLITS = (("dev", 50), ("val", 20), ("test", 30))


def git(repo: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout


def hunks(repo: Path, parent: str, sha: str, path: str) -> tuple[list[dict], list[str]]:
    """Line ranges the commit touched in `path` (as numbered in the commit) and the function names git
    shows in the hunk headers."""
    out, funcs = [], []
    for line in git(repo, "diff", "-U0", parent, sha, "--", path).splitlines():
        m = HUNK.match(line)
        if not m:
            continue
        start, n = int(m.group(1)), int(m.group(2) or 1)
        out.append({"path": path, "start": start, "end": start + max(n, 1) - 1})
        funcs += FUNC_NAME.findall(m.group(3))
    return out, list(dict.fromkeys(funcs))


def fix_commits(repo: Path, max_files: int, since: str = "", limit: int = 6000) -> list[dict]:
    """Small code-changing commits, oldest first."""
    log = git(repo, "log", "--no-merges", "--first-parent", "--format=%H%x00%P%x00%ct%x00%B%x01", "-n", str(limit),
              *([f"--since={since}"] if since else []))
    out = []
    for entry in log.split("\x01"):
        parts = entry.strip("\n").split("\x00")
        if len(parts) != 4 or not parts[1] or " " in parts[1]:
            continue
        sha, parent, ts, msg = parts[0], parts[1], int(parts[2]), parts[3].strip()
        if len(msg) < 40 or SKIP_MSG.search(msg.splitlines()[0]):
            continue
        status = [l.split("\t") for l in git(repo, "diff", "--name-status", parent, sha).splitlines() if l]
        code = [(s, f[-1]) for s, *f in status if os.path.splitext(f[-1])[1].lower() in EXT_LANG]
        modified = [p for s, p in code if s == "M" and not TEST_DIR.search(p)]
        if not modified or len(code) > max_files:
            continue
        hs, funcs = [], []
        for p in modified:
            h, f = hunks(repo, parent, sha, p)
            hs += h
            funcs += f
        low = msg.lower()
        names = any(Path(p).stem.lower() in low for p in modified) or any(f.lower() in low for f in funcs)
        out.append(dict(sha=sha, parent=parent, ts=ts, msg=msg, gold=modified, hunks=hs, funcs=funcs,
                        names_gold=names))
    out = out[::-1]
    for i, c in enumerate(out):
        c["pos"] = i  # position in history: commit times can tie or run backwards
    return out


def top(path: str) -> str:
    return "/".join(path.split("/")[:2])


def kind(a: dict, b: dict) -> str:
    if set(a["gold"]) & set(b["gold"]):
        return "file"
    if {os.path.dirname(p) for p in a["gold"]} & {os.path.dirname(p) for p in b["gold"]}:
        return "dir"
    if not {top(p) for p in a["gold"]} & {top(p) for p in b["gold"]}:
        return "none"
    return "near"  # same area, different folder: neither a clean positive nor a clean control; not used


def make_pairs(repo: Path, commits: list[dict], seed: int = 0, max_gap: int = 40) -> list[tuple[dict, dict, str]]:
    """Greedy pairing in history order: for each commit B, the closest earlier unused commit A of each
    kind, preferring file > dir, plus a `none` control for every related pair found."""
    def ancestor(a: dict, b: dict) -> bool:
        return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", a["sha"], b["parent"]],
                              capture_output=True).returncode == 0

    used: set[str] = set()
    related: list[tuple[dict, dict, str]] = []
    for want in ("file", "dir"):
        for j, b in enumerate(commits):
            if b["sha"] in used:
                continue
            for a in reversed(commits[max(0, j - max_gap):j]):
                if a["sha"] not in used and kind(a, b) == want and ancestor(a, b):
                    related.append((a, b, want))
                    used.update((a["sha"], b["sha"]))
                    break
    rng = random.Random(seed)
    free = [c for c in commits if c["sha"] not in used]
    rng.shuffle(free)
    controls: list[tuple[dict, dict, str]] = []
    while len(controls) < len(related) and len(free) >= 2:
        x = free.pop()
        y = next((c for c in free if kind(x, c) == "none"), None)
        if y is None:
            continue
        a, b = sorted((x, y), key=lambda c: c["pos"])
        if ancestor(a, b):
            free.remove(y)
            controls.append((a, b, "none"))
    return related + controls


def split_of(pair_id: str) -> str:
    bucket = int(hashlib.sha256(pair_id.encode()).hexdigest(), 16) % 100
    edge = 0
    for name, share in SPLITS:
        edge += share
        if bucket < edge:
            return name
    return SPLITS[-1][0]


def record(repo_name: str, url: str, a: dict, b: dict, k: str) -> dict:
    pid = f"v2/{repo_name}/{a['sha'][:10]}-{b['sha'][:10]}"
    return {
        "id": pid, "repo": repo_name, "url": url, "type": "memory_pair_v2", "kind": k, "split": split_of(pid),
        "names_gold": {"a": a["names_gold"], "b": b["names_gold"]},
        "a": {"commit": a["sha"], "checkout": a["parent"], "ts": a["pos"], "question": ASK_A.format(msg=a["msg"][:3000]),
              "gold": a["gold"], "hunks": a["hunks"], "funcs": a["funcs"]},
        "b": {"commit": b["sha"], "checkout": b["parent"], "ts": b["pos"], "question": ASK_B.format(msg=b["msg"][:3000]),
              "answer_format": FORMAT, "gold": b["gold"], "gold_funcs": b["funcs"]},
    }


def write(out: Path, records: list[dict]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    summary = {"splits": {}, "rule": "sha256(pair id) mod 100: " + ", ".join(f"{n} {s}%" for n, s in SPLITS)}
    for name, _ in SPLITS:
        rows = sorted((r for r in records if r["split"] == name), key=lambda r: r["id"])
        data = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode("utf-8")
        (out / f"{name}.jsonl").write_bytes(data)
        by_kind, by_repo = defaultdict(int), defaultdict(int)
        for r in rows:
            by_kind[r["kind"]] += 1
            by_repo[r["repo"]] += 1
        summary["splits"][name] = {"pairs": len(rows), "sha256": hashlib.sha256(data).hexdigest(),
                                   "by_kind": dict(sorted(by_kind.items())), "by_repo": dict(sorted(by_repo.items()))}
    (out / "SPLIT.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("clones", nargs="+")
    ap.add_argument("--out", default=str(Path(__file__).parent / "tasks" / "v2"))
    ap.add_argument("--per-repo", type=int, default=120, help="at most this many pairs from one repository")
    ap.add_argument("--max-files", type=int, default=4)
    ap.add_argument("--since", default="", help="only commits after this date")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    records = []
    for clone in a.clones:
        repo = Path(clone).resolve()
        if git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
            sys.exit(f"{repo} is a shallow clone: pairs need the full history (git fetch --unshallow)")
        url = git(repo, "remote", "get-url", "origin", check=False).strip()
        commits = fix_commits(repo, a.max_files, a.since)
        pairs = make_pairs(repo, commits, a.seed)
        random.Random(a.seed).shuffle(pairs)
        # Keep related and control pairs balanced when the repository offers more than --per-repo.
        rel = [p for p in pairs if p[2] != "none"][:a.per_repo // 2]
        ctl = [p for p in pairs if p[2] == "none"][:len(rel)]
        for pa, pb, k in rel + ctl:
            records.append(record(repo.name, url, pa, pb, k))
        print(f"{repo.name}: {len(commits)} usable commits -> {len(rel)} related + {len(ctl)} control pairs",
              file=sys.stderr)
    summary = write(Path(a.out), records)
    for name, s in summary["splits"].items():
        print(f"{name}: {s['pairs']} pairs {s['by_kind']} sha256 {s['sha256'][:16]}", file=sys.stderr)
    dev = summary["splits"]["dev"]["pairs"]
    repos = len({r["repo"] for r in records})
    if dev < 60 or repos < 3:
        print(f"WARNING: {dev} dev pairs from {repos} repositories; the plan needs at least 60 dev pairs "
              "from at least 3 repositories before memory is tuned on them.", file=sys.stderr)


if __name__ == "__main__":
    main()
