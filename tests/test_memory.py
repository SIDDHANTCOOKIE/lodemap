import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from lodemap import memory as mem
from lodemap.engine import Engine

FILES = {
    "billing/invoice.py": '''
def finalize_invoice(order):
    """Compute the invoice total for an order and persist it to the ledger."""
    subtotal = sum(line.price * line.qty for line in order.lines)
    discount = order.discount_rate * subtotal
    tax = (subtotal - discount) * order.tax_rate
    order.total = subtotal - discount + tax
    ledger_write(order.id, order.total)
    return order.total


def ledger_write(order_id, amount):
    LEDGER.append((order_id, amount))
''',
    "billing/refund.py": '''
def issue_refund(payment, amount):
    """Send money back to the card that paid."""
    if amount > payment.captured:
        raise ValueError("refund exceeds captured amount")
    payment.refunded += amount
    return gateway_refund(payment.card, amount)
''',
    "notify/email.py": '''
def send_receipt_email(user, invoice):
    """Email the customer a receipt with the amount they paid."""
    body = render_receipt(invoice.total, invoice.currency)
    return smtp_send(user.email, "Your receipt", body)


def render_receipt(amount, currency):
    return f"Receipt: {amount:.2f} {currency}"
''',
    "notify/sms.py": '''
def send_sms(phone, text):
    """Deliver a text message through the SMS provider."""
    return provider_post("/sms", {"to": phone, "body": text})
''',
    "auth/session.py": '''
class SessionStore:
    def purge_stale(self, max_age):
        """Delete sessions idle for longer than max_age seconds."""
        cutoff = now() - max_age
        self.rows = [s for s in self.rows if s.seen > cutoff]

    def touch(self, sid):
        self.rows[sid].seen = now()
''',
    "net/retry.py": '''
def backoff_delays(attempts, base=0.5, cap=30.0):
    """Exponential backoff schedule for retrying failed HTTP calls."""
    return [min(cap, base * 2 ** i) for i in range(attempts)]
''',
}

Q_A = "customers see the wrong total on their receipt when a discount is applied"
Q_B = "receipt total ignores the discount for customers"  # paraphrased follow-up
UNRELATED = [
    "how are http retries spaced out with exponential backoff",
    "where do idle sessions get purged",
    "send a text message to a phone number",
    "customers get duplicate text messages",
]


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("LODEMAP_MEMORY", "1")
    monkeypatch.delenv("LODEMAP_MEMORY_DIR", raising=False)
    root = tmp_path / "shop"
    for rel, src in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src.lstrip())
    return root


def session(root):
    return Engine(str(root), refresh_interval=0)


def ranking(eng, q, use_memory=True):
    return [(l.path, round(l.score, 9)) for l in eng.asker().rank(q, use_memory=use_memory)]


def learn(root):
    """Session A: ask, then show the function that really answers it."""
    eng = session(root)
    eng.ask(Q_A)
    eng.show("finalize_invoice")
    return eng


def test_episode_recorded_from_ask_and_show(repo):
    eng = session(repo)
    eng.show("issue_refund")  # before any ask: not evidence for anything
    eng.ask(Q_A)
    eng.show("finalize_invoice")
    eng.outline("notify/email.py")
    db = sqlite3.connect(mem.db_path(repo))
    (qid, text, toks, hashes), = db.execute("SELECT id, text, toks, hashes FROM questions").fetchall()
    assert text == Q_A and "discount" in json.loads(toks)
    assert set(json.loads(hashes)) == {"billing/invoice.py", "notify/email.py"}
    ev = {(p, q): w for p, q, w in db.execute("SELECT path, qname, weight FROM evidence WHERE qid=?", (qid,))}
    assert ev[("billing/invoice.py", "finalize_invoice")] == mem.STRONG
    assert ev[("notify/email.py", "")] < mem.STRONG
    assert not any(p == "billing/refund.py" for p, _ in ev)


def test_ask_without_followup_stores_nothing(repo):
    eng = session(repo)
    eng.ask(Q_A)
    assert sqlite3.connect(mem.db_path(repo)).execute("SELECT COUNT(*) FROM questions").fetchone() == (0,)


def test_recall_boosts_confirmed_file_for_paraphrase(repo):
    before = session(repo).asker().rank(Q_B, use_memory=False)
    assert before[0].path != "billing/invoice.py"  # the fresh ranking alone gets this wrong
    learn(repo)
    eng = session(repo)  # a new session
    after = eng.asker().rank(Q_B)
    assert after[0].path == "billing/invoice.py"
    out = eng.ask(Q_B)
    line = [l for l in out.splitlines() if l.startswith("remembered:")]
    assert len(line) == 1 and "billing/invoice.py::finalize_invoice" in line[0] and "asked just now" in line[0]
    assert len(line[0]) / 3.2 <= 40


def test_unrelated_question_unchanged(repo):
    base = {q: ranking(session(repo), q, use_memory=False) for q in UNRELATED}
    learn(repo)
    eng = session(repo)
    for q in UNRELATED:
        assert ranking(eng, q) == base[q]
        assert "remembered:" not in eng.ask(q) and "note:" not in eng.ask(q)


def test_stale_entry_invalidated_after_edit(repo):
    learn(repo)
    p = repo / "billing/invoice.py"
    p.write_text(p.read_text().replace("def finalize_invoice(order)", "def close_invoice(order)"))
    eng = session(repo)
    eng.asker().rank(Q_B)
    assert "billing/invoice.py" not in eng.asker().recalled
    assert sqlite3.connect(mem.db_path(repo)).execute("SELECT COUNT(*) FROM evidence").fetchone() == (0,)


def test_entry_survives_edit_that_keeps_symbol(repo):
    learn(repo)
    p = repo / "billing/invoice.py"
    p.write_text("# moved down\n\n" + p.read_text())
    eng = session(repo)
    eng.asker().rank(Q_B)
    r = eng.asker().recalled["billing/invoice.py"]
    assert (r.qname, r.start) == ("finalize_invoice", 3)


def test_old_entries_decay(repo):
    learn(repo)
    fresh = session(repo).asker()
    fresh.rank(Q_B)
    db = sqlite3.connect(mem.db_path(repo))
    db.execute("UPDATE questions SET ts=?", (time.time() - 2 * mem.HALF_LIFE,))
    db.commit()
    old = session(repo).asker()
    old.rank(Q_B)
    assert old.recalled["billing/invoice.py"].boost == pytest.approx(fresh.recalled["billing/invoice.py"].boost / 4, rel=1e-3)
    db.execute("UPDATE questions SET ts=?", (time.time() - mem.MAX_AGE - 10,))
    db.commit()
    session(repo)  # pruned on open
    assert db.execute("SELECT COUNT(*) FROM questions").fetchone() == (0,)


def test_notes_round_trip(repo):
    eng = session(repo)
    assert eng.remember("We send all customer email through smtp_send, never a raw socket", ["notify/email.py"]).startswith("noted")
    eng.remember("Money amounts are Decimal, never float")
    eng2 = session(repo)
    out = eng2.recall("how do we send email to customers")
    assert "smtp_send" in out and "[notify/email.py]" in out
    assert len([l for l in out.splitlines() if l.startswith("note:")]) <= 2
    assert "note: We send all customer email" in eng2.ask("send the customer an email receipt")
    assert "note:" not in eng2.ask("exponential backoff for http retries")
    assert eng2.recall("kubernetes helm charts") == "nothing remembered for that"


def test_recall_tool_lists_past_answers(repo):
    learn(repo)
    out = session(repo).recall("discount on the receipt total")
    assert "billing/invoice.py::finalize_invoice" in out


def test_disabled_by_env(repo, monkeypatch):
    monkeypatch.setenv("LODEMAP_MEMORY", "0")
    eng = learn(repo)
    assert eng.memory is None and eng.asker().memory is None
    assert not (mem.db_path(repo)).exists()
    assert "memory is off" in eng.remember("x") and "memory is off" in eng.recall("x")


def test_off_unless_asked_for(repo, monkeypatch):
    monkeypatch.delenv("LODEMAP_MEMORY")
    eng = learn(repo)
    assert not mem.enabled() and eng.memory is None and not mem.db_path(repo).exists()
    assert "LODEMAP_MEMORY=1" in eng.remember("x")
    from lodemap import server
    import anyio
    tools = anyio.run(server.build(str(repo)).list_tools)
    assert sorted(t.name for t in tools) == ["ask", "find", "map", "outline", "refs", "show"]


def test_memory_dir_env(repo, tmp_path, monkeypatch):
    d = tmp_path / "elsewhere"
    monkeypatch.setenv("LODEMAP_MEMORY_DIR", str(d))
    learn(repo)
    from lodemap import state
    assert (d / "memory.db").exists() and not (state.memory_dir(repo, create=False) / "memory.db").exists()


def test_cli_list_and_clear(repo, capsys):
    learn(repo)
    session(repo).remember("Money amounts are Decimal")
    mem.main(["--root", str(repo), "list"])
    out = capsys.readouterr().out
    assert "finalize_invoice" in out and "Decimal" in out
    mem.main(["--root", str(repo), "clear", "map"])
    mem.main(["--root", str(repo), "list"])
    out = capsys.readouterr().out
    assert "finalize_invoice" not in out and "Decimal" in out
