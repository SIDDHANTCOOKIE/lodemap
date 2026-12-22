"""bench/pairs_v2.py on a small synthetic history."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import pairs_v2  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def body(name: str, lines: int = 3) -> str:
    return f"def {name}(order):\n" + "".join(f"    step_{i} = order + {i}\n" for i in range(lines)) + "    return order\n\n\n"


@pytest.fixture()
def history(tmp_path):
    repo = tmp_path / "shop"
    files = {"billing/invoice.py": body("finalize_invoice") + body("ledger_write"),
             "billing/refund.py": body("issue_refund"),
             "notify/email.py": body("send_receipt"),
             "search/rank.py": body("score_document"),
             "tests/test_invoice.py": body("test_it")}
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Initial import of the shop code base for the store")
    n = [0]

    def change(rel: str, old: str, msg: str) -> None:
        n[0] += 1
        p = repo / rel
        p.write_text(p.read_text().replace(old, f"{old}  # changed {n[0]}", 1))
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", msg)

    change("billing/invoice.py", "step_1 = order + 1", "Totals were off by a cent when a discount applied to taxed lines")
    change("notify/email.py", "step_0 = order + 0", "Receipts went out twice when the customer paid with two cards")
    change("billing/invoice.py", "step_2 = order + 2", "Ledger rows were written before the total was rounded properly")
    change("billing/refund.py", "step_1 = order + 1", "Partial refunds must not exceed the captured amount on the card")
    change("search/rank.py", "step_0 = order + 0", "Documents with no title were ranked above exact title matches")
    change("billing/refund.py", "step_0 = order + 0", "chore: tidy up whitespace in the refund module after review")
    change("billing/invoice.py", "step_0 = order + 0", "Fix finalize_invoice so it skips orders that were cancelled early")
    return repo


def test_commits_carry_hunks_and_leak_flags(history):
    commits = pairs_v2.fix_commits(history, max_files=4)
    assert [c["gold"][0] for c in commits] == ["billing/invoice.py", "notify/email.py", "billing/invoice.py",
                                              "billing/refund.py", "search/rank.py", "billing/invoice.py"]
    assert all(c["hunks"] and c["hunks"][0]["start"] >= 1 for c in commits)  # the chore commit is skipped
    assert commits[0]["hunks"] == [{"path": "billing/invoice.py", "start": 3, "end": 3}]
    assert [c["names_gold"] for c in commits] == [False, False, False, True, True, True]  # 'refunds' and 'ranked' hold a file stem; the last names the function


def test_pairs_are_ordered_typed_and_use_each_commit_once(history):
    commits = pairs_v2.fix_commits(history, max_files=4)
    pairs = pairs_v2.make_pairs(history, commits)
    kinds = sorted(k for _, _, k in pairs)
    assert kinds.count("file") == 1 and "none" in kinds
    shas = [c["sha"] for a, b, _ in pairs for c in (a, b)]
    assert len(shas) == len(set(shas))
    for a, b, k in pairs:
        assert a["pos"] < b["pos"] and pairs_v2.kind(a, b) == k
        assert subprocess.run(["git", "-C", str(history), "merge-base", "--is-ancestor", a["sha"], b["parent"]]).returncode == 0
    a, b, _ = next(p for p in pairs if p[2] == "file")
    assert a["gold"] == b["gold"] == ["billing/invoice.py"]
    ctl = next(p for p in pairs if p[2] == "none")
    assert not {pairs_v2.top(p) for p in ctl[0]["gold"]} & {pairs_v2.top(p) for p in ctl[1]["gold"]}


def test_output_is_deterministic_and_split_is_frozen(history, tmp_path):
    for out in ("one", "two"):
        pairs_v2.main([str(history), "--out", str(tmp_path / out)])
    one, two = (json.loads((tmp_path / o / "SPLIT.json").read_text()) for o in ("one", "two"))
    assert one == two and sum(s["pairs"] for s in one["splits"].values()) >= 2
    rows = [json.loads(l) for n in ("dev", "val", "test") for l in (tmp_path / "one" / f"{n}.jsonl").read_text().splitlines()]
    for r in rows:
        assert r["split"] == pairs_v2.split_of(r["id"])
        assert r["a"]["checkout"] != r["b"]["checkout"] and "Make the change" in r["a"]["question"]
        assert "Do not modify any files" in r["b"]["question"] and r["b"]["commit"] not in r["b"]["checkout"]
    import hashlib
    assert hashlib.sha256((tmp_path / "one" / "test.jsonl").read_bytes()).hexdigest() == one["splits"]["test"]["sha256"]


def test_shallow_clone_is_refused(history, tmp_path):
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", history.as_uri(), str(shallow)], check=True, capture_output=True)
    with pytest.raises(SystemExit) as e:
        pairs_v2.main([str(shallow), "--out", str(tmp_path / "x")])
    assert "shallow" in str(e.value)
