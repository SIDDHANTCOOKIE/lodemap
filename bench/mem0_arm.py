"""Mem0 OSS competitor arm: emulates Mem0's Claude Code plugin at harness level.

Mem0's own Claude Code plugin is cloud-only. Per its docs (docs.mem0.ai/integrations/claude-code)
it captures user messages, Claude's answers and changed files, flushes them to Mem0 with add()
when the session ends, and on the first prompt of a new session searches with that prompt and
injects up to five memories. We do the same with Mem0 OSS (Apache-2.0, `pip install mem0ai`):
  after a session   memory.add([user prompt, final answer + compact tool summary], user_id=repo)
  before the next   memory.search(next prompt, top_k=5) -> <mem0-memories> block before the prompt

Mem0's internal LLM is Claude haiku through bench/claude_bridge.py (the user's plan, no API key).
Embeddings: fastembed ONNX BAAI/bge-small-en-v1.5 (no torch). Vector store: embedded Qdrant on disk
(Mem0's default store, already a required dependency, and the only embedded store that gets Mem0's
BM25 keyword channel), or FAISS with --store faiss. Entity boosts and BM25 lemmas use spaCy
en_core_web_sm (mem0ai[nlp]). Every add/search records Mem0 latency and the bridge's hidden tokens/cost.

Mem0 lives in its own venv (bench/.venv-mem0). This file is both the worker (run with that venv,
one process per operation, state in --dir) and the client imported by run_memory.py.

usage:
  python bench/mem0_arm.py selftest            # starts a bridge, tiny add + search, prints stats
  bench/.venv-mem0/Scripts/python bench/mem0_arm.py add|search --dir D --base-url URL < op.json
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
MEM0_VENV = Path(os.environ.get("LODEMAP_MEM0_VENV") or HERE / ".venv-mem0")
MEM0_PY = MEM0_VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
EMBED_MODEL, EMBED_DIMS = "BAAI/bge-small-en-v1.5", 384
SUMMARY_CHARS = 1500  # cap on the tool-activity summary added with each session


# ---------------------------------------------------------------- worker (runs in .venv-mem0)

def peak_rss_mb() -> float:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        gpmi = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        gpmi.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        gpmi(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return round(c.PeakWorkingSetSize / 2**20, 1)
    import resource
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def make_memory(store_dir: Path, base_url: str, model: str, store: str):
    store_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MEM0_TELEMETRY", "False")
    os.environ["MEM0_DIR"] = str(store_dir)
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(MEM0_VENV / "fastembed_cache"))
    from mem0 import Memory
    vs = ({"path": str(store_dir / "qdrant"), "on_disk": True} if store == "qdrant"
          else {"path": str(store_dir / "faiss")})
    return Memory.from_config({
        "llm": {"provider": "openai", "config": {"model": model, "api_key": "claude-bridge",
                                                 "openai_base_url": base_url}},
        "embedder": {"provider": "fastembed", "config": {"model": EMBED_MODEL, "embedding_dims": EMBED_DIMS}},
        "vector_store": {"provider": store, "config": {"collection_name": "mem0",
                                                       "embedding_model_dims": EMBED_DIMS, **vs}},
        "history_db_path": str(store_dir / "history.db"),
    })


def worker(op: str, a: argparse.Namespace) -> None:
    payload = json.loads(sys.stdin.read() or "{}")
    real_stdout, sys.stdout = sys.stdout, sys.stderr  # Mem0 notices must not corrupt the result line
    t0 = time.perf_counter()
    m = make_memory(Path(a.dir), a.base_url, a.model, a.store)
    init_s = time.perf_counter() - t0
    t1 = time.perf_counter()
    if op == "add":
        res = m.add(payload["messages"], user_id=payload["user_id"])
        out = {"events": [{"event": r.get("event"), "memory": r.get("memory")} for r in res.get("results", [])]}
    else:
        res = m.search(payload["query"], top_k=payload.get("limit", 5), filters={"user_id": payload["user_id"]})
        out = {"memories": [{"memory": r.get("memory"), "score": r.get("score")} for r in res.get("results", [])]}
    out.update(op=op, init_s=round(init_s, 2), op_s=round(time.perf_counter() - t1, 2), peak_rss_mb=peak_rss_mb())
    real_stdout.write(json.dumps(out) + "\n")


# ---------------------------------------------------------------- client (runs in the harness venv)

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bridge:
    """bench/claude_bridge.py on a free port for the duration of a `with` block."""

    def __init__(self, log: Path, model: str = "haiku"):
        self.log, self.model, self.port, self.proc = log, model, free_port(), None
        self.url = f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self) -> "Bridge":
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen([sys.executable, str(HERE / "claude_bridge.py"), "--port", str(self.port),
                                      "--model", self.model, "--log", str(self.log)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen(self.url + "/models", timeout=1).read()
                return self
            except OSError:
                time.sleep(0.1)
        self.__exit__()
        raise RuntimeError("claude bridge did not start")

    def __exit__(self, *exc) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)


def bridge_usage(log: Path, since: int) -> tuple[dict, int]:
    """Sum the bridge log from line `since` on; returns (usage, new line count)."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    tot = {"llm_requests": 0, "claude_calls": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0,
           "cost_usd": 0.0, "unparsed": 0}
    for line in lines[since:]:
        r = json.loads(line)
        tot["llm_requests"] += 1
        tot["claude_calls"] += r.get("calls", 1)
        tot["unparsed"] += not r.get("parsed", True)
        for k in ("input", "output", "cache_read", "cache_write"):
            tot[k] += r.get(k, 0)
        tot["cost_usd"] += r.get("cost_usd") or 0
    tot["cost_usd"] = round(tot["cost_usd"], 6)
    tot["tokens"] = tot["input"] + tot["output"] + tot["cache_read"] + tot["cache_write"]
    return tot, len(lines)


def tool_summary(transcript: str | Path | None) -> str:
    """Compact summary of a session's tool calls from its stream-json transcript."""
    if not transcript or not Path(transcript).exists():
        return ""
    items: list[str] = []
    for line in Path(transcript).read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") != "assistant":
            continue
        for c in ev.get("message", {}).get("content", []):
            if c.get("type") != "tool_use":
                continue
            inp = c.get("input", {})
            arg = inp.get("file_path") or inp.get("pattern") or inp.get("query") or inp.get("symbol") or inp.get("path")
            items.append(f"{c['name'].removeprefix('mcp__')}({arg})" if arg else c["name"])
    s = "; ".join(dict.fromkeys(items))
    return ("Tools used: " + s)[:SUMMARY_CHARS] if s else ""


def inject(memories: list[dict]) -> str:
    """The <mem0-memories> block put before the next session's prompt (empty if nothing recalled)."""
    if not memories:
        return ""
    lines = "\n".join(f"- {m['memory']}" for m in memories)
    return f"<mem0-memories>\nRelevant memories from previous sessions:\n{lines}\n</mem0-memories>\n\n"


class Mem0Arm:
    """One isolated Mem0 store (state_dir) driven through worker subprocesses."""

    def __init__(self, state_dir: Path, bridge: Bridge, store: str = "qdrant", limit: int = 5):
        self.dir, self.bridge, self.store, self.limit = Path(state_dir), bridge, store, limit

    def _op(self, op: str, payload: dict) -> dict:
        _, before = bridge_usage(self.bridge.log, 0)
        t0 = time.perf_counter()
        proc = subprocess.run([str(MEM0_PY), str(Path(__file__).resolve()), op, "--dir", str(self.dir),
                               "--base-url", self.bridge.url, "--model", self.bridge.model, "--store", self.store],
                              input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=1800)
        wall = round(time.perf_counter() - t0, 2)
        hidden, _ = bridge_usage(self.bridge.log, before)
        try:
            out = json.loads(proc.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            out = {"op": op, "error": proc.stderr[-1500:]}
        return {**out, "wall_s": wall, "hidden": hidden}

    def remember(self, user_id: str, question: str, answer: str, transcript: str | Path | None = None) -> dict:
        summary = tool_summary(transcript)
        messages = [{"role": "user", "content": question},
                    {"role": "assistant", "content": answer + (f"\n\n({summary})" if summary else "")}]
        return self._op("add", {"user_id": user_id, "messages": messages})

    def recall(self, user_id: str, query: str) -> tuple[str, dict]:
        r = self._op("search", {"user_id": user_id, "query": query, "limit": self.limit})
        block = inject(r.get("memories", []))
        r.update(injected_chars=len(block), injected_tokens_est=round(len(block) / 4))
        return block, r


def selftest(a: argparse.Namespace) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="mem0-selftest-"))
    with Bridge(tmp / "bridge.jsonl", a.model) as br:
        arm = Mem0Arm(tmp / "store", br, a.store)
        add = arm.remember("demo-repo", "Where is the retry logic for HTTP requests implemented?",
                           "The retry logic lives in src/net/client.py::send_with_retry, which wraps "
                           "urllib3.Retry with exponential backoff (max 5 attempts).\n"
                           "ANSWER: src/net/client.py::send_with_retry")
        print("add:", json.dumps(add, indent=1))
        block, s = arm.recall("demo-repo", "Change the backoff factor used when HTTP requests are retried")
        print("search:", json.dumps(s, indent=1))
        print(block)
    print(f"state in {tmp}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("op", choices=["add", "search", "selftest"])
    ap.add_argument("--dir", default="")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--store", default="qdrant", choices=["qdrant", "faiss"])
    a = ap.parse_args()
    if a.op == "selftest":
        selftest(a)
    else:
        worker(a.op, a)


if __name__ == "__main__":
    main()
