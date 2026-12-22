# Coding-agent context tools, measured in real sessions

*Lodemap benchmark report (the bench harness still labels Lodemap arms `codectx`, its development codename). Draft, re-scored 2026-11-15. Every number below comes from `bench/` in this repo and can be rerun.*

## Headline

> **On unmemorized code, finding the code a fix needed cost 7% less with Lodemap than with plain Claude Code (95% CI 2–12%), in 15% fewer turns (8–22%), with accuracy not measurably different.**
> **Against Graphify, Lodemap used 24% fewer tokens (17–32%); the dollar cost was not measurably different.**
> 640 real Claude Code sessions · 2 repositories · 2 independent runs · tasks never used for tuning · Lodemap ran with Grep, Glob and Read left on.

**Caveats:**
- **Version:** these sessions used an earlier development build (v5). The current release has not been re-measured.
- **Billing:** sessions ran on Claude subscription logins. Dollar figures are what Claude Code reports at API list prices.
- **Memory tools:** in a separate 40-pair test, *no* memory tool (Supermemory, Mem0 or ours) measurably reduced the cost of follow-up sessions.
- **Task types where we lose:** we publish them below.

## What we measure, and why it's different
Most published token-saving numbers compare **one query against "read every file"**, a baseline no agent uses. We run the agent instead:

| | Typical vendor benchmark | This report |
|---|---|---|
| Unit | One query, or a chat-memory QA | A **whole Claude Code session** solving a real task |
| Tokens | Estimated (characters ÷ 4) | **Exact**, from the API `usage` fields (input + cache + output), plus the memory system's own LLM spend |
| Accuracy | Not measured, or LLM-judged | **Checked against ground truth**: the files the real fix changed |
| Code | Popular repos the model has memorized | **Unmemorized code and post-cutoff fixes**; held-out sets never used for tuning |
| Rivals | Vendor-run | Each rival's **official open-source integration** in the same harness |

**Fairness rules:**
- Same model (`sonnet`) and prompt for every arm. Permissions are the same except that the Graphify arm may use Bash, which its integration relies on.
- User settings, hooks and plugins excluded; each arm loads only its own MCP servers and project files.
- Arm order randomized per task.
- Rivals' build and ingest costs reported separately.

## Result 1: finding the code a fix needs (headline)
**Task:** given a real commit message, name the file(s) and function(s) to change. The checkout is at the commit's parent; the gold answer is the files the commit modified.

| Repo (40 tasks × 2 runs) | Arm | Right file first | Mean cost | Mean tokens | Mean turns |
|---|---|---|---|---|---|
| runanywhere-sdks (C++/Kotlin/Swift/Dart/TS) | Graphify 0.9.93 | 78% | $0.077 | 128,990 | 4.8 |
| | Plain Claude Code | 79% | $0.087 | 114,562 | 5.0 |
| | **Lodemap + Grep** | **80%** | **$0.081** | **107,684** | **4.3** |
| | Lodemap, Grep denied | 79% | $0.079 | 100,406 | 4.3 |
| astral-sh/uv (Rust; fixes after 2026-07-20) | Graphify 0.9.93 | 80% | $0.056 | 104,849 | 4.6 |
| | Plain Claude Code | 85% | $0.047 | 74,057 | 4.7 |
| | **Lodemap + Grep** | **81%** | **$0.043** | **69,009** | **4.0** |
| | Lodemap, Grep denied | 84% | $0.042 | 63,964 | 4.1 |

**Differences with 95% intervals** (paired by task, runs averaged per task, 10,000 bootstrap resamples; pooled = 80 tasks):

| Lodemap + Grep vs | Dollars | Tokens | Turns | Right file first |
|---|---|---|---|---|
| Plain Claude Code, pooled | **−7.0%** (−11.6 … −2.4) | −6.3% (−13.9 … +1.7), not significant | **−14.7%** (−21.7 … −7.5) | −1.2 pt (−4.4 … +1.2), not significant |
| Plain Claude Code, runanywhere | **−6.8%** (−11.9 … −1.4) | −6.0%, not significant | **−14.2%** (−22.1 … −5.9) | +1.3 pt, not significant |
| Plain Claude Code, uv | −7.5% (−16.2 … +1.3), not significant | −6.8%, not significant | **−15.3%** (−26.7 … −3.7) | −3.7 pt (−8.8 … 0.0), not significant |
| Graphify, pooled | −6.5% (−13.6 … +1.5), not significant | **−24.4%** (−31.5 … −16.5) | **−12.2%** (−19.4 … −4.3) | +1.9 pt, not significant |
| Graphify, runanywhere | +5.4% (−5.7 … +19.2), not significant | **−16.5%** (−27.3 … −3.7) | **−10.9%** (−20.4 … −0.7) | +2.5 pt, not significant |
| Graphify, uv | **−22.9%** (−29.8 … −15.4) | **−34.2%** (−42.8 … −24.4) | **−13.5%** (−24.6 … −1.5) | +1.2 pt, not significant |

- **How to read it:** bold means the interval excludes zero.
- **Why dollars and tokens disagree:** most tokens in a session are cache reads, which are billed far below fresh input. Graphify sessions carry more cached context, so they use more tokens without costing more.
- **Graphify vs no tool:** Graphify used 24% more tokens than plain Claude Code (15–34%) at the same dollar cost (−0.5%, not significant).
- **Grep denied:** with Grep and Glob switched off, Lodemap cost 9.7% less than plain Claude Code (1.9–17.1%). That is not how people run it, so it is not the headline.
- **Graphify setup:** official `graphify claude install` (CLAUDE.md + hooks) with a code-only graph.
- **Plain Claude Code:** Grep/Glob/Read.

**Reproduce:**
```sh
python bench/setup.py                                   # checkouts at the exact commits
python bench/run.py bench/tasks/ra_where_val.jsonl --arms vanilla,graphify,codectx,codectx-only --runs 2
python bench/run.py bench/tasks/uv_where.jsonl     --arms vanilla,graphify,codectx,codectx-only --runs 2
python bench/bootstrap.py bench/tasks/uv_where.jsonl bench/results/<file>.jsonl   # differences and intervals
```
Raw per-session results: `bench/results/ra_where_val.run*.jsonl` and `bench/results/uv_where.run*.jsonl`. The output behind the tables above: `bench/results/rescore.txt`.

## Result 2: memory across sessions (no winner)
**Task:** 40 pairs of related requests. Session A, then session B in the same area. Memory systems keep what they learned in A.

| Arm | Session-B tokens (mean) | B right file first | Hidden memory tokens / pair | Total / pair |
|---|---|---|---|---|
| No memory | 97,324 | **68%** | — | **239,049** |
| Supermemory (self-hosted v0.0.8, plugin-faithful) | 88,126 | 62% | 30,636 | 242,425 |
| Lodemap + fact memory | 108,942 | 65% | 0 | 267,042 |

- **Supermemory vs no memory, session-B tokens:** −9.2k (95% CI −22.6k … +2.5k). Not significant.
- **Supermemory's own extraction** costs about 31k tokens per saved session, so its total equals no memory.
- **Our fact memory** is free, but it doesn't help yet.

## Result 3: our own memory design fails its offline check
The 40-pair test above has a flaw we found later: both requests ran on a checkout that already contained the first fix, so no system could learn from session A. We rebuilt the pairs (`bench/pairs_v2.py`): session A runs before commit A and makes the change, then the checkout moves forward and session B asks where change B belongs. There are 243 pairs from three repositories, split into development, validation and a frozen test set.

Before spending on agent sessions, we checked our planned design offline (`bench/memory_offline2.py`): remember which symbols were edited for a request, re-check them against the current code, and return the remembered location first only when confident.

| Development pairs, session A's edits captured perfectly | n | Right file first without memory | With memory |
|---|---|---|---|
| Same file changed by both requests | 55 | 45% | 51% |
| Same folder | 16 | 62% | 62% |
| Unrelated controls | 58 | 48% | 48% |

- **Our bar was 70%** on same-file pairs. We reached 51%, so we did not build it. Memory in Lodemap is experimental and off by default.
- **It was safe but nearly useless:** nothing got worse and it never fired on 516 unrelated queries, but it helped 3 pairs in 55.
- **Why:** two requests that touch the same file are often worded differently, so matching on the request text does not find the right memory.
- **The rival memory tools have not been run on the new pairs yet.** That needs agent sessions.

Full write-up: [docs/memory-offline-check.md](../docs/memory-offline-check.md).

## Where Lodemap loses (published on purpose)
- **Kotlin and Dart tasks in older parts of runanywhere:** Lodemap used about 85–110k *more* tokens per session than plain Claude Code. The causes:
  - Dart symbols were barely parsed (now fixed).
  - There was no text-search fallback, which caused runaway sessions (fixed: a `text` tool and a lookup brake).
  - The fixes are being re-measured.
- **Large repositories:** on a 20,000-file test repository a search right after an edit takes about 0.5 s and the first search of a session is slow. Numbers and gaps are in [PERFORMANCE.md](PERFORMANCE.md).
- **Rare runaway sessions:** the worst Lodemap session cost 461k tokens, against 288k for plain Claude Code.
- **Popular repos the model has memorized** (django, flask, requests): every arm, including no tool, solves those in about 2 turns at a ~30k-token floor. No tool can save much there.

## Where agent tokens actually go
- **The base:** each session starts with about 29k fixed tokens (system prompt and tool definitions).
- **Each turn:** every additional turn re-reads the whole context, about 16–18k tokens.
- **What that means:** cutting *turns* matters far more than shrinking tool output. Lodemap runs the search loop locally and returns ranked locations with code in one call, which is where the saving comes from.

## Limitations
- One model (Sonnet).
- Task prompts are real commit messages; some name the function or file they change, which helps every arm.
- The analysis in `bench/bootstrap.py` was written after these runs. Future runs use it unchanged.
- Two repositories for the headline.
- Memory results have wide confidence intervals.
- Supermemory self-hosted uses our LLM (Claude Haiku through `bench/claude_bridge.py`), not its proprietary cloud models.
- Gold answers come from commit diffs; renamed and new files are excluded, which adds some noise for every arm equally.

## Rerun it yourself
Everything is in `bench/`:
- task generators (`commits.py`, `memory_pairs.py`)
- the runner, with usage-limit handling and resume (`run.py`, `run_memory.py`)
- rival arms (Graphify, `mem0_arm.py`, `supermemory_arm.py`)
- the scorer (`score.py`) and the paired bootstrap (`bootstrap.py`)
- raw results (`results/*.jsonl`)
