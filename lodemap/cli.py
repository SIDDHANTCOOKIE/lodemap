"""Command line: lodemap [--root DIR] {index,ask,find,outline,show,refs,serve,mcp-config,install,uninstall,doctor,prune}."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .engine import DEFAULT_BUDGET, SHOW_BUDGET, Engine
from .render import est_tokens


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="lodemap")
    ap.add_argument("--root", default=None, help="project folder (default: the current directory)")
    ap.add_argument("--tokens", action="store_true", help="print the estimated token cost to stderr")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("index")
    p = sub.add_parser("ask"); p.add_argument("question")
    p = sub.add_parser("find"); p.add_argument("query"); p.add_argument("--page", type=int, default=1)
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p = sub.add_parser("outline"); p.add_argument("path"); p.add_argument("--page", type=int, default=1)
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p = sub.add_parser("show"); p.add_argument("target"); p.add_argument("--budget", type=int, default=SHOW_BUDGET)
    p = sub.add_parser("refs"); p.add_argument("name"); p.add_argument("--depth", type=int, default=1)
    p.add_argument("--page", type=int, default=1); p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p = sub.add_parser("map", help="repo architecture overview in under 1k tokens")
    p.add_argument("path", nargs="?", default=""); p.add_argument("--budget", type=int, default=900)
    p = sub.add_parser("graph", help="write an offline interactive graph.html and report.md")
    p.add_argument("--out", default=""); p.add_argument("--max-nodes", type=int, default=300)
    sub.add_parser("serve")
    sub.add_parser("mcp-config", help="print an MCP config JSON for claude --mcp-config")
    from .install import NAMES
    for name, hlp in (("install", "register the MCP server with a coding agent (auto-detects if omitted)"),
                      ("uninstall", "remove only the lodemap entry from an agent's config")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("agent", nargs="?", choices=NAMES, metavar="AGENT", help=", ".join(NAMES))
        p.add_argument("--global", dest="glob", action="store_true", help="user-level config instead of the repo's")
        p.add_argument("--root", default=argparse.SUPPRESS, help="repo root (default: cwd)")
        p.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")
        if name == "uninstall":
            p.add_argument("--purge", action="store_true",
                           help="also delete the index and memory lodemap stored for this repo")
        if name == "install":
            p.add_argument("--all", dest="yes", action="store_true",
                           help="set up every detected agent without asking")
            p.add_argument("--uvx", metavar="SPEC", help="launch via `uvx --from SPEC lodemap serve` "
                           "(SPEC: a VCS URL, local path or requirement) instead of this Python")
    sub.add_parser("doctor", help="check python, grammars, server startup and configured agents")
    p = sub.add_parser("prune", help="delete stored indexes and memory whose folder no longer exists")
    p.add_argument("--dry-run", action="store_true", help="list what would be deleted, delete nothing")
    p = sub.add_parser("memory", help="list or clear the local learned map and notes")
    p.add_argument("action", choices=("list", "clear")); p.add_argument("what", nargs="?", default="all")
    a = ap.parse_args(argv)
    named_root = a.root is not None
    a.root = a.root or os.getcwd()

    if a.cmd == "memory":
        from .memory import main as memory_main
        memory_main(["--root", a.root, a.action, a.what])
        return

    if a.cmd == "prune":
        from . import state
        gone = state.prune(a.dry_run)
        for d in gone:
            print(f"{'would delete' if a.dry_run else 'deleted'} {d}")
        print(f"{len(gone)} stale entr{'y' if len(gone) == 1 else 'ies'} under {state.home()}")
        return

    if a.cmd in ("install", "uninstall", "doctor"):
        from . import install as ins
        root = Path(a.root)
        if a.cmd == "doctor":
            sys.exit(ins.doctor(root))
        rc = ins.run(a.cmd, a.agent, root, a.glob, a.dry_run, getattr(a, "uvx", None), yes=getattr(a, "yes", False))
        if getattr(a, "purge", False):
            from . import state
            for d in state.purge(root, a.dry_run):
                print(f"{'would delete' if a.dry_run else 'deleted'} {d}")
        sys.exit(rc)

    if a.cmd == "serve":
        from .server import main as serve
        serve([a.root] if named_root else [])  # unnamed: the server checks its working directory is a project
        return
    if a.cmd == "mcp-config":
        from .install import server_command
        command = server_command(Path(os.path.abspath(a.root)))
        cfg = {"mcpServers": {"lodemap": {"command": command[0], "args": command[1:]}}}
        print(json.dumps(cfg, indent=2))
        return

    eng = Engine(a.root, refresh_interval=0)
    if a.cmd == "index":
        t = time.perf_counter()
        st = eng.index.refresh()
        n_sym, = eng.index.db.execute("SELECT COUNT(*) FROM symbols").fetchone()
        n_ref, = eng.index.db.execute("SELECT COUNT(*) FROM refs").fetchone()
        print(f"{st['files']} files, {st['parsed']} parsed, {st['removed']} removed, "
              f"{n_sym} symbols, {n_ref} refs in {time.perf_counter() - t:.1f}s")
        return
    if a.cmd == "graph":
        from .viz import export_html
        eng.index.refresh()
        res = export_html(eng.index, a.out or str(eng.index.state_dir / "graph.html"), a.max_nodes)
        print(f"{res['html']} ({res['nodes']} nodes, {res['edges']} edges)")
        print(res["report"])
        return
    if a.cmd == "map":
        from .overview import area_map, repo_map
        eng.index.refresh()
        out = area_map(eng.index, a.path, a.budget) if a.path.strip(" ./") else repo_map(eng.index, a.budget)
    elif a.cmd == "ask":
        out = eng.ask(a.question)
    elif a.cmd == "find":
        out = eng.find(a.query, budget=a.budget, page=a.page)
    elif a.cmd == "outline":
        out = eng.outline(a.path, budget=a.budget, page=a.page)
    elif a.cmd == "show":
        out = eng.show(a.target, budget=a.budget)
    else:
        out = eng.refs(a.name, budget=a.budget, page=a.page, depth=a.depth)
    sys.stdout.reconfigure(encoding="utf-8")
    print(out)
    if a.tokens:
        print(f"[~{est_tokens(out)} tokens est]", file=sys.stderr)


if __name__ == "__main__":
    main()
