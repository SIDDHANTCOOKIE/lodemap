"""bench/bootstrap.py: the paired analysis behind every published benchmark number."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import bootstrap  # noqa: E402


def test_clear_effect_is_significant_and_noise_is_not():
    clear = [[(90.0 + i % 3, 100.0 + i % 5) for i in range(40)]]
    r = bootstrap.compare(clear, resamples=2000)
    assert r["significant"] and r["diff_hi"] < 0 and -0.12 < r["rel"] < -0.08
    assert r["rel_lo"] <= r["rel"] <= r["rel_hi"]
    noise = [[(100.0 + (7 * i) % 11, 100.0 + (5 * i) % 11) for i in range(40)]]
    assert not bootstrap.compare(noise, resamples=2000)["significant"]


def test_same_seed_gives_the_same_interval():
    data = [[(1.0 * i, 1.5 * i + 1) for i in range(30)], [(2.0 * i, 2.0 * i + 3) for i in range(10)]]
    assert bootstrap.compare(data, resamples=500, seed=3) == bootstrap.compare(data, resamples=500, seed=3)


def row(task, arm, cost, turns, answer="ANSWER: a.py", limited=False):
    return dict(task=task, arm=arm, cost_usd=cost, num_turns=turns, input=1, cache_write=2, cache_read=3,
                output=4, answer=answer, limited=limited)


def test_runs_are_averaged_per_task_and_unusable_sessions_dropped(tmp_path):
    tasks, results = tmp_path / "t.jsonl", tmp_path / "r.jsonl"
    tasks.write_text("\n".join(json.dumps(dict(id=t, type="where", gold=["a.py"])) for t in ("t1", "t2")))
    rows = [row("t1", "codectx", 0.02, 2), row("t1", "codectx", 0.04, 4), row("t1", "vanilla", 0.05, 5),
            row("t2", "vanilla", 0.05, 5, answer="ANSWER: b.py"), row("t2", "codectx", 0.03, 3, limited=True),
            row("t2", "codectx", None, None), row("unknown", "codectx", 9.0, 9)]
    results.write_text("\n".join(json.dumps(r) for r in rows))
    s = bootstrap.sessions(str(tasks), [str(results)])
    assert set(s["codectx"]) == {"t1"} and abs(s["codectx"]["t1"]["dollars"] - 0.03) < 1e-9
    assert s["codectx"]["t1"]["turns"] == 3 and s["codectx"]["t1"]["tokens"] == 10
    assert s["vanilla"]["t1"]["hit1"] == 1.0 and s["vanilla"]["t2"]["hit1"] == 0.0
    out = bootstrap.analyse([(str(tasks), [str(results)])], [("codectx", "vanilla")], resamples=200)
    assert {r["metric"] for r in out} == set(bootstrap.METRICS) and all(r["n"] == 1 for r in out)  # only t1 is paired
    assert "codectx vs vanilla" in bootstrap.render(out)
