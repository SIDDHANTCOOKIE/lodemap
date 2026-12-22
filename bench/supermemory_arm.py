"""Supermemory arm for the two-session memory benchmark, as its Claude Code plugin behaves.

Mirrors claude-supermemory's hooks (read from its source): the Stop hook saves the session turn
(user prompt + final answer) as a document in the repo's container; before the next prompt,
the recall hook searches memories (limit 5, similarity threshold 0.55, query = prompt cut to 500
chars) and injects up to 5 bullets of at most 300 characters in a <supermemory-recall> block.

Runs against the self-hosted Supermemory server (closed binary, free "lite" license) on
http://127.0.0.1:6767. Its LLM is Claude haiku through bench/claude_bridge.py, so its hidden
token spend comes from that bridge's log, like the Mem0 arm. The SessionStart profile block is
not emulated: on self-hosted servers it returns empty (claude-supermemory issue #106).

  python bench/supermemory_arm.py selftest
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from mem0_arm import bridge_usage  # noqa: E402

BASE = "http://127.0.0.1:6767"
BRIDGE_LOG = HERE / "results" / "supermemory-bridge.jsonl"
THRESHOLD, LIMIT, QUERY_CHARS, BULLET_CHARS = 0.55, 5, 500, 300
PROCESS_TIMEOUT_S = 900


def _call(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(BASE + path, method=method, headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"{}")


def _lines(log: Path) -> int:
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def inject(memories: list[str]) -> str:
    if not memories:
        return ""
    bullets = "\n".join(f"- {m[:BULLET_CHARS]}" for m in memories[:LIMIT])
    return ("<supermemory-recall>\nRelevant memories from earlier sessions in this project:\n"
            f"{bullets}\n</supermemory-recall>\n\n")


class SupermemoryArm:
    def __init__(self, container: str):
        self.tag = "repo_" + container.replace("/", "_").replace("@", "_")

    def remember(self, user_id: str, question: str, answer: str, transcript=None) -> dict:
        """Stop hook: save the turn, then wait until Supermemory has processed it into memories."""
        before, t0 = _lines(BRIDGE_LOG), time.time()
        doc = _call("POST", "/v3/documents", {"content": f"[user]\n{question}\n\n[assistant]\n{answer}",
                                              "containerTags": [self.tag],
                                              "metadata": {"type": "session_turn", "sm_scope": "personal"}})
        status = doc.get("status")
        while status not in ("done", "failed") and time.time() - t0 < PROCESS_TIMEOUT_S:
            time.sleep(5)
            status = _call("GET", f"/v3/documents/{doc['id']}").get("status")
        hidden, _ = bridge_usage(BRIDGE_LOG, before)
        return {"op": "add", "status": status, "op_s": round(time.time() - t0, 1), "hidden": hidden}

    def recall(self, user_id: str, query: str) -> tuple[str, dict]:
        """Recall hook: memory search with the plugin's parameters; returns (injected block, stats)."""
        t0 = time.time()
        r = _call("POST", "/v4/search", {"q": query[:QUERY_CHARS], "containerTag": self.tag,
                                         "limit": LIMIT, "threshold": THRESHOLD})
        mems = [x["memory"] for x in r.get("results", []) if x.get("similarity", 0) >= THRESHOLD]
        block = inject(mems)
        return block, {"op": "search", "op_s": round(time.time() - t0, 1), "memories": len(mems),
                       "injected_chars": len(block), "injected_tokens_est": round(len(block) / 4),
                       "hidden": {"tokens": 0, "cost_usd": 0.0}}


def selftest() -> None:
    arm = SupermemoryArm(f"selftest-{int(time.time())}")
    print(arm.remember("x", "Where is retry backoff configured?", "In net/retry.py::Backoff.next_delay."))
    print(arm.recall("x", "How long does the client wait between retries?"))


if __name__ == "__main__" and sys.argv[1:2] == ["selftest"]:
    selftest()


class CodectxFactsArm:
    """codectx fact memory, driven the same way as the Supermemory arm: capture the finished session's
    confirmed locations (parsed from its answer, no LLM), and inject related ones before the next session."""

    def __init__(self, state_dir: Path, repo: Path):
        self.dir, self.repo = state_dir, repo
        state_dir.mkdir(parents=True, exist_ok=True)

    def _cli(self, *args: str) -> str:
        import os, subprocess
        self.dir.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "LODEMAP_MEMORY": "1", "LODEMAP_MEMORY_DIR": str(self.dir),
               "PYTHONPATH": str(HERE.parent), "PYTHONIOENCODING": "utf-8"}
        p = subprocess.run([sys.executable, "-m", "lodemap.memory", "--root", str(self.repo), *args],
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=600)
        return p.stdout

    def remember(self, user_id: str, question: str, answer: str, transcript=None) -> dict:
        t0 = time.time()
        self.dir.mkdir(parents=True, exist_ok=True)  # the runner wipes the pair's state dir before session A
        (self.dir / "req.txt").write_text(question, encoding="utf-8")
        (self.dir / "ans.txt").write_text(answer, encoding="utf-8")
        n = self._cli("capture", str(self.dir / "req.txt"), str(self.dir / "ans.txt")).strip()
        return {"op": "capture", "facts": n, "op_s": round(time.time() - t0, 1),
                "hidden": {"tokens": 0, "cost_usd": 0.0}}

    def recall(self, user_id: str, query: str) -> tuple[str, dict]:
        t0 = time.time()
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "q.txt").write_text(query, encoding="utf-8")
        block = self._cli("facts", str(self.dir / "q.txt"))
        return block, {"op": "facts", "op_s": round(time.time() - t0, 1), "injected_chars": len(block),
                       "injected_tokens_est": round(len(block) / 4), "hidden": {"tokens": 0, "cost_usd": 0.0}}
