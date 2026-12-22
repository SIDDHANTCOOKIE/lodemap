"""Terse, budgeted, line-based output.

Every result line carries an exact line range so the agent never has to re-read
a file just to locate something. Output is cut by rank to a hard token budget.
"""
from __future__ import annotations

from dataclasses import dataclass, field

CHARS_PER_TOKEN = 3.2  # conservative for code; calibrate with bench/count_tokens.py


def est_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


@dataclass
class Item:
    """One ranked result: a line under a file header. `extra` lines follow it."""
    path: str
    sort_line: int
    text: str
    extra: list[str] = field(default_factory=list)

    def cost(self) -> int:
        return est_tokens(self.text) + sum(est_tokens(e) for e in self.extra) + 1


def pack(items: list[Item], budget: int, page: int = 1, header: str = "") -> str:
    """Greedily pack ranked items into pages of `budget` tokens; render page `page`.

    Items keep rank order for selection, then are grouped by file (files ordered by
    their best-ranked item) and sorted by line inside a file.
    """
    pages: list[list[Item]] = []
    cur: list[Item] = []
    used = est_tokens(header)
    files: set[str] = set()
    for it in items:
        c = it.cost() + (0 if it.path in files else est_tokens(it.path) + 1)
        if cur and used + c > budget:
            pages.append(cur)
            cur, used, files = [], est_tokens(header), set()
            c = it.cost() + est_tokens(it.path) + 1
        cur.append(it)
        files.add(it.path)
        used += c
    if cur:
        pages.append(cur)
    if not pages:
        return (header + "\n" if header else "") + "no results"
    page = max(1, min(page, len(pages)))
    chosen = pages[page - 1]
    order: list[str] = []
    by_file: dict[str, list[Item]] = {}
    for it in chosen:
        if it.path not in by_file:
            order.append(it.path)
            by_file[it.path] = []
        by_file[it.path].append(it)
    out = [header] if header else []
    for p in order:
        out.append(p)
        for it in sorted(by_file[p], key=lambda i: i.sort_line):
            out.append("  " + it.text)
            out.extend("    " + e for e in it.extra)
    remaining = sum(len(pg) for pg in pages[page:])
    if remaining:
        out.append(f"+{remaining} more (page={page + 1})")
    return "\n".join(out)


def clip(text: str, n: int) -> str:
    text = text.strip()
    return text if len(text) <= n else text[: n - 1] + "…"
