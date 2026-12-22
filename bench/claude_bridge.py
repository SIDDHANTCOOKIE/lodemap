"""Minimal OpenAI-compatible /v1/chat/completions endpoint backed by `claude -p`.

Lets memory systems that expect an OpenAI-style LLM (Mem0 OSS, self-hosted Supermemory)
use the user's Claude Code plan instead of an API key or a local model. Light on the
machine: one `claude -p` subprocess per request, no model weights loaded locally.

usage: python bench/claude_bridge.py --port 8765 --model haiku
       then point the memory system at OPENAI_BASE_URL=http://127.0.0.1:8765/v1
Every call is appended to bench/results/bridge-usage.jsonl (or --log) so the memory
system's own token spend is counted in the benchmark.

Supported request shapes: plain chat, response_format json_object / json_schema (the reply
is reduced to one JSON value, re-asked once if it does not parse), and tools / tool_choice
(the model answers {"tool_calls": [...]}, returned as OpenAI tool_calls). Prior assistant
tool_calls and role=tool messages are rendered into the transcript.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOG = Path(__file__).resolve().parent / "results" / "bridge-usage.jsonl"
# Neutral cwd for `claude -p`: no project CLAUDE.md, settings or MCP config gets picked up.
WORKDIR = Path(tempfile.gettempdir()) / "claude-bridge"  # fixed name: no new dir per bridge start
WORKDIR.mkdir(exist_ok=True)
_lock = threading.Lock()

JSON_ONLY = "\n\nReply with a single valid JSON object only: no prose, no explanation, no code fences."


def _text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return "\n".join(p.get("text", "") for p in c if isinstance(p, dict))
    return str(c or "")


def render(body: dict) -> tuple[str, str, str]:
    """Flatten an OpenAI chat request into (system prompt, user prompt, expected reply kind).

    kind is "tools", "json" or "text".
    """
    messages = body.get("messages", [])
    system = "\n\n".join(_text(m) for m in messages if m.get("role") == "system")
    convo = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        text = _text(m)
        if role == "assistant" and m.get("tool_calls"):
            calls = [{"name": c["function"]["name"], "arguments": c["function"].get("arguments")}
                     for c in m["tool_calls"] if c.get("function")]
            text = (text + "\n" if text else "") + json.dumps({"tool_calls": calls})
        elif role == "tool":
            role = f"tool result {m.get('tool_call_id', '')}".strip()
        convo.append(f"[{role}]\n{text}")
    turns = [m for m in messages if m.get("role") != "system"]
    # A single user turn is passed as-is; role tags only help when there is a dialogue.
    prompt = _text(turns[0]) if len(turns) == 1 and turns[0].get("role") == "user" else "\n\n".join(convo)
    tools = body.get("tools") or []
    choice = body.get("tool_choice", "auto")
    rf = body.get("response_format") or {}
    if tools and choice != "none":
        spec = json.dumps([t.get("function", t) for t in tools])
        if isinstance(choice, dict):
            must = f'You must call the function "{choice.get("function", {}).get("name")}".'
        elif choice == "required":
            must = "You must call at least one function."
        else:
            must = ('If no function applies, reply with {"tool_calls": [], "content": "<your answer>"}.')
        prompt += ("\n\nAvailable functions (JSON schema): " + spec +
                   '\n\nTo call functions, reply with ONLY a JSON object {"tool_calls": [{"name": "<function>", '
                   '"arguments": {...}}]} with arguments matching the schema. ' + must + JSON_ONLY)
        return system, prompt, "tools"
    if rf.get("type") == "json_schema":
        schema = (rf.get("json_schema") or {}).get("schema")
        prompt += "\n\nThe JSON must match this schema: " + json.dumps(schema) + JSON_ONLY
        return system, prompt, "json"
    if rf.get("type") == "json_object":
        return system, prompt + JSON_ONLY, "json"
    return system, prompt, "text"


def call_claude(system: str, prompt: str, model: str) -> tuple[str, dict]:
    cmd = ["claude", "-p", "--output-format", "json", "--model", model, "--setting-sources", "project",
           "--no-session-persistence", "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    sys_file = None
    if system:
        # Mem0's extraction prompt is ~34k chars, over the Windows command-line limit: pass it as a file.
        fd, sys_file = tempfile.mkstemp(suffix=".txt", dir=WORKDIR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(system)
        cmd += ["--system-prompt-file", sys_file]
    out: dict = {}
    try:
        for attempt in range(1, 4):
            proc = subprocess.run(cmd, input=prompt, cwd=WORKDIR, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=600)
            try:
                out = json.loads(proc.stdout)
            except json.JSONDecodeError:
                out = {"is_error": True, "result": proc.stdout[-500:] + proc.stderr[-500:]}
            if not out.get("is_error"):
                return out.get("result", ""), out
            time.sleep(10 * attempt)
        return "", out
    finally:
        if sys_file:
            os.unlink(sys_file)


def extract_json(text: str):
    """First JSON object/array in a reply (tolerates code fences and surrounding prose); None if none."""
    s = text.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(s):
        if ch in "{[":
            try:
                return dec.raw_decode(s, i)[0]
            except json.JSONDecodeError:
                continue
    return None


def tool_calls_from(parsed) -> list[dict] | None:
    """Normalize {"tool_calls": [...]}, a bare list, or one {"name", "arguments"} object."""
    if isinstance(parsed, dict) and "tool_calls" in parsed:
        calls = parsed["tool_calls"]
    elif isinstance(parsed, dict) and "name" in parsed:
        calls = [parsed]
    elif isinstance(parsed, list):
        calls = parsed
    else:
        return None
    out = []
    for c in calls if isinstance(calls, list) else []:
        if not isinstance(c, dict):
            continue
        fn = c.get("function") if isinstance(c.get("function"), dict) else c
        name = fn.get("name")
        args = fn.get("arguments", fn.get("parameters", {}))
        if isinstance(args, str):
            args = extract_json(args) or {}
        if name:
            out.append({"id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)}})
    return out


class Handler(BaseHTTPRequestHandler):
    model = "haiku"
    log = LOG

    def log_message(self, *args) -> None:  # keep stdout quiet
        pass

    def do_GET(self) -> None:
        self._send(200, {"object": "list", "data": [{"id": self.model, "object": "model"}]})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if not self.path.rstrip("/").endswith("chat/completions"):
            self._send(404, {"error": {"message": f"unsupported path {self.path}"}})
            return
        system, prompt, kind = render(body)
        t0 = time.time()
        metas = []
        message: dict = {"role": "assistant", "content": ""}
        finish, parsed_ok = "stop", kind == "text"
        for attempt in range(2):  # one re-ask if a JSON / tool reply does not parse
            text, meta = call_claude(system, prompt if not attempt else prompt +
                                     "\n\nYour previous reply was not valid JSON. " + JSON_ONLY.strip(), self.model)
            metas.append(meta)
            if meta.get("is_error"):
                break
            message = {"role": "assistant", "content": text}
            if kind == "text":
                break
            parsed = extract_json(text)
            if kind == "json" and parsed is not None:
                message["content"] = json.dumps(parsed)
                parsed_ok = True
                break
            if kind == "tools" and parsed is not None:
                calls = tool_calls_from(parsed)
                if calls is not None:
                    parsed_ok = True
                    if calls:
                        message = {"role": "assistant", "content": None, "tool_calls": calls}
                        finish = "tool_calls"
                    else:
                        content = parsed.get("content") if isinstance(parsed, dict) else None
                        message["content"] = content if isinstance(content, str) else text
                    break
        usage = {k: sum((m.get("usage") or {}).get(f, 0) for m in metas) for k, f in (
            ("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_input_tokens"),
            ("cache_write", "cache_creation_input_tokens"))}
        with _lock:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": t0, "secs": round(time.time() - t0, 1), "model": self.model,
                                    "kind": kind, "calls": len(metas), "parsed": parsed_ok,
                                    "error": bool(metas[-1].get("is_error")), **usage,
                                    "cost_usd": round(sum(m.get("total_cost_usd") or 0 for m in metas), 6),
                                    "prompt_chars": len(system) + len(prompt)}) + "\n")
        if metas[-1].get("is_error"):
            self._send(502, {"error": {"message": f"claude -p failed: {str(metas[-1].get('result'))[:300]}"}})
            return
        prompt_tokens = usage["input"] + usage["cache_read"] + usage["cache_write"]
        self._send(200, {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion", "created": int(t0),
            "model": self.model, "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": usage["output"],
                      "total_tokens": prompt_tokens + usage["output"]},
        })

    def _send(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--log", default=str(LOG), help="usage log (jsonl, one line per request)")
    a = ap.parse_args()
    Handler.model = a.model
    Handler.log = Path(a.log)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"claude bridge on http://127.0.0.1:{a.port}/v1 (model {a.model}, log {a.log})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
