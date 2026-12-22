"""Run benchmark tasks through headless Claude Code, one arm at a time, and record usage.

Arms differ only in which code tools are available; model, prompt, settings and
permissions are identical. User-level settings, hooks and plugins are excluded
(--setting-sources project) and only the arm's MCP servers load (--strict-mcp-config).

usage:
  python bench/run.py bench/tasks/requests_callsite.jsonl --arms vanilla,codectx --runs 1 --dry-run
  python bench/run.py bench/tasks/requests_callsite.jsonl --arms vanilla,codectx --limit 5
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REPOS = Path(os.environ.get("LODEMAP_BENCH_REPOS") or HERE / "repos")  # override: repos live outside a worktree
RESULTS = HERE / "results"

BASE_TOOLS = ["Read", "Grep", "Glob"]
DENY = ["Edit", "Write", "NotebookEdit", "Bash", "Agent", "Task", "WebFetch", "WebSearch"]
LODEMAP_TOOLS = [f"mcp__lodemap__{t}" for t in ("ask", "find", "map", "outline", "show", "refs", "remember", "recall")]

PROMPT = """{question}

When you are done, end your reply with a line containing only ANSWER: followed by the answer, {answer_format}."""


def arm_config(arm: str, repo: Path, tmp: Path, server_env: dict | None = None) -> tuple[list[str], list[str]]:
    """Return (extra CLI args, allowed tools) for an arm. server_env is added to the codectx server's env."""
    servers: dict = {}
    tools = list(BASE_TOOLS)
    if arm == "codectx-only":
        # Measures the tool on its own: no Grep/Glob, Read still allowed.
        servers["lodemap"] = {"command": sys.executable, "args": ["-m", "lodemap.server", str(repo)],
                              "env": {"PYTHONPATH": str(ROOT), "LODEMAP_MEMORY": "0"}, "alwaysLoad": True}
        tools = ["Read"] + LODEMAP_TOOLS
    elif arm == "codectx":
        servers["lodemap"] = {"command": sys.executable, "args": ["-m", "lodemap.server", str(repo)],
                              "env": {"PYTHONPATH": str(ROOT), "LODEMAP_MEMORY": "0"}, "alwaysLoad": True}
        tools += LODEMAP_TOOLS
    elif arm == "graphify":
        # Graphify's own Claude Code integration (CLAUDE.md rules + PreToolUse hooks, see
        # prepare_graphify); the agent calls its CLI, so allow exactly that through Bash.
        tools += ["Bash(graphify:*)"]
    elif arm != "vanilla":
        raise SystemExit(f"unknown arm {arm}")
    if server_env and "lodemap" in servers:
        servers["lodemap"]["env"].update(server_env)
    cfg = tmp / f"mcp-{arm}{'-env' if server_env else ''}.json"
    cfg.write_text(json.dumps({"mcpServers": servers}))
    return ["--mcp-config", str(cfg), "--strict-mcp-config"], tools


GRAPHIFY_BIN = HERE / ".venv-graphify" / ("Scripts" if os.name == "nt" else "bin")


def prepare_graphify(repo: Path) -> tuple[Path, float]:
    """Separate copy of the repo with Graphify's code-only graph and `graphify claude install`.

    A copy keeps Graphify's CLAUDE.md and project hooks away from the other arms.
    Returns (copy, build seconds). The build is AST-only: no LLM tokens are spent.
    """
    dest = REPOS / "_graphify" / repo.name
    if (dest / "graphify-out" / "graph.json").exists():
        return dest, 0.0
    if not dest.exists():
        shutil.copytree(repo, dest, ignore=shutil.ignore_patterns(".lodemap"), symlinks=True)
    exe = str(GRAPHIFY_BIN / "graphify")
    t0 = time.perf_counter()
    for args in (["extract", ".", "--code-only"], ["cluster-only", ".", "--no-label", "--no-viz"],
                 ["claude", "install"]):
        subprocess.run([exe, *args], cwd=dest, check=True, capture_output=True)
    return dest, round(time.perf_counter() - t0, 1)


LIMIT_TEXT = re.compile(r"usage limit|hit your limit|limit reached|rate.?limit|too many requests|\b429\b", re.I)
OVERLOADED = re.compile(r"overloaded|\b529\b|\b5\d\d\b.*error|ECONNRESET|ETIMEDOUT", re.I)
RESETS_EPOCH = re.compile(r"\|(\d{10})\b")
RESETS_CLOCK = re.compile(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.I)


def limit_reset(text: str) -> tuple[bool, float | None]:
    """(limited?, reset epoch if stated) from a session's result text / stderr."""
    if not LIMIT_TEXT.search(text):
        return False, None
    m = RESETS_EPOCH.search(text)
    if m:
        return True, float(m.group(1))
    m = RESETS_CLOCK.search(text)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
        h = h % 12 + (12 if ap == "pm" else 0) if ap else h
        now = datetime.now()
        at = now.replace(hour=h % 24, minute=mi, second=0, microsecond=0)
        if at <= now:
            at += timedelta(days=1)
        return True, at.timestamp()
    return True, None


PROBE_EVERY_S = 300


def usage_available(model: str = "sonnet") -> bool:
    """Tiny probe (one-word reply, no tools, empty dir): True once the usage limit has lifted.
    A rejected probe costs nothing; an accepted one costs a few hundred tokens."""
    with tempfile.TemporaryDirectory() as d:
        try:
            p = subprocess.run(["claude", "-p", "Reply with the single word: ok", "--output-format", "json",
                                "--model", model, "--setting-sources", "project", "--no-session-persistence",
                                "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}'],
                               cwd=d, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        except subprocess.TimeoutExpired:
            return False
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        return False
    return p.returncode == 0 and not out.get("is_error", True)


def wait_for_reset(reset: float | None, attempt: int) -> None:
    """Wait out a usage limit by probing every 5 min; resume as soon as a probe gets through.
    The reported reset time is only logged: probes catch early resets, and a late one never retries a full session."""
    when = f"reported reset {datetime.fromtimestamp(reset):%H:%M}" if reset else "no reset time reported"
    print(f"[{time.strftime('%H:%M')}] usage limit hit ({when}); probing every {PROBE_EVERY_S // 60} min "
          f"(attempt {attempt})", flush=True)
    while True:
        time.sleep(PROBE_EVERY_S)
        if usage_available():
            print(f"[{time.strftime('%H:%M')}] usage is back (probe ok); resuming", flush=True)
            return


def run_one(task: dict, arm: str, model: str, max_usd: float, dry: bool, server_env: dict | None = None) -> dict:
    repo = (REPOS / task["repo"]).resolve()
    RESULTS.mkdir(exist_ok=True)
    extra, tools = arm_config(arm, repo, RESULTS, server_env)
    deny = DENY + (["Grep", "Glob"] if arm == "codectx-only" else [])
    env = None
    index_s = 0.0
    if arm == "graphify":
        deny = [d for d in deny if d != "Bash"]
        env = {**os.environ, "PATH": str(GRAPHIFY_BIN) + os.pathsep + os.environ.get("PATH", "")}
        if not dry:
            repo, index_s = prepare_graphify(repo)
    if arm.startswith("codectx") and not dry:
        # Build index + body cache outside the session, in a child process so its memory is freed afterwards
        # (in-process this runner grew to ~800 MB over a job, which blocked running workers in parallel).
        t_idx = time.perf_counter()
        warm = "from lodemap.engine import Engine; import sys; Engine(sys.argv[1], refresh_interval=0).ask('warm up')"
        subprocess.run([sys.executable, "-c", warm, str(repo)], env={**os.environ, "PYTHONPATH": str(ROOT),
                       "LODEMAP_MEMORY": "0"}, capture_output=True, timeout=1800)
        index_s = round(time.perf_counter() - t_idx, 1)
    prompt = PROMPT.format(question=task["question"], answer_format=task["answer_format"])
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--model", model, "--setting-sources", "project", "--no-session-persistence",
           "--max-budget-usd", str(max_usd),
           "--allowedTools", ",".join(tools), "--disallowedTools", ",".join(deny), *extra]
    if dry:
        return {"cmd": cmd, "cwd": str(repo)}
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800)
    wall = time.perf_counter() - t0
    tdir = RESULTS / "transcripts"
    tdir.mkdir(exist_ok=True)
    transcript = tdir / f"{task['id'].replace('/', '__')}__{arm}__{int(time.time())}.jsonl"
    transcript.write_text(proc.stdout, encoding="utf-8")
    tool_calls: dict[str, int] = {}
    tool_result_chars = 0
    result: dict = {}
    mcp_status = None
    bash_cmds: list[str] = []
    rate_limited, resets_at = False, None
    for line in proc.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            mcp_status = {s.get("name"): s.get("status") for s in ev.get("mcp_servers", [])}
        elif ev.get("type") == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "tool_use":
                    tool_calls[c["name"]] = tool_calls.get(c["name"], 0) + 1
                    if c["name"] == "Bash":
                        bash_cmds.append(str(c.get("input", {}).get("command", ""))[:200])
        elif ev.get("type") == "user":
            for c in ev.get("message", {}).get("content", []) if isinstance(ev.get("message", {}).get("content"), list) else []:
                if c.get("type") == "tool_result":
                    body = c.get("content")
                    tool_result_chars += len(json.dumps(body)) if not isinstance(body, str) else len(body)
        elif ev.get("type") == "rate_limit_event":
            info = ev.get("rate_limit_info", {})
            if info.get("status") == "rejected":
                rate_limited, resets_at = True, info.get("resetsAt") or resets_at
        elif ev.get("type") == "result":
            result = ev
    usage = result.get("usage", {})
    if result.get("is_error", True) or proc.returncode:
        hit, when = limit_reset(result.get('result', '') + chr(10) + proc.stderr[-4000:])
        rate_limited, resets_at = rate_limited or hit, resets_at or when
    transient = (not rate_limited and (result.get("is_error", True) or proc.returncode)
                 and bool(OVERLOADED.search(result.get('result', '') + chr(10) + proc.stderr[-4000:])))
    return {
        "limited": rate_limited, "resets_at": resets_at, "transient": transient,
        "task": task["id"], "arm": arm, "model": model, "wall_s": round(wall, 1), "index_s": index_s,
        "exit": proc.returncode, "is_error": result.get("is_error", True),
        "num_turns": result.get("num_turns"), "cost_usd": result.get("total_cost_usd"),
        "input": usage.get("input_tokens", 0), "cache_write": usage.get("cache_creation_input_tokens", 0),
        "cache_read": usage.get("cache_read_input_tokens", 0), "output": usage.get("output_tokens", 0),
        "model_usage": result.get("modelUsage"), "tool_calls": tool_calls, "mcp": mcp_status, "bash": bash_cmds,
        "tool_result_chars": tool_result_chars, "answer": result.get("result", ""),
        "stderr": proc.stderr[-2000:] if proc.returncode else "", "transcript": str(transcript),
    }


class LimitReached(Exception):
    """Raised instead of waiting when LODEMAP_BENCH_ON_LIMIT=exit (lets a caller hand the job over)."""

    def __init__(self, resets_at: float | None):
        super().__init__(f"usage limit reached; resets at {resets_at}")
        self.resets_at = resets_at


def run_with_retry(task: dict, arm: str, model: str, max_usd: float, server_env: dict | None = None) -> dict:
    """run_one, waiting out usage limits and retrying transient API errors (up to 5 times)."""
    attempt = 0
    while True:
        attempt += 1
        r = run_one(task, arm, model, max_usd, False, server_env)
        if r["limited"]:
            if os.environ.get("LODEMAP_BENCH_ON_LIMIT") == "exit":
                raise LimitReached(r["resets_at"])
            wait_for_reset(r["resets_at"], attempt)
            continue
        if r["transient"] and attempt <= 5:
            print(f"transient API error; retrying in 60s (attempt {attempt})", flush=True)
            time.sleep(60)
            continue
        return r


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks")
    ap.add_argument("--arms", default="vanilla,codectx")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--run-offset", type=int, default=0, help="number runs from N (lets a run be split across jobs)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start", type=int, default=0, help="skip the first N tasks")
    ap.add_argument("--max-usd", type=float, default=1.0, help="per-run budget cap")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    tasks = [json.loads(l) for l in open(a.tasks, encoding="utf-8") if l.strip()]
    tasks = tasks[a.start:]
    if a.limit:
        tasks = tasks[:a.limit]
    arms = a.arms.split(",")
    out = Path(a.out or RESULTS / f"{Path(a.tasks).stem}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    if a.dry_run:
        r = run_one(tasks[0], arms[-1], a.model, a.max_usd, True)
        print(json.dumps(r, indent=1))
        n = len(tasks) * len(arms) * a.runs
        print(f"{n} runs; worst-case spend {n * a.max_usd:.2f} USD (cap {a.max_usd}/run)")
        return
    RESULTS.mkdir(exist_ok=True)
    # Resume: skip (task, arm, run) cells already recorded in the output file.
    done = set()
    if out.exists():
        for line in open(out, encoding="utf-8"):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not r.get("limited"):
                done.add((r["task"], r["arm"], r.get("run", 0)))
    if done:
        print(f"resuming: {len(done)} sessions already recorded in {out}", flush=True)
    for run in range(a.run_offset, a.run_offset + a.runs):
        for task in tasks:
            order = list(arms)
            random.Random(f"{task['id']}/{run}").shuffle(order)  # randomize order: prompt-cache warmth bias
            for arm in order:
                if (task["id"], arm, run) in done:
                    continue
                r = run_with_retry(task, arm, a.model, a.max_usd)
                r["run"] = run
                # Reopen per row: a `git pull --rebase` replaces this file (new inode) whenever
                # the remote moved, and a handle held across that keeps appending to the deleted copy.
                with open(out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(r) + "\n")
                tot = r["input"] + r["cache_write"] + r["cache_read"] + r["output"]
                print(f"{task['id']} [{arm}] turns={r['num_turns']} tokens={tot} "
                      f"cost=${r['cost_usd']} {r['wall_s']}s tools={r['tool_calls']}", flush=True)
    print(f"wrote {out}")


if __name__ == "__main__":
    try:
        main()
    except LimitReached as e:  # LODEMAP_BENCH_ON_LIMIT=exit: progress is saved; exit code 75 = limit
        print(f"stopping: {e}", flush=True)
        sys.exit(75)
