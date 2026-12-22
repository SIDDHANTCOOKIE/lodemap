"""MCP stdio server exposing ask / map / find / outline / show / refs (plus remember / recall when memory is on).

Kept deliberately small: a ~70-token instruction string and short tool
descriptions, no hooks, no nudges.
"""
from __future__ import annotations

import os
import sys
import time

from mcp.server import MCPServer

from .engine import Engine

INSTRUCTIONS = (
    "Local code search over this repo, always fresh. Start with ask(<the question in your own words>): "
    "it searches locally and returns ranked locations with the relevant code lines, often enough to "
    "answer. Then show/refs/outline for detail. Results carry exact path:line, so you rarely need Read."
)


# Claude Code defers MCP tools behind ToolSearch by default, so agents never see them.
# A few small tools are cheap enough to load up front.
ALWAYS_LOAD = {"anthropic/alwaysLoad": True}
LOOKUP_NUDGE = 8  # after this many lookups for one request, results remind the agent to wrap up
LOOKUP_STOP = 14  # past this, the reminder becomes firm
IDLE_RESET = 120.0  # seconds without a lookup: the agent has moved on to another request


class Brake:
    """Counts lookups for the request in progress. A server lives as long as the agent session, which
    can span many requests, so the count (and the engine's record of what it has already shown) starts
    over after a pause: the server cannot see user messages, but a gap this long means a new one."""

    def __init__(self, engine: Engine, idle: float | None = None, clock=time.monotonic):
        self.engine, self.clock = engine, clock
        self.idle = float(os.environ.get("LODEMAP_IDLE_RESET", IDLE_RESET)) if idle is None else idle
        self.calls, self.last = 0, None

    def __call__(self, text: str) -> str:
        """Long sessions re-read their whole context every turn; past a point, say so (once per call, one line)."""
        now = self.clock()
        if self.last is not None and now - self.last >= self.idle:
            self.calls = 0
            self.engine.new_request()
        self.last = now
        self.calls += 1
        if self.calls <= LOOKUP_NUDGE:
            return text
        if self.calls > LOOKUP_STOP:
            return f"[lookup {self.calls}: stop searching and answer now with your best candidates]\n" + text
        return f"[lookup {self.calls}: if your best candidates already answer the question, answer now]\n" + text


def build(root: str) -> MCPServer:
    engine = Engine(root)
    mcp = MCPServer("lodemap", instructions=INSTRUCTIONS)
    brake = Brake(engine)

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Where is this handled / which code does X? "
                          "Pass a full natural-language question (paste error text, names, behaviour). Returns "
                          "the most likely file::function locations with focused code excerpts.")
    def ask(question: str) -> str:
        return brake(engine.ask(question))

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Repo architecture in under 1k tokens: layout, "
                          "entry points, hub symbols, module purposes, cross-area deps. path= zooms into a directory.")
    def map(path: str = "") -> str:
        from .overview import area_map, repo_map
        engine._fresh()
        return brake(area_map(engine.index, path) if path.strip(" ./") else repo_map(engine.index))

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Ranked symbols matching words or an identifier, with path, line range and signature. "
                          "Top hits list callers (by:) and callees (calls:).")
    def find(query: str, page: int = 1) -> str:
        return brake(engine.find(query, page=page))

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Signatures and line ranges of every symbol in a file, or files with their "
                          "top-level names for a directory ('.' for the repo root).")
    def outline(path: str, page: int = 1) -> str:
        return brake(engine.outline(path, page=page))

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Source of a symbol (name or Class.method), a file, or path:start-end. "
                          "Large bodies fold nested members to their signature line.")
    def show(target: str, fresh: bool = False) -> str:
        return brake(engine.show(target, fresh=fresh))

    # No standalone text-search tool: in the v6 run agents used it like grep instead of ask (2.45 calls/session,
    # ask fell from 1.23 to 0.42) and sessions got ~40% more expensive. refs keeps a text fallback.
    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Call/reference sites of a name: path, line, enclosing symbol, code. "
                          "depth=2 adds callers of those callers (impact analysis).")
    def refs(name: str, depth: int = 1, page: int = 1) -> str:
        return brake(engine.refs(name, page=page, depth=depth))

    if engine.memory is None:  # memory is experimental and off by default: its tools are not even listed
        return mcp

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Save a project note (convention, decision) "
                          "locally for later sessions; paths ties it to files.")
    def remember(note: str, paths: list[str] = []) -> str:  # noqa: B006 (copied per call)
        return engine.remember(note, paths)

    @mcp.tool(structured_output=False, meta=ALWAYS_LOAD, description="Notes and past answers (file::symbol) "
                          "remembered from earlier sessions about a topic.")
    def recall(query: str) -> str:
        return engine.recall(query)

    return mcp


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    root = argv[0] if argv else os.environ.get("LODEMAP_ROOT")
    if not root:
        # No folder named: the agent started us in the project it opened. If it started us somewhere
        # that cannot be a project, stop rather than index the user's whole home folder or disk.
        root = os.getcwd()
        here = os.path.realpath(root)
        if here == os.path.realpath(os.path.expanduser("~")) or os.path.dirname(here) == here:
            sys.exit(f"lodemap: started in {here}, which is not a project folder. Pass the project path "
                     "(`lodemap --root PATH serve`) or set LODEMAP_ROOT.")
    build(root).run("stdio")


if __name__ == "__main__":
    main()
