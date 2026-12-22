"""bench/memory_offline2.py: scoring, the single confidence band and the kill criteria."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import memory_offline2 as mo  # noqa: E402
from lodemap.engine import Engine  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "sample"


def rows():
    def row(kind, gold, fresh, cands):
        c = [{"path": p, "score": s} for p, s in cands]
        return {"id": "x", "repo": "r", "query": "b", "kind": kind, "gold_files": [gold], "fresh": [fresh], "m": c}
    return [
        row("file", "a.py", "z.py", [("a.py", 0.9)]),   # memory fixes it
        row("file", "b.py", "b.py", [("b.py", 0.8)]),   # already right, memory agrees
        row("file", "c.py", "z.py", [("y.py", 0.3)]),   # weak wrong memory: invisible above 0.3
        row("file", "d.py", "z.py", []),                # nothing remembered
        row("none", "e.py", "e.py", [("q.py", 0.4)]),   # would be made worse at a low threshold
        row("none", "f.py", "z.py", []),
        {"id": "cross/r", "repo": "r", "query": "cross", "n": 600, "m": [0.0] * 598 + [0.2, 0.35]},
    ]


def test_single_band_counts_hits_and_harm():
    hi = mo.evaluate(rows(), "m", 0.5)
    assert hi["kinds"]["file"] == {"n": 4, "top1_without": 1, "top1_with": 2, "hits": 2, "hits_right": 2}
    assert hi["hits"] == 2 and hi["precision"] == 1.0 and hi["made_worse"] == 0 and hi["cross_hits"] == 0
    lo = mo.evaluate(rows(), "m", 0.3)
    assert lo["hits"] == 4 and lo["hits_right"] == 2 and lo["made_worse"] == 1  # the `none` pair lost its right answer
    assert lo["cross_hits"] == 1 and lo["cross_queries"] == 600


def test_threshold_is_the_lowest_safe_one():
    assert mo.pick_threshold(rows(), "m") == 0.8  # 0.3 and 0.4 hurt or hit unrelated queries
    assert mo.pick_threshold([r for r in rows() if r["query"] == "cross"], "m") == float("inf")


def test_criteria_need_both_bounds():
    good = mo.evaluate(rows(), "m", 0.5)
    c = mo.criteria(good, good)
    assert list(c.values()) == [False, False]  # 2 of 4 related pairs is 50%; 2 hits cannot give a 0.6 lower bound
    strong = {"kinds": {"file": {"n": 10, "top1_with": 8}}, "made_worse": 0}
    many = {"hits": 30, "precision": 0.9, "precision_low": 0.74, "cross_hits": 0, "cross_queries": 700}
    assert list(mo.criteria(strong, many).values()) == [True, True]
    assert list(mo.criteria({**strong, "made_worse": 1}, {**many, "cross_hits": 1}).values()) == [False, False]


def test_wilson_and_span_hash():
    assert mo.wilson_low(0, 0) == 0.0 and 0.6 < mo.wilson_low(22, 25) < 0.88
    assert mo.span_hash(["def f(a):", "    return a"]) == mo.span_hash(["def f(a):", "", "\treturn   a"])
    assert mo.span_hash(["def f(a):"]) != mo.span_hash(["def g(a):"])
    assert "Signed-off-by" not in mo.request("<request>\nFix the thing\n\nSigned-off-by: X <x@example.com>\n</request>")


def test_edit_memory_recalls_similar_requests_and_checks_the_code(tmp_path, monkeypatch):
    import shutil
    repo = tmp_path / "sample"
    shutil.copytree(FIXTURE, repo)
    monkeypatch.setenv("LODEMAP_MEMORY", "0")
    eng = Engine(str(repo), refresh_interval=0)
    eng.index.refresh()
    start, end = eng.index.db.execute(
        "SELECT s.start, s.end FROM symbols s JOIN files f ON f.id=s.file_id WHERE f.path='pkg/auth.py' AND s.qname='TokenStore.issue'").fetchone()
    h = mo.span_hash(eng.index.file_lines("pkg/auth.py")[start - 1:end])
    store = mo.EditMemory()
    store.record("s1", 1, "session tokens expire too early after the user logs in",
                 [{"path": "pkg/auth.py", "qname": "TokenStore.issue", "hash": h}])
    store.record("s2", 2, "vector buffer grows without bound", [{"path": "gone/file.c", "qname": "push", "hash": "x"}])
    hit = store.candidates("tokens for a logged in user expire early", eng)
    assert hit and hit[0]["path"] == "pkg/auth.py" and hit[0]["state"] == "same"
    assert store.candidates("tokens for a logged in user expire early", eng, before_ts=1) == []  # not yet remembered
    assert store.candidates("vector buffer grows", eng) == []          # the file is gone: dropped
    assert store.candidates("render the settings page footer", eng) == []  # unrelated: silent
    f = repo / "pkg" / "auth.py"
    f.write_text(f.read_text().replace("token = make_token(user)", "token = make_token(user, ttl=60)"))
    eng.index.refresh()
    changed = store.candidates("tokens for a logged in user expire early", eng)
    assert changed[0]["state"] == "changed" and changed[0]["score"] < hit[0]["score"]
