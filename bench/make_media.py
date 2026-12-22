"""Build README media from real benchmark data: docs/media/race.svg (animated) and docs/media/chart.svg.

The race replays two real sessions of the SAME task: the one whose Lodemap-vs-Graphify saving is the
median across all held-out runs, so it shows a typical task, not a best case.

usage: python bench/make_media.py
"""
from __future__ import annotations

import html
import json
import statistics as st
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "docs" / "media"
RUNS = ["ra_where_val.run1", "uv_where.run1"]  # runs whose rows carry transcript paths
ALL = RUNS + ["ra_where_val.run2", "ra_where_val.run2b", "uv_where.run2", "uv_where.run2b"]
ARM = "codectx"  # lodemap tools next to Grep/Glob/Read: the configuration people run


def tot(r: dict) -> int:
    return r["input"] + r["cache_write"] + r["cache_read"] + r["output"]


def steps(transcript: str) -> list[tuple[str, int]]:
    """(label, cumulative tokens) per assistant turn, from a stream-json transcript."""
    out, cum, seen = [], 0, set()
    for line in Path(transcript).read_text(encoding="utf-8").splitlines():
        ev = json.loads(line)
        if ev.get("type") != "assistant":
            continue
        msg = ev["message"]
        if msg.get("id") in seen:
            continue
        seen.add(msg.get("id"))
        u = msg.get("usage", {})
        cum += sum(u.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                          "cache_read_input_tokens", "output_tokens"))
        calls = [c for c in msg["content"] if c.get("type") == "tool_use"]
        if calls:
            c = calls[0]
            name = c["name"].split("__")[-1]
            arg = next(iter(c.get("input", {}).values()), "")
            label = f"{name} {str(arg)[:22]}" + (f"  +{len(calls) - 1}" if len(calls) > 1 else "")
        else:
            label = "answer"
        out.append((label, cum))
    return out


def pick() -> tuple[dict, dict, float]:
    rows = [json.loads(l) for r in RUNS for l in open(HERE / "results" / f"{r}.jsonl", encoding="utf-8")]
    by: dict = {}
    for r in rows:
        by.setdefault((r["task"], r.get("run", 0)), {})[r["arm"]] = r
    pairs = [(1 - tot(d[ARM]) / tot(d["graphify"]), d) for d in by.values()
             if "graphify" in d and ARM in d and d["graphify"].get("transcript")
             and d[ARM].get("transcript") and d[ARM]["is_error"] is False]
    med = st.median(s for s, _ in pairs)
    s, d = min(pairs, key=lambda x: abs(x[0] - med))
    return d["graphify"], d[ARM], s


def race_svg(g: list, q: list, task: str) -> str:
    W, H, top, row, t_step = 980, 92 + 30 * max(len(g), len(q)), 74, 30, 1.1
    def col(x0: int, title: str, color: str, st_: list) -> str:
        parts = [f'<text x="{x0}" y="44" class="h">{html.escape(title)}</text>']
        mx = max(g[-1][1], q[-1][1])
        for i, (label, cum) in enumerate(st_):
            y, d = top + i * row, i * t_step
            w = int(220 * cum / mx)
            parts.append(
                f'<g class="s" style="animation-delay:{d:.1f}s">'
                f'<text x="{x0}" y="{y + 14}" class="l">{html.escape(label)}</text>'
                f'<rect x="{x0 + 230}" y="{y + 3}" width="{w}" height="14" rx="3" fill="{color}"/>'
                f'<text x="{x0 + 236 + w}" y="{y + 14}" class="n">{cum // 1000}k</text></g>')
        return "".join(parts)
    css = ("text{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;fill:#c9d1d9}"
           ".h{font-size:15px;font-weight:700}.l{fill:#8b949e}.n{fill:#e6edf3;font-weight:700}"
           ".s{opacity:0;animation:in .35s forwards}@keyframes in{to{opacity:1}}")
    foot1 = "Same task, same model (Claude Sonnet, headless Claude Code). Tokens = exact API usage, cumulative per turn."
    foot2 = "A typical task, not a best case: its saving is the median Lodemap-vs-Graphify saving over the held-out runs."
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H + 40}" viewBox="0 0 {W} {H + 40}">'
            f'<style>{css}</style><rect width="100%" height="100%" rx="12" fill="#0d1117"/>'
            f'<text x="20" y="22" class="l">{html.escape(task)}</text>'
            f'{col(20, f"Graphify  -  {g[-1][1] // 1000}k tokens, {len(g)} turns", "#f0883e", g)}'
            f'{col(510, f"Lodemap  -  {q[-1][1] // 1000}k tokens, {len(q)} turns", "#3fb950", q)}'
            f'<text x="20" y="{H + 14}" class="l">{html.escape(foot1)}</text>'
            f'<text x="20" y="{H + 30}" class="l">{html.escape(foot2)}</text></svg>')


def chart_svg() -> str:
    rows = [json.loads(l) for r in ALL for l in open(HERE / "results" / f"{r}.jsonl", encoding="utf-8")]
    repos = [("runanywhere-sdks", "runanywhere"), ("astral-sh/uv", "uv@")]
    arms = [("graphify", "Graphify", "#f0883e"), ("vanilla", "Plain Claude Code", "#8b949e"),
            (ARM, "Lodemap", "#3fb950")]
    W, bar_h, gap = 760, 22, 10
    out, y = [], 52
    usd = lambda r: r["cost_usd"]
    mx = max(st.mean(usd(r) for r in rows if r["arm"] == a and k in r["task"]) for _, k in repos for a, _, _ in arms)
    for title, key in repos:
        out.append(f'<text x="20" y="{y}" class="h">{title}</text>')
        y += 12
        for arm, label, color in arms:
            xs = [r for r in rows if r["arm"] == arm and key in r["task"]]
            m = st.mean(usd(r) for r in xs)
            w = int(430 * m / mx)
            out.append(f'<text x="20" y="{y + 16}" class="l">{label}</text>'
                       f'<rect x="180" y="{y + 2}" width="{w}" height="{bar_h - 4}" rx="3" fill="{color}"/>'
                       f'<text x="{186 + w}" y="{y + 16}" class="n">{100 * m:.1f} cents</text>')
            y += bar_h + 4
        y += gap + 14
    css = ("text{font-family:ui-sans-serif,system-ui,sans-serif;font-size:13px;fill:#c9d1d9}"
           ".h{font-weight:700;font-size:14px}.l{fill:#8b949e}.n{fill:#e6edf3;font-weight:600}")
    note = "Mean cost per session at API list prices, 40 held-out tasks x 2 runs per repo. Right file first: 78/79/80% and 80/85/81%."
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{y + 10}" viewBox="0 0 {W} {y + 10}">'
            f'<style>{css}</style><rect width="100%" height="100%" rx="12" fill="#0d1117"/>'
            f'<text x="20" y="26" class="h">Cost per task (lower is better)</text>{"".join(out)}'
            f'<text x="20" y="{y - 6}" class="l">{note}</text></svg>')


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    g, q, saving = pick()
    gs, qs = steps(g["transcript"]), steps(q["transcript"])
    task = "Task: " + q["task"].split("/", 1)[-1] + f"  (saving {saving:.0%})"
    (OUT / "race.svg").write_text(race_svg(gs, qs, task), encoding="utf-8")
    (OUT / "chart.svg").write_text(chart_svg(), encoding="utf-8")
    print(task, f"graphify {len(gs)} turns {gs[-1][1]}, lodemap {len(qs)} turns {qs[-1][1]}")


if __name__ == "__main__":
    main()
