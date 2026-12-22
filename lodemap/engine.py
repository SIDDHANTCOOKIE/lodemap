"""The four agent-facing operations: find, outline, show, refs.

Progressive disclosure: `find`/`outline` return signatures with exact line ranges,
`show` returns a body only when asked, and large classes are collapsed to member
signatures. `show` remembers what this session has already seen (cross-call dedupe).
Across sessions, memory.py learns which locations answered which `ask` (see there).
"""
from __future__ import annotations

import os
import re
import time
from collections import Counter, defaultdict

from . import memory as mem
from .index import Index
from .render import Item, clip, est_tokens, pack
from .search import Searcher

DEFAULT_BUDGET = 600
SHOW_BUDGET = 2500
MAX_HITS = 40
SHOWN_TTL = 600.0  # seconds a body counts as "already shown": after that the agent may have lost it (compaction)


def _is_test(qname: str) -> bool:
    return qname.lower().startswith("test") or ".test" in qname.lower()


class Engine:
    def __init__(self, root: str, refresh_interval: float = 2.0):
        self.index = Index(root)
        self.refresh_interval = refresh_interval
        self._searcher: Searcher | None = None
        self._searcher_gen = -1
        self.shown: dict[tuple[str, int, int], tuple[str, float]] = {}  # (path, start, end) -> (file hash, when)
        self._asker = None
        self.memory = None
        if mem.enabled():
            try:
                self.memory = mem.Memory(self.index.root, self.index)
            except Exception:  # unwritable dir, corrupt db: run without memory
                self.memory = None

    def new_request(self) -> None:
        """Forget what this session has been shown: the agent started on something else (or was idle long
        enough that its context may have been cleared or compacted)."""
        self.shown.clear()

    # ---- ask ------------------------------------------------------------
    def asker(self):
        from .ask import Asker
        self._fresh()
        if self._asker is None:
            self._asker = Asker(self.index, self._fresh, self.memory)
        if self._asker.ai.generation != self.index.generation:
            self._asker.ai.build()
        return self._asker

    def ask(self, question: str, budget: int = 1500) -> str:
        a = self.asker()
        out = a.ask(question, budget=budget) + self._grammar_note()
        if self.memory is not None:
            self.memory.open_episode(question, [l.path for l in a.last])
        return out

    @staticmethod
    def _grammar_note() -> str:
        from .index import failed_grammars
        if not failed_grammars:
            return ""
        return (f"\n[lodemap: no grammar for {', '.join(sorted(failed_grammars))} (download failed), so those files "
                "are not indexed; use Grep for them and run `lodemap doctor`]")

    # ---- memory ---------------------------------------------------------
    def remember(self, note: str, paths: list[str] | None = None) -> str:
        if self.memory is None:
            return "memory is off (experimental; set LODEMAP_MEMORY=1 to turn it on)"
        nid = self.memory.add_note(note, [self._norm_path(p) for p in paths or []])
        return f"noted #{nid}"

    def recall(self, query: str) -> str:
        if self.memory is None:
            return "memory is off (experimental; set LODEMAP_MEMORY=1 to turn it on)"
        return self.memory.recall_text(query, self.asker().ai.fidf)

    def _touch(self, rel: str, a: int, b: int, strong: bool, qname: str | None = None) -> None:
        """Record a viewed location as evidence for the open ask episode(s)."""
        if self.memory is None or not self.memory.episodes:
            return
        try:
            if qname is None:
                row = self.index.db.execute(
                    "SELECT s.qname FROM symbols s JOIN files f ON f.id = s.file_id WHERE f.path=? AND s.start<=?"
                    " AND s.end>=? AND s.kind NOT IN ('constant','variable') ORDER BY s.depth DESC LIMIT 1",
                    (rel, a, b)).fetchone()
                qname = row[0] if row else ""
            self.memory.touch(rel, qname, a, b, strong)
        except Exception:
            pass

    # ---- plumbing -------------------------------------------------------
    def _fresh(self) -> Searcher:
        self.index.refresh(self.refresh_interval)
        if self._searcher is None:
            self._searcher = Searcher(self.index.db)
        elif self._searcher_gen != self.index.generation:
            self._searcher.sync()  # only the files that changed
        self._searcher_gen = self.index.generation
        return self._searcher

    def _sym(self, sid: int):
        return self.index.db.execute(
            "SELECT s.id, s.name, s.qname, s.kind, s.start, s.end, s.sig, f.path, s.parent_id, s.depth"
            " FROM symbols s JOIN files f ON f.id = s.file_id WHERE s.id=?", (sid,)).fetchone()

    @staticmethod
    def _rng(start: int, end: int) -> str:
        return f"L{start}" if start == end else f"L{start}-{end}"

    def _callers(self, name: str, limit: int) -> tuple[list[str], int]:
        rows = self.index.db.execute(
            "SELECT s.qname FROM refs r LEFT JOIN symbols s ON s.id = r.from_sym WHERE r.name=?",
            (name,)).fetchall()
        c = Counter(q or "<module>" for (q,) in rows)
        main = sorted((q for q in c if not _is_test(q)), key=lambda q: -c[q])
        return main[:limit], len(c) - min(limit, len(main))

    def _callees(self, sid: int, limit: int) -> tuple[list[str], int]:
        rows = self.index.db.execute("SELECT name FROM refs WHERE from_sym=?", (sid,)).fetchall()
        defined = self._searcher.by_name if self._searcher else {}
        # Only callees defined in this repo; builtins/library calls are noise here.
        names = list(dict.fromkeys(n for (n,) in rows if n.lower() in defined))
        return names[:limit], len(names)

    # ---- find -----------------------------------------------------------
    def find(self, query: str, budget: int = DEFAULT_BUDGET, page: int = 1, expand: int = 2) -> str:
        s = self._fresh()
        hits = s.search(query)
        if not hits:
            return f"no symbols match {query!r}; try other words or Grep for literal text"
        top = hits[0].score
        items = []
        for rank, h in enumerate(hits):
            if rank >= MAX_HITS or (rank >= 5 and h.score < 0.3 * top):
                break
            sid, name, qname, kind, start, end, sig, path, _, _ = self._sym(h.sym_id)
            text = f"{self._rng(start, end)} {sig or kind + ' ' + name}"
            if qname != name and "." in qname:
                text += f"  [{qname.rsplit('.', 1)[0]}]"
            extra = []
            if rank < expand and page == 1:
                by, more = self._callers(name, 4)
                if by or more:
                    extra.append("by: " + ", ".join(by) + (f" +{more}" if more else "") + ("" if by else " (tests)"))
                calls, ncalls = self._callees(sid, 6)
                if calls:
                    extra.append("calls: " + ", ".join(calls) + (f" +{ncalls - len(calls)}" if ncalls > len(calls) else ""))
            items.append(Item(path, start, text, extra))
        return pack(items, budget, page)

    # ---- outline --------------------------------------------------------
    def outline(self, path: str, budget: int = DEFAULT_BUDGET, page: int = 1) -> str:
        self._fresh()
        rel = self._norm_path(path)
        db = self.index.db
        row = db.execute("SELECT id FROM files WHERE path=?", (rel,)).fetchone()
        if row:
            syms = db.execute(
                "SELECT name, kind, start, end, sig, depth FROM symbols WHERE file_id=? ORDER BY start",
                (row[0],)).fetchall()
            self._touch(rel, 1, max(1, len(self.index.file_lines(rel))), False, "")
            if not syms:
                n = len(self.index.file_lines(rel))
                return f"{rel}: no symbols ({n} lines); use show {rel}:1-{n}"
            items = [Item(rel, start, "  " * depth + f"{self._rng(start, end)} {clip(sig or kind + ' ' + name, 120)}")
                     for name, kind, start, end, sig, depth in syms]
            # Rank for truncation: shallow symbols first, so a big file degrades to its skeleton.
            ranked = sorted(items, key=lambda it: (len(it.text) - len(it.text.lstrip()), it.sort_line))
            return pack(ranked, budget, page)
        # Directory: one line per file with its top-level names.
        prefix = rel.rstrip("/") + "/" if rel not in ("", ".") else ""
        files = db.execute("SELECT id, path FROM files WHERE path LIKE ? ORDER BY path",
                           (prefix + "%",)).fetchall()
        if not files:
            return f"no indexed file or directory {path!r}"
        items = []
        for fid, p in files:
            tops = db.execute("SELECT name FROM symbols WHERE file_id=? AND depth=0 AND kind NOT IN"
                              " ('constant','variable') ORDER BY start", (fid,)).fetchall()
            names = [n for (n,) in tops]
            shown = ", ".join(names[:8]) + (f" +{len(names) - 8}" if len(names) > 8 else "")
            items.append(Item(prefix or "./", 0, f"{p[len(prefix):]}: {shown}" if names else p[len(prefix):]))
        return pack(items, budget, page)

    # ---- show -----------------------------------------------------------
    _RANGE = re.compile(r"^(?P<path>.+?):(?P<a>\d+)(?:-(?P<b>\d+))?$")

    def show(self, target: str, budget: int = SHOW_BUDGET, fresh: bool = False) -> str:
        s = self._fresh()
        db = self.index.db
        m = self._RANGE.match(target.strip())
        if m:
            rel = self._norm_path(m["path"])
            a = int(m["a"])
            if m["b"]:
                return self._body(rel, a, int(m["b"]), budget, fresh)
            row = db.execute(
                "SELECT s.start, s.end FROM symbols s JOIN files f ON f.id = s.file_id WHERE f.path=?"
                " AND s.start<=? AND s.end>=? AND s.kind NOT IN ('constant','variable')"
                " ORDER BY s.depth DESC LIMIT 1", (rel, a, a)).fetchone()
            return self._body(rel, *(row or (max(1, a - 15), a + 15)), budget, fresh)
        rel = self._norm_path(target)
        if db.execute("SELECT 1 FROM files WHERE path=?", (rel,)).fetchone() or ((real := self.index.inside(rel)) is not None and real.is_file()):
            return self._body(rel, 1, max(1, len(self.index.file_lines(rel))), budget, fresh)
        cands = self._resolve(target, s)
        if not cands:
            return f"no symbol {target!r}; try find"
        if len(cands) > 1:
            lines = [f"{len(cands)} symbols named {target!r}; pick one with show path:line"]
            for sid in cands[:15]:
                _, name, qname, kind, start, end, sig, path, _, _ = self._sym(sid)
                lines.append(f"  {path}:{start} {clip(sig or qname, 100)}")
            if len(cands) > 15:
                lines.append(f"  +{len(cands) - 15} more")
            return "\n".join(lines)
        _, _, _, _, start, end, _, path, _, _ = self._sym(cands[0])
        return self._body(path, start, end, budget, fresh)

    def _resolve(self, target: str, s: Searcher) -> list[int]:
        t = target.strip().replace("::", ".").replace("#", ".")
        exact = [sid for sid in s.by_name.get(t.lower(), [])]
        same_case = [sid for sid in exact if t in (s.meta[sid][0], s.meta[sid][1]) or s.meta[sid][1].endswith("." + t)]
        exact = same_case or exact
        if "." in t:
            exact = [sid for sid in exact if s.meta[sid][1].lower() == t.lower()] or \
                    [sid for sid, m in s.meta.items() if m[1].lower().endswith("." + t.lower())]
        # Prefer real definitions over constants/variables with the same name.
        strong = [sid for sid in exact if s.meta[sid][2] not in ("constant", "variable")]
        return list(dict.fromkeys(strong or exact))

    def _body(self, rel: str, a: int, b: int, budget: int, fresh: bool) -> str:
        lines = self.index.file_lines(rel)
        if not lines:
            return f"cannot read {rel}"
        b = min(b, len(lines))
        a = max(1, min(a, b))
        self._touch(rel, a, b, True, "" if (a, b) == (1, len(lines)) else None)
        key = (rel, a, b)
        h = self.index.file_hash(rel)
        seen = self.shown.get(key)
        if not fresh and seen and seen[0] == h and time.monotonic() - seen[1] < SHOWN_TTL:
            del self.shown[key]  # asked twice in a row: the next identical call gets the body again
            return f"{rel} {self._rng(a, b)} unchanged since shown earlier in this session (ask again to repeat)"
        head = f"{rel} {self._rng(a, b)}"
        body = lines[a - 1:b]
        text = "\n".join(body)
        if est_tokens(text) > budget:
            text = self._collapse(rel, a, b, lines, budget)
        else:
            self.shown[key] = (h, time.monotonic())
        return head + "\n" + text

    def _collapse(self, rel: str, a: int, b: int, lines: list[str], budget: int) -> str:
        """Over budget: keep the outer code, fold direct children to their signature line."""
        db = self.index.db
        kids = db.execute(
            "SELECT s.start, s.end FROM symbols s JOIN files f ON f.id = s.file_id WHERE f.path=?"
            " AND s.start>=? AND s.end<=? AND NOT (s.start=? AND s.end=?) AND s.kind NOT IN ('constant','variable')"
            " ORDER BY s.start", (rel, a, b, a, b)).fetchall()
        folded, i, used = [], a, 0
        top = []  # keep only outermost children
        for ks, ke in kids:
            if top and ks <= top[-1][1]:
                continue
            top.append((ks, ke))
        for ks, ke in top:
            for ln in range(i, ks):
                folded.append(lines[ln - 1])
            folded.append(lines[ks - 1] + (f"  … L{ks}-{ke}" if ke > ks else ""))
            i = ke + 1
        for ln in range(i, b + 1):
            folded.append(lines[ln - 1])
        out = []
        for ln in folded:
            used += est_tokens(ln) + 1
            if used > budget:
                out.append(f"… truncated; show {rel}:<start>-<end> for a narrower range")
                break
            out.append(ln)
        return "\n".join(out)

    # ---- refs -----------------------------------------------------------
    def refs(self, name: str, budget: int = DEFAULT_BUDGET, page: int = 1, depth: int = 1) -> str:
        s = self._fresh()
        db = self.index.db
        bare = name.strip().replace("::", ".").split(".")[-1]
        rows = db.execute(
            "SELECT f.path, r.line, s.qname, s.name FROM refs r JOIN files f ON f.id = r.file_id"
            " LEFT JOIN symbols s ON s.id = r.from_sym WHERE r.name=? ORDER BY f.path, r.line", (bare,)).fetchall()
        defs = s.by_name.get(bare.lower(), [])
        ndefs = len(defs)
        for sid in defs[:3] if ndefs <= 3 else ():
            _, _, qname, _, start, end, _, path, _, _ = self._sym(sid)
            self._touch(path, start, end, False, qname)
        header = f"{len(rows)} refs to {bare}" + (f" (name-matched; {ndefs} defs share this name)" if ndefs > 1 else "")
        if not rows:
            return self._text_refs(bare, budget, page)
        cache: dict[str, list[str]] = {}
        items = []
        for path, line, qname, sname in rows:
            src = cache.setdefault(path, self.index.file_lines(path))
            code = clip(src[line - 1], 90) if 0 < line <= len(src) else ""
            items.append(Item(path, line, f"L{line} {qname or '<module>'}: {code}"))
        out = pack(items, budget, page, header)
        if depth >= 2 and page == 1:
            seen, extra = set(), []
            for _, _, qname, sname in rows:
                if sname and sname not in seen:
                    seen.add(sname)
                    by, more = self._callers(sname, 5)
                    if by or more:
                        extra.append(f"  {qname} <- " + ", ".join(by) + (f" +{more}" if more else ""))
            if extra:
                lines = ["callers of callers:"]
                used = est_tokens(out)
                for e in extra:
                    used += est_tokens(e)
                    if used > budget * 1.5:
                        lines.append(f"  +{len(extra) - len(lines) + 1} more")
                        break
                    lines.append(e)
                out += "\n" + "\n".join(lines)
        return out

    def text(self, pattern: str, budget: int = DEFAULT_BUDGET, page: int = 1) -> str:
        """Literal text search (case-insensitive) across indexed files, for what symbol search cannot see:
        string constants, config keys, log messages, comments. Results carry path:line + enclosing symbol."""
        self._fresh()
        needle = pattern.strip().lower()
        if not needle:
            return "empty pattern"
        enclosing = ("SELECT qname FROM symbols WHERE file_id=? AND start<=? AND end>=?"
                     " AND kind NOT IN ('constant','variable','field','type') ORDER BY depth DESC LIMIT 1")
        items, files = [], 0
        for fid, path in self.index.db.execute("SELECT id, path FROM files WHERE lang IS NOT NULL ORDER BY path"):
            hit = False
            for i, line in enumerate(self.index.file_lines(path), 1):
                if needle in line.lower():
                    row = self.index.db.execute(enclosing, (fid, i, i)).fetchone()
                    items.append(Item(path, i, f"L{i} {row[0] if row else '<module>'}: {clip(line, 90)}"))
                    hit = True
            files += hit
            if len(items) >= 400:
                break
        if not items:
            return f"no text matches for {pattern!r}"
        return pack(items, budget, page, f"{len(items)} text matches in {files} files for {pattern!r}")

    def _text_refs(self, name: str, budget: int, page: int) -> str:
        """Whole-word text matches for names the parser does not track as calls (variables, fields, macros)."""
        pat = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
        enclosing = ("SELECT qname FROM symbols WHERE file_id=? AND start<=? AND end>=?"
                     " AND kind NOT IN ('constant','variable') ORDER BY depth DESC LIMIT 1")
        items = []
        for fid, path in self.index.db.execute("SELECT id, path FROM files WHERE lang IS NOT NULL"):
            lines = self.index.file_lines(path)
            for i, line in enumerate(lines, 1):
                if name in line and pat.search(line):
                    row = self.index.db.execute(enclosing, (fid, i, i)).fetchone()
                    items.append(Item(path, i, f"L{i} {row[0] if row else '<module>'}: {clip(line, 90)}"))
                    if len(items) >= 400:
                        break
        if not items:
            return f"0 refs to {name}; no text matches either"
        return pack(items, budget, page, f"{len(items)} text matches for {name} (not a tracked call)")

    def _norm_path(self, p: str) -> str:
        p = p.strip().replace("\\", "/")
        root = str(self.index.root).replace("\\", "/")
        if p.lower().startswith(root.lower()):
            p = p[len(root):]
        p = p.lstrip("/")
        while p.startswith("./"):
            p = p[2:]
        return "" if p == "." else p
