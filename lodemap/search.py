"""BM25F-style lexical search over symbols (name, qualified name, path, signature, callees)."""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

STOP = {
    "a", "an", "the", "of", "in", "on", "to", "for", "and", "or", "is", "are", "be", "by",
    "with", "where", "what", "which", "who", "how", "does", "do", "did", "it", "its", "this",
    "that", "from", "as", "at", "find", "show", "me", "code", "function", "functions", "method",
    "methods", "class", "classes", "file", "files", "defined", "implemented", "handled",
    "called", "used", "get", "logic", "please", "all", "any", "there", "i", "we", "you",
}

FIELD_W = {"name": 3.0, "qual": 1.0, "path": 1.0, "sig": 0.7, "body": 0.4, "doc": 0.5}
KIND_W = {"constant": 0.6, "variable": 0.6, "macro": 0.8}
K1, B = 1.2, 0.75


def tokens(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text):
        parts = _CAMEL.findall(w) or [w]
        low = [p.lower() for p in parts]
        out.extend(low)
        if len(low) > 1:
            out.append(w.lower())
    return [_norm(t) for t in out]


_SUFFIXES = ("ing", "ed", "es", "e", "s")


def _norm(t: str) -> str:
    """Light stemming applied identically to code and questions: revoked/revokes/revoke -> revok."""
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if t.endswith("ss"):
        return t
    for suf in _SUFFIXES:
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            return t[:-len(suf)]
    return t


@dataclass
class Hit:
    sym_id: int
    score: float


class Searcher:
    """In-memory inverted index over symbols, kept in step with the SQLite index one file at a time."""

    def __init__(self, db):
        self.db = db
        self.meta: dict[int, tuple[str, str, str, str]] = {}
        self.postings: dict[str, dict[int, float]] = defaultdict(dict)
        self.doclen: dict[int, float] = {}
        self.indeg: Counter = Counter()
        self.by_name: dict[str, list[int]] = defaultdict(list)
        self.idf: dict[str, float] = {}
        self.avglen = 1.0
        self._len_total = 0.0
        self._files: dict[str, tuple[int, str]] = {}                 # path -> (file id, hash) as indexed here
        self._file_syms: dict[str, list[tuple[int, list[str]]]] = {}  # path -> [(symbol id, its terms)]
        self._file_refs: dict[str, Counter] = {}
        self.sync()

    def sync(self) -> bool:
        """Re-read the files whose (id, hash) differ from what is held here. True if anything changed."""
        now = {path: (fid, h) for fid, path, h in self.db.execute("SELECT id, path, hash FROM files")}
        stale = [p for p, v in self._files.items() if now.get(p) != v]
        fresh = [p for p, v in now.items() if self._files.get(p) != v]
        for path in stale:
            self._drop(path)
        for path in fresh:
            self._add(path, *now[path])
        if stale or fresh or not self.idf:
            n = max(1, len(self.meta))
            self.avglen = (self._len_total / n) or 1.0
            self.idf = {t: math.log(1 + (n - len(p) + 0.5) / (len(p) + 0.5)) for t, p in self.postings.items()}
        return bool(stale or fresh)

    def _add(self, path: str, fid: int, h: str) -> None:
        callees: dict[int, set[str]] = defaultdict(set)
        refs: Counter = Counter()
        for from_sym, name in self.db.execute("SELECT from_sym, name FROM refs WHERE file_id=?", (fid,)):
            refs[name] += 1
            if from_sym is not None:
                callees[from_sym].add(name)
        self.indeg.update(refs)
        syms = []
        for sid, name, qname, kind, sig, doc in self.db.execute(
                "SELECT id, name, qname, kind, sig, doc FROM symbols WHERE file_id=? ORDER BY id", (fid,)):
            self.meta[sid] = (name, qname, kind, path)
            tf: Counter = Counter()
            for t in tokens(name):
                tf[t] += FIELD_W["name"]
            tf[_norm(name.lower())] += FIELD_W["name"]
            for t in tokens(qname.rsplit(".", 1)[0]) if "." in qname else []:
                tf[t] += FIELD_W["qual"]
            for t in tokens(path.rsplit(".", 1)[0]):
                tf[t] += FIELD_W["path"]
            for t in tokens(sig):
                tf[t] += FIELD_W["sig"]
            for t in tokens(doc or ""):
                if t not in STOP:
                    tf[t] += FIELD_W["doc"]
            for t in callees.get(sid, ()):
                for u in tokens(t):
                    tf[u] += FIELD_W["body"]
            self.doclen[sid] = n = sum(tf.values())
            self._len_total += n
            for t, w in tf.items():
                self.postings[t][sid] = w
            self.by_name[name.lower()].append(sid)
            if qname != name:
                self.by_name[qname.lower()].append(sid)
            syms.append((sid, list(tf)))
        self._files[path] = (fid, h)
        self._file_syms[path] = syms
        self._file_refs[path] = refs

    def _drop(self, path: str) -> None:
        del self._files[path]
        self.indeg.subtract(self._file_refs.pop(path))
        for sid, terms in self._file_syms.pop(path):
            name, qname, _, _ = self.meta.pop(sid)
            self._len_total -= self.doclen.pop(sid)
            for t in terms:
                post = self.postings[t]
                post.pop(sid, None)
                if not post:
                    del self.postings[t]
            for key in {name.lower(), qname.lower()}:
                ids = self.by_name.get(key)
                if ids and sid in ids:
                    ids.remove(sid)
                    if not ids:
                        del self.by_name[key]

    def search(self, query: str, limit: int = 200) -> list[Hit]:
        raw = tokens(query)
        q = [t for t in raw if t not in STOP] or raw
        scores: dict[int, float] = defaultdict(float)
        for t in dict.fromkeys(q):
            idf = self.idf.get(t)
            if idf is None:
                continue
            for sid, tf in self.postings[t].items():
                norm = tf * (K1 + 1) / (tf + K1 * (1 - B + B * self.doclen[sid] / self.avglen))
                scores[sid] += idf * norm
        # Exact identifier mentioned in the query: strong boost.
        for w in re.findall(r"[A-Za-z_][\w.]*", query):
            for sid in self.by_name.get(w.lower(), ()):
                scores[sid] += 8.0
        # A file or module named in the query ("numberformat.py", "dbshell"): boost its symbols.
        named = {w.lower() for w in re.findall(r"[A-Za-z_]\w+(?=\.\w{1,4}\b)|[A-Za-z_]\w{3,}", query)}
        if named:
            for sid in list(scores):
                stem = self.meta[sid][3].rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
                if stem in named:
                    scores[sid] += 3.0
        wants_tests = any(t.startswith("test") for t in q)
        hits = []
        for sid, s in scores.items():
            name, _, kind, path = self.meta[sid]
            s *= KIND_W.get(kind, 1.0)
            s += 0.25 * math.log1p(self.indeg.get(name, 0))
            if not wants_tests and ("test" in path.lower() or name.startswith("test")):
                s *= 0.4
            hits.append(Hit(sid, s))
        hits.sort(key=lambda h: -h.score)
        return hits[:limit]
