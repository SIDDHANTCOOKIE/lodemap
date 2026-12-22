"""One-shot question answering over a repo: the search loop runs locally, not in the LLM.

`ask(question)` fuses several cheap retrieval channels, then returns a small evidence pack
(most likely locations + focused code excerpts) so the agent can usually answer in one turn.

Channels, fused with reciprocal-rank fusion at file level:
  - body BM25: identifiers, comments and strings inside each function body
  - file BM25: the whole file as one document
  - symbol BM25: names, paths, signatures, docstrings (the `find` index)
  - anchors: code-like identifiers in the question (snake_case, CamelCase, `backticked`, a.b)
  - paths: path components named in the question
  - memory: locations confirmed for similar past questions (see memory.py); silent when none
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .index import Index
from .render import clip, est_tokens
from .search import STOP, Searcher, tokens

K1, B = 1.2, 0.75
RRF_K = 8
CLEAR_RATIO = 1.35  # #1 must beat #2 by this factor before ask suggests answering directly
MAX_COPIES = 8  # more same-named files than this means a generic name (index.ts, utils.py): not copies
CACHE_VERSION = 3  # bump when tokenization or the cache format changes
PATH_W = 0.6
DEF_W = 1.0  # weight of the "defines a named identifier" channel
DEF_MAX = 6  # a name defined in more files than this is too generic to point anywhere
MEM_W = 2.0     # memory boost, as a multiple of a top-ranked RRF channel hit
MEM_GATE = 30   # below SIM_FREE, memory may only reorder the fresh top MEM_GATE files
ANCHOR = re.compile(r"`([^`\s]{3,80})`|\b([A-Za-z_]\w*_\w+|[a-z]+[A-Z]\w*|[A-Z][a-z]+[A-Z]\w*|\w+\.\w+\(?)")
EXTRA_STOP = STOP | {
    "should", "would", "could", "can", "not", "but", "when", "then", "than", "into", "also", "only",
    "use", "using", "make", "makes", "need", "needs", "issue", "bug", "fix", "fixe", "error", "case",
    "value", "work", "doe", "does", "if", "else", "true", "false", "none", "null", "return", "new",
    "set", "add", "now", "so", "was", "were", "has", "have", "had", "because", "like", "same",
}


@dataclass
class Doc:
    path: str
    start: int
    end: int
    qname: str
    tf: Counter = field(default_factory=Counter)
    length: int = 0


class AskIndex:
    """Bag-of-identifiers documents per function body and per file.

    Kept in step with the index one file at a time: when a file changes, only its documents are
    replaced, in memory and in the `bodies` table of index.db. Nothing is read from the repo but source.
    """

    def __init__(self, index: Index):
        self.index = index
        db = index.db
        db.execute("CREATE TABLE IF NOT EXISTS bodies(path TEXT PRIMARY KEY, hash TEXT, data TEXT)")
        row = db.execute("SELECT v FROM meta WHERE k='bodies_version'").fetchone()
        if not row or row[0] != str(CACHE_VERSION):
            db.execute("DELETE FROM bodies")
            db.execute("INSERT OR REPLACE INTO meta VALUES('bodies_version', ?)", (str(CACHE_VERSION),))
        db.commit()
        for old in ("bodies.json", "bodies.pkl"):  # caches of older versions, in our own state dir
            try:
                (index.state_dir / old).unlink()
            except OSError:
                pass
        self.cache: dict[str, tuple[str, Counter, list[Doc]]] = {}
        self._loaded = False
        self._reset()
        self.generation = -1

    def _reset(self) -> None:
        self.docs: list[Doc | None] = []          # position = document id; None where a document was removed
        self.file_docs: dict[str, list[int]] = {}
        self.files: dict[str, tuple[Counter, int]] = {}
        self.df: Counter = Counter()
        self.fdf: Counter = Counter()
        self.postings: dict[str, dict[int, None]] = defaultdict(dict)   # term -> document ids (insertion-ordered)
        self.fpostings: dict[str, dict[str, None]] = defaultdict(dict)  # term -> paths
        self.n_docs = self.len_docs = self.len_files = 0
        self.idf: dict[str, float] = {}
        self.fidf: dict[str, float] = {}
        self.avg = self.favg = 0.0

    # ---- persistence: one row per file, data only (JSON) ----------------
    @staticmethod
    def _encode(file_tf: Counter, docs: list[Doc]) -> str:
        return json.dumps([file_tf, [[d.start, d.end, d.qname, d.tf, d.length] for d in docs]], separators=(",", ":"))

    @staticmethod
    def _decode(path: str, data: str) -> tuple[Counter, list[Doc]]:
        file_tf, docs = json.loads(data)
        tf = lambda d: Counter({sys.intern(str(t)): int(c) for t, c in d.items()})
        return tf(file_tf), [Doc(path, int(a), int(b), str(q), tf(t), int(n)) for a, b, q, t, n in docs]

    def _load(self) -> None:
        for path, h, data in self.index.db.execute("SELECT path, hash, data FROM bodies"):
            try:
                self.cache[path] = (h, *self._decode(path, data))
            except Exception:  # corrupt row: that file is rebuilt from source
                continue
        self._loaded = True

    # ---- statistics, updated per file -----------------------------------
    def _enter(self, path: str) -> None:
        _, file_tf, docs = self.cache[path]
        n = sum(file_tf.values())
        self.files[path] = (file_tf, n)
        self.len_files += n
        for t in file_tf:
            self.fdf[t] += 1
            self.fpostings[t][path] = None
        ids = []
        for d in docs:
            i = len(self.docs)
            self.docs.append(d)
            ids.append(i)
            self.len_docs += d.length
            for t in d.tf:
                self.df[t] += 1
                self.postings[t][i] = None
        self.n_docs += len(docs)
        self.file_docs[path] = ids

    def _leave(self, path: str) -> None:
        file_tf, n = self.files.pop(path)
        self.len_files -= n
        for t in file_tf:
            self.fdf[t] -= 1
            self.fpostings[t].pop(path, None)
            if not self.fdf[t]:
                del self.fdf[t], self.fpostings[t]
        for i in self.file_docs.pop(path):
            d = self.docs[i]
            self.docs[i] = None
            self.len_docs -= d.length
            for t in d.tf:
                self.df[t] -= 1
                self.postings[t].pop(i, None)
                if not self.df[t]:
                    del self.df[t], self.postings[t]
            self.n_docs -= 1

    def _finish(self) -> None:
        if len(self.docs) > 2 * self.n_docs + 1000:  # mostly holes: renumber
            self._reset()
            for path in self.cache:
                self._enter(path)
        n, nf = max(1, self.n_docs), max(1, len(self.files))
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in self.df.items()}
        self.fidf = {t: math.log(1 + (nf - c + 0.5) / (c + 0.5)) for t, c in self.fdf.items()}
        self.avg = self.len_docs / n
        self.favg = self.len_files / nf

    def build(self) -> None:
        db = self.index.db
        if not self._loaded:
            self._load()
        live, changed, wrote = set(), False, False
        for fid, path, h in db.execute("SELECT id, path, hash FROM files WHERE lang IS NOT NULL").fetchall():
            live.add(path)
            hit = self.cache.get(path)
            if hit and hit[0] == h:
                if path not in self.files:  # loaded from disk, not yet counted
                    self._enter(path)
                    changed = True
                continue
            lines = self.index.file_lines(path)
            file_tf = Counter(sys.intern(t) for t in tokens("\n".join(lines)) if t not in EXTRA_STOP)
            docs = []
            for qname, kind, start, end in db.execute(
                    "SELECT qname, kind, start, end FROM symbols WHERE file_id=? AND kind NOT IN"
                    " ('class','interface','module','constant','variable','type') ORDER BY start", (fid,)):
                if end - start > 400:
                    continue
                tf = Counter(sys.intern(t) for t in tokens("\n".join(lines[start - 1:end])) if t not in EXTRA_STOP)
                docs.append(Doc(path, start, end, qname, tf, sum(tf.values())))
            if path in self.files:
                self._leave(path)
            self.cache[path] = (h, file_tf, docs)
            self._enter(path)
            db.execute("INSERT OR REPLACE INTO bodies VALUES(?,?,?)", (path, h, self._encode(file_tf, docs)))
            changed = wrote = True
        for gone in set(self.cache) - live:
            if gone in self.files:
                self._leave(gone)
            del self.cache[gone]
            db.execute("DELETE FROM bodies WHERE path=?", (gone,))
            changed = wrote = True
        if wrote:
            db.commit()
        if changed or not self.idf:
            self._finish()
        self.generation = self.index.generation


def _bm25(tf: float, length: int, avg: float) -> float:
    return tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / max(avg, 1)))


def query_terms(question: str) -> tuple[dict[str, float], set[str]]:
    """Weighted query terms and anchor terms (identifier-like tokens from the question)."""
    toks = tokens(question)
    qtf = Counter(t for t in toks if t not in EXTRA_STOP and len(t) > 1)
    # Split compounds in prose ("log out", "set up") match joined identifiers ("logout").
    words = re.findall(r"[a-z]+", question.lower())
    for x, y in zip(words, words[1:]):
        if len(x) >= 2 and len(y) >= 2:
            qtf[tokens(x + y)[0]] += 0
    anchors: set[str] = set()
    for a, b in ANCHOR.findall(question):
        ident = (a or b).rstrip("(")
        for part in re.split(r"[.:/]+", ident):
            if len(part) >= 3:
                anchors.update(t for t in tokens(part) if t not in EXTRA_STOP)
                anchors.add(part.lower())
    weights = {t: (1 + math.log(c)) if c else 0.5 for t, c in qtf.items()}
    for t in anchors:
        weights[t] = weights.get(t, 1.0) * 2.0
    return weights, anchors


@dataclass
class Location:
    path: str
    score: float
    best: Doc | None
    matched: list[str]
    others: list[Doc] = field(default_factory=list)  # next-best matching functions in the same file


class Asker:
    def __init__(self, index: Index, searcher_fn, memory=None):
        self.index = index
        self.searcher_fn = searcher_fn
        self.ai = AskIndex(index)
        self.memory = memory
        self.recalled: dict = {}  # path -> memory.Recalled, from the last rank()
        self.last: list[Location] = []
        self.excerpted: set[tuple[str, int]] = set()  # (path, start) whose code an earlier ask already showed

    def rank(self, question: str, limit: int = 8, use_memory: bool = True) -> list[Location]:
        searcher: Searcher = self.searcher_fn()
        if self.ai.generation != self.index.generation:
            self.ai.build()
        ai = self.ai
        weights, anchors = query_terms(question)
        test_ok = any(t.startswith("test") for t in weights)

        # Channel 1: function bodies.
        body = defaultdict(float)
        for t, w in weights.items():
            idf = ai.idf.get(t)
            if not idf:
                continue
            for i in ai.postings[t]:
                d = ai.docs[i]
                body[i] += w * idf * _bm25(d.tf[t], d.length, ai.avg)
        best_doc: dict[str, tuple[float, int]] = {}
        per_file: dict[str, list[tuple[float, int]]] = defaultdict(list)
        for i, s in body.items():
            p = ai.docs[i].path
            per_file[p].append((s, i))
            if p not in best_doc or s > best_doc[p][0]:
                best_doc[p] = (s, i)
        # Channel 2: whole files.
        fscore = defaultdict(float)
        for t, w in weights.items():
            idf = ai.fidf.get(t)
            if not idf:
                continue
            for p in ai.fpostings[t]:
                tf, ln = ai.files[p]
                fscore[p] += w * idf * _bm25(tf[t], ln, ai.favg)
        # Channel 3: symbol index (names, paths, signatures, docstrings).
        sym_file: dict[str, float] = {}
        for h in searcher.search(question, limit=300):
            p = searcher.meta[h.sym_id][3]
            sym_file[p] = max(sym_file.get(p, 0.0), h.score)
        # Channel 4: anchors present in the file.
        anchor_file = {}
        if anchors:
            for p, (tf, _) in ai.files.items():
                n = sum(1 for a in anchors if a in tf and ai.fidf.get(a, 0) > 2.0)
                if n:
                    anchor_file[p] = n

        # Channel 5: path components named in the question ("fix(rag): ...", "the llamacpp backend").
        path_file = {}
        for p in ai.files:
            parts = set(tokens(p.rsplit(".", 1)[0].replace("/", " ")))
            s = sum(weights.get(t, 0) * ai.fidf.get(t, 1.0) for t in parts if len(t) > 2)
            if s:
                path_file[p] = s

        # Channel 5b: files that *define* an identifier the question names verbatim (DartBridgeAuth.reset(),
        # rac_llm_set_stream_proto_callback). Rare names count more; a name defined in many files counts little.
        def_file: dict[str, float] = defaultdict(float)
        idents = {m.group(0).rstrip("(") for m in re.finditer(r"\b[A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*\(?", question)
                  if ("_" in m.group(0) or any(c.isupper() for c in m.group(0)[1:]) or m.group(0).endswith("("))
                  and len(m.group(0)) >= 4}
        for ident in idents:
            for part in ident.split("."):
                ids = searcher.by_name.get(part.lower(), [])
                if not ids or len(ids) > DEF_MAX:
                    continue
                for sid in ids:
                    def_file[searcher.meta[sid][3]] += 1.0 / len(ids)
        fused = defaultdict(float)
        for channel, weight in ((sorted(best_doc, key=lambda p: -best_doc[p][0]), 1.0),
                                (sorted(fscore, key=lambda p: -fscore[p]), 1.0),
                                (sorted(sym_file, key=lambda p: -sym_file[p]), 0.8),
                                (sorted(anchor_file, key=lambda p: -anchor_file[p]), 0.6),
                                (sorted(path_file, key=lambda p: -path_file[p]), PATH_W),
                                (sorted(def_file, key=lambda p: -def_file[p]), DEF_W)):
            for r, p in enumerate(channel[:200]):
                fused[p] += weight / (RRF_K + r + 1)
        # Channel 6: memory. Adds nothing unless a similar past question exists.
        self.recalled = {}
        if self.memory is not None and use_memory:
            top = sorted(fused, key=lambda p: -fused[p])[:MEM_GATE]
            try:
                rec = self.memory.recall(question, ai.fidf, top)
            except Exception:  # memory must never break ask
                rec = {}
            self.recalled = {p: m for p, m in rec.items() if p in ai.files}
            for p, m in self.recalled.items():
                fused[p] += MEM_W * m.boost / (RRF_K + 1)
        out = []
        for p, s in sorted(fused.items(), key=lambda kv: -kv[1]):
            if not test_ok and re.search(r"(^|/)(tests?|spec|__tests__)/|(^|/)test_|_test\.|\.test\.|\.spec\.", p):
                s *= 0.5
            doc = ai.docs[best_doc[p][1]] if p in best_doc else None
            m = self.recalled.get(p)
            if m and m.qname and (doc is None or doc.qname != m.qname):
                doc = next((d for d in ai.cache[p][2] if d.qname == m.qname), doc)
            matched = [t for t in weights if doc and t in doc.tf][:8]
            ranked = sorted(per_file.get(p, ()), reverse=True)
            top = ranked[0][0] if ranked else 0
            others = [ai.docs[i] for sc, i in ranked[1:4] if sc >= 0.35 * top]
            out.append(Location(p, s, doc, matched, others))
        out.sort(key=lambda l: -l.score)
        return out[:limit]

    def ask(self, question: str, budget: int = 1500, excerpts: int = 2) -> str:
        locs = self.last = self.rank(question, limit=8)
        if not locs:
            return "no match; try find with other words"
        weights, _ = query_terms(question)
        lines_out = ["Most likely locations (best first):"]
        used = est_tokens(lines_out[0])
        for i, loc in enumerate(locs):
            d = loc.best
            head = f"{i + 1}. {loc.path}" + (f"::{d.qname} L{d.start}-{d.end}" if d else "")
            if loc.matched:
                head += "  matches: " + ", ".join(loc.matched[:6])
            lines_out.append(head)
            used += est_tokens(head)
            if i < excerpts and d:
                if (loc.path, d.start) in self.excerpted:
                    ex = ["(code shown in an earlier ask)"]  # long sessions must not re-read the same code
                else:
                    ex = self._excerpt(loc.path, d, weights, max(150, (budget - used) // (excerpts - i + 1)))
                    self.excerpted.add((loc.path, d.start))
                lines_out.extend("   " + l for l in ex)
                used += sum(est_tokens(l) for l in ex)
            if i < 3:
                listed = {l.path for l in locs}
                copies = [c for c in self._copies(loc.path) if c not in listed]
                if copies:
                    line = "   same file also at: " + ", ".join(copies[:4]) + (f" +{len(copies) - 4}" if len(copies) > 4 else "")
                    lines_out.append(line)
                    used += est_tokens(line)
            if i == 0 and loc.others:
                # The answer often spans several functions of the top file: list them so no outline call is needed.
                for o in loc.others:
                    line = f"   also here: L{o.start}-{o.end} {clip(self._sig(loc.path, o), 120)}"
                    lines_out.append(line)
                    used += est_tokens(line)
            if used > budget:
                break
        mem = self._memory_line(question, locs[:i + 1])
        if mem:
            lines_out.append(mem)
        clear = len(locs) < 2 or locs[0].score >= CLEAR_RATIO * locs[1].score
        lines_out.append("#1 is a clear best match: if it fits, answer directly." if clear else
                         "Top candidates are close: compare #1-#3 (and any copies) before answering.")
        return "\n".join(lines_out)

    def _copies(self, path: str) -> list[str]:
        """Other files with the same name (parallel SDKs/bindings in a monorepo); none for generic names."""
        name = path.rsplit("/", 1)[-1]
        rows = self.index.db.execute("SELECT path FROM files WHERE path LIKE ? AND path != ?",
                                     ("%/" + name, path)).fetchall()
        rows = [r[0] for r in rows if r[0].rsplit("/", 1)[-1] == name]
        return [] if len(rows) > MAX_COPIES else sorted(rows)

    def _sig(self, path: str, d: Doc) -> str:
        row = self.index.db.execute(
            "SELECT s.sig FROM symbols s JOIN files f ON f.id = s.file_id WHERE f.path=? AND s.start=? AND s.qname=?",
            (path, d.start, d.qname)).fetchone()
        return (row[0] if row and row[0] else d.qname)

    def _memory_line(self, question: str, locs: list[Location]) -> str | None:
        """At most one line: a highly relevant note, else the remembered location that ranks highest."""
        if self.memory is None:
            return None
        try:
            note = self.memory.note_line(question, self.ai.fidf, [l.path for l in locs[:3]])
        except Exception:
            note = None
        if note:
            return note
        hit = next((self.recalled[l.path] for l in locs if l.path in self.recalled), None)
        return hit.line() if hit else None

    def _excerpt(self, path: str, d: Doc, weights: dict[str, float], budget: int) -> list[str]:
        """The doc's signature line plus the lines richest in query terms, with line numbers."""
        lines = self.index.file_lines(path)
        span = list(range(d.start, min(d.end, len(lines)) + 1))
        if not span:
            return []
        scored = []
        for ln in span[1:]:
            ts = set(tokens(lines[ln - 1]))
            s = sum(weights.get(t, 0) for t in ts)
            if s:
                scored.append((s, ln))
        keep = set()
        for _, ln in sorted(scored, reverse=True)[:12]:
            keep.update(x for x in (ln - 1, ln, ln + 1) if d.start < x <= d.end)  # the start line is already shown as the parsed signature
        out, used, prev = [f"{d.start}: {clip(self._sig(path, d), 140)}"], 0, d.start
        for ln in sorted(keep):
            if prev is not None and ln > prev + 1:
                out.append("…")
            text = f"{ln}: {clip(lines[ln - 1], 140)}"
            used += est_tokens(text)
            if used > budget:
                out.append("…")
                break
            out.append(text)
            prev = ln
        return out
