# Results (running scoreboard)

Every number here comes from `bench/` in this repo. Rerun it with the commands shown.

**Setup common to all runs:**
- Agent: headless Claude Code (`claude -p`), model `sonnet`.
- Every arm gets the same prompt and permissions. User settings, hooks and plugins are excluded; each arm loads only its own MCP servers and project files.
- Arm order is randomized per task.
- Tokens: input + cache write + cache read + output, from the API `usage` fields.

## 0. Re-score of the held-out runs (2026-11-15): what the data supports
The sections below are a log and keep the numbers as they were first written. This section replaces them as the source for any public claim. It re-scores the same 640 sessions (section 1b: 2 repos × 40 tasks × 2 runs × 4 arms) with `bench/bootstrap.py`: per-task pairing, runs averaged per task, 95% bootstrap intervals, dollars first. Full output: `bench/results/rescore.txt`.

**What changed and why:**
- **The arm.** Earlier headlines used `codectx-only`, where Grep and Glob are denied. Nobody runs it that way, so the headline arm is now `codectx`, which keeps Grep/Glob/Read.
- **The metric.** Dollars per session come first (Claude Code's `cost_usd`, API list prices). Tokens over-count cache reads, which are cheap.
- **Intervals.** Every difference has a 95% interval. One whose interval includes zero is reported as "not significant".

**Pooled, 80 tasks (codectx = tools + Grep):**

| Comparison | Dollars | Tokens | Turns | Right file first |
|---|---|---|---|---|
| codectx vs plain Claude Code | **−7.0%** (−11.6 … −2.4) | −6.3% (−13.9 … +1.7), n.s. | **−14.7%** (−21.7 … −7.5) | −1.2 pt (−4.4 … +1.2), n.s. |
| codectx vs Graphify | −6.5% (−13.6 … +1.5), n.s. | **−24.4%** (−31.5 … −16.5) | **−12.2%** (−19.4 … −4.3) | +1.9 pt (−0.6 … +5.0), n.s. |
| Graphify vs plain Claude Code | −0.5% (−7.3 … +6.5), n.s. | **+24.0%** (+14.7 … +33.9) | −2.9%, n.s. | −3.1 pt (−6.2 … 0.0), n.s. |
| codectx-only vs plain Claude Code (secondary) | **−9.7%** (−17.1 … −1.9) | **−12.9%** (−24.1 … −0.2) | **−13.3%** (−24.4 … −1.2) | −0.6 pt, n.s. |

**Per repo, codectx vs the others (dollars):**
- **runanywhere:** −6.8% vs plain Claude Code (−11.9 … −1.4). +5.4% vs Graphify (−5.7 … +19.2), not significant.
- **uv:** −7.5% vs plain Claude Code (−16.2 … +1.3), not significant on its own. −22.9% vs Graphify (−29.8 … −15.4).

**Limits on these numbers:**
- **Version:** they measure the v5 development build. The shipped code (v7 ranking, later fixes) has not been run.
- **Permissions:** the Graphify arm was allowed Bash, which its integration uses; the other arms were not.
- **Prompts:** tasks are real commit messages, and some name the function or file they change.
- **Billing:** sessions ran on Claude subscription logins, not API keys. Dollar figures are what Claude Code reports at API list prices.
- **One model** (Sonnet), two repositories.

Reproduce:
```sh
R=bench/results; T=bench/tasks
python bench/bootstrap.py $T/ra_where_val.jsonl $R/ra_where_val.run1.jsonl $R/ra_where_val.run2.jsonl $R/ra_where_val.run2b.jsonl \
  --set $T/uv_where.jsonl $R/uv_where.run1.jsonl $R/uv_where.run2.jsonl $R/uv_where.run2b.jsonl
```

## 1. Locating code in an unmemorized repo (runanywhere-sdks, 12 commit-history tasks)
**Task:** find the file(s) and function(s) a past fix changed, given its commit message. The checkout is at the fix's parent commit.

**Why this repo:** on popular repos (django, flask, requests) every arm scored the same at a ~30k-token floor. The model has memorized those codebases, so they measure memory, not search.

| Arm | Sessions | Right file first | Mean tokens | Median tokens | Mean turns |
|---|---|---|---|---|---|
| Graphify 0.9.93 (official `graphify claude install`: CLAUDE.md + hooks; code-only graph) | 24 | 92% | 98,865 | 70,048 | 4.21 |
| Plain Claude Code (Grep/Glob/Read) | 24 | 83% | 74,779 | 51,869 | 4.50 |
| codectx v1 (`find`/`outline`/`show`/`refs`), tools only | 24 | 92% | 63,073 | 40,936 | 3.79 |
| codectx v1 + Grep | 24 | 92% | 64,815 | 54,218 | — |
| codectx v3 (`ask`), tools only | 12 | 92% | 60,700 | 42,164 | 3.42 |
| **codectx v4** (C/C++/ObjC parsers, refs text fallback, `ask` lists sibling functions), tools only | 24 | **92%** | **44,543** | **33,686** | **2.71** |
| codectx v4 + Grep | 24 | 88% | 61,085 | 54,424 | 3.46 |

**Reading the table:**
- **codectx v4 vs Graphify:** 55% fewer tokens on average and 52% fewer at the median, at equal accuracy (92%).
  - The 90th percentile drops from 122k to 54k, and 13 of 24 sessions finish at the 2-turn floor.
  - vs plain Claude Code: 40% fewer tokens and higher accuracy (92% vs 83%).
- **Graphify vs no tool:** Graphify uses *more* tokens than no tool at all (+32% mean), which matches independent reports.
- **With Grep available, the gain shrinks:** agents mix Grep and Read back in, and each extra turn costs ~16k tokens.
- **Where tokens go:** a fixed ~29k-token base per session, plus ~16–18k for each extra turn as the context is re-read. Cutting turns is the main lever.
- **Setup time:** Graphify's graph build took 120–150 s per checkout; codectx's index took about 33 s.

**Caveats:**
- The sample is small: 12 tasks, 1–2 runs per arm.
- One repo, one model.
- n≥30 across more repos is planned.

### 1b. Held-out check (40 new runanywhere tasks, never used for tuning; run 2 of 2, v4 code)
The 12-task numbers above came from the same tasks used to develop codectx. On fresh tasks the picture is more modest:

| Arm | n | Right file first | Mean tokens | Median tokens | Mean excl. worst 10% |
|---|---|---|---|---|---|
| Plain Claude Code | 40 | **80%** | 93,487 | 85,777 | 82,579 |
| Graphify | 40 | 72% | 114,762 | 99,934 | 105,201 |
| codectx v4 + Grep | 40 | 70% | 92,099 | 84,612 | 81,437 |
| codectx v4, tools only | 40 | 72% | 108,813 | **73,544** | **78,761** |

**Reading the table:**
- **vs Graphify:** codectx uses 26% fewer tokens at the median at equal accuracy. The mean is only 5% lower because of a single 729k-token runaway session.
- **vs plain Claude Code:** 14% cheaper at the median, but 8 points less accurate.

**What the failures show:**
- **Parallel SDK copies:** the misses came from copies of the same file in parallel SDKs, where the agent picked the wrong copy.
- **Overconfidence:** the agent trusted a close #1.
- **Runaway sessions:** long sessions re-read the same excerpts on every turn.

**v5 response:** v5 targets those three failures by grouping copies, giving a confidence-aware hint, deduplicating excerpts and adding a lookup brake. It's being validated on a *third*, untouched set of 40 tasks (`bench/tasks/ra_where_val.jsonl`). Run 1 of the held-out set (v4) is in progress on a collaborator's machine.

### ★ Headline: 2 repos × 40 tasks × 2 independent runs (v5 code, n = 80 sessions per arm per repo)
Neither task set was used to develop or tune codectx. On uv, every task is a fix made after the model's training cutoff.

| Repo | Arm | Right file first | Mean tokens | Median tokens |
|---|---|---|---|---|
| runanywhere (validation set) | Graphify 0.9.93 | 78% | 128,990 | 102,369 |
| | Plain Claude Code | 79% | 114,562 | 98,917 |
| | codectx v5 + Grep | 80% | 107,684 | 98,616 |
| | **codectx v5, tools only** | **79%** | **100,406** | **84,832** |
| astral-sh/uv | Graphify 0.9.93 | 80% | 104,849 | 88,378 |
| | Plain Claude Code | 85% | 74,057 | 56,979 |
| | codectx v5 + Grep | 81% | 69,009 | 57,499 |
| | **codectx v5, tools only** | **84%** | **63,964** | **52,982** |

- **vs Graphify:** 22% fewer tokens (runanywhere) and 39% fewer (uv) on the mean, with higher accuracy on both (+1 and +4 points).
- **vs plain Claude Code:** 12% and 14% fewer tokens on the mean, at the same accuracy (79 vs 79; 84 vs 85).
- **Run-to-run stability:** run 1 and run 2 agree within a few points on every arm. The 6-point accuracy gap vs Claude Code on uv in run 1 shrank to −3/+3 in run 2.
- **Known weakness:** a rare runaway session. The worst codectx-only session was 461k tokens (runanywhere run 2), so the lookup brake still needs tightening.
- **Reliability:** across all 640 sessions in this table, there were no errors.

### 1c. Validation on a third, untouched set (40 tasks, v5 code), run 1
Nothing in codectx was developed or tuned on these tasks (`bench/tasks/ra_where_val.jsonl`). This is run 1; run 2 is in progress.

| Arm | n | Right file first | Mean tokens | Median tokens | 90th pct | Worst session |
|---|---|---|---|---|---|---|
| Graphify 0.9.93 | 40 | 75% | 139,649 | 116,636 | 271,970 | 334,406 |
| Plain Claude Code | 40 | 78% | 116,455 | 99,184 | 222,537 | 253,008 |
| codectx v5 + Grep | 40 | 78% | 104,729 | 95,428 | 187,600 | 216,803 |
| **codectx v5, tools only** | 40 | **78%** | **99,767** | **78,575** | 193,706 | 273,641 |

- **vs Graphify:** 29% fewer tokens (mean) and 33% fewer (median), at higher accuracy (78% vs 75%).
- **vs plain Claude Code:** 14% fewer tokens (mean) and 21% fewer (median), at equal accuracy.
- **Reliability:** no errors and no usage-limit interruptions across 160 sessions.

### 1d. Second repo: astral-sh/uv (Rust), 40 fix commits made after 2026-07-20 (v5 code, run 1 of 2)
These changes postdate the model's training data, so the fixes can't be recalled. The repo itself is popular, so the model may know its layout, which helps every arm, plain Claude Code most of all.

| Arm | n | Right file first | Mean tokens | Median tokens | 90th pct | Worst session |
|---|---|---|---|---|---|---|
| Plain Claude Code | 40 | **88%** | 73,760 | 57,116 | 96,968 | 345,203 |
| Graphify 0.9.93 | 40 | 82% | 103,324 | 79,268 | 180,394 | 327,308 |
| codectx v5 + Grep | 40 | 82% | 68,825 | 57,012 | 104,507 | 204,805 |
| **codectx v5, tools only** | 40 | 82% | **64,027** | **53,959** | 99,946 | **159,819** |

- **vs Graphify:** 38% fewer tokens (mean) and 32% fewer (median), at equal accuracy. This confirms the runanywhere result on a second codebase.
- **vs plain Claude Code:** 13% fewer tokens (mean), but 6 points lower accuracy, which is about 2–3 tasks at n=40. To be checked against run 2.

## 2. Overview size
| | Tokens (est.) |
|---|---|
| Graphify `GRAPH_REPORT.md` (runanywhere-sdks) | ~77,000 (246 KB) |
| codectx `map` (same repo) | ~883 |

## 3. Retrieval only, no LLM (35 tasks: SWE-bench Lite requests/flask/pytest/django, plus 12 runanywhere)
How often the gold file ranks first, in the top 3, and in the top 5:

| Method | Top 1 | Top 3 | Top 5 |
|---|---|---|---|
| codectx `find` (issue title) | 8 | 14 | 18 |
| codectx `ask` (full issue text) | 16 | 25 | 28 |

## 4. Parser coverage (runanywhere-sdks)
| Language | Symbols before | Symbols after |
|---|---|---|
| C | 8 | 2,357 |
| C++ | 6,648 | 11,480 (headers with zero symbols: 320 → 11) |
| ObjC | 0 | 217 |

## 5. Memory across sessions: 40 fresh pairs (the decisive run)
The 40 pairs are related requests from runanywhere history. None were used for tuning. The memory arms follow their plugins (see below); hidden = the memory system's own LLM tokens.

| Arm | B tokens mean | B median | B right file first | Hidden / pair | Total / pair |
|---|---|---|---|---|---|
| No memory | 97,324 | 84,078 | **68%** | — | **239,049** |
| Supermemory (self-hosted v0.0.8) | 88,126 | 90,202 | 62% | 30,636 | 242,425 |
| codectx v5 + fact memory | 108,942 | 84,586 | 65% | 0 | 267,042 |

Paired bootstrap on session-B tokens (95% CI):
- **Supermemory − no memory:** −9.2k [−22.6k, +2.5k]
- **codectx+facts − no memory:** +11.6k [−8.8k, +36.0k]
- **codectx+facts − Supermemory:** +20.8k [−0.6k, +46.2k]

**Verdict:**
- **No memory system measurably reduces agent tokens** on these coding follow-ups.
- **Supermemory's 13% edge** on 10 pairs did not hold. Its accuracy is 6 points lower, and its ~31k hidden tokens per pair leave its total equal to no memory.
- **codectx's fact memory is free but doesn't help.** codectx itself is also about 10% more expensive than plain Claude Code on this older, build/config-heavy task set, even in session A.

## 5a. Memory across sessions: first 10 pairs (superseded by the 40-pair run)
**Rivals:**
- **Supermemory:** self-hosted server v0.0.8 (closed binary, free lite license). The arm follows its Claude Code plugin: it saves the turn after A, and before B it searches memories (limit 5, threshold 0.55) and injects them as `<supermemory-recall>`.
- **Mem0 OSS 2.2.1:** plugin-style add/search.

Both use Claude Haiku as their internal LLM through `bench/claude_bridge.py`, so their hidden spend is counted.

| Arm | B tokens (mean) | B right file first | A+B tokens / pair | Hidden tokens / pair | Total / pair |
|---|---|---|---|---|---|
| No memory | 79,657 | 80% | 193,713 | — | **193,713** |
| Mem0 OSS | 93,786 | 80% | 207,723 | 4,526 | 212,249 |
| **Supermemory (self-hosted)** | **69,598** | 80% | **177,782** | 29,085 | 206,867 |
| codectx v5 | 92,116 | 80% | 216,446 | — | 216,446 |
| codectx v5 + memory | 91,350 | 80% | 228,212 | — | 228,212 |

**Follow-up: codectx fact memory** (no LLM; locations parsed from the finished session's answer, injected when the request is related by wording or by folder):

| Arm | B tokens (mean) | B right file first | Hidden / pair | B + hidden |
|---|---|---|---|---|
| No memory | 79,657 | 80% | — | **79,657** |
| Supermemory | **69,598** | 80% | 29,085 | 98,683 |
| plain Claude + codectx fact memory | 80,708 | 80% | 0 | 80,708 |
| codectx v5 + fact memory | 86,711 | 80% | 0 | 86,711 |

- **Supermemory** cuts the follow-up session's agent tokens most (−13%). Counting its own extraction, it costs about 24% more per follow-up than no memory.
- **codectx fact memory** is free: on plain Claude it's neutral, and on codectx it cuts follow-ups by 6%.
- **None of these differences is significant at n=10:** single sessions vary by about ±15k tokens. The next step is 40 pairs.

**Honest reading** (n = 10 pairs, so directions, not final numbers):
- **Supermemory helps follow-up sessions.** It cuts session-B tokens by 13% at equal accuracy, but its own extraction costs about 29k tokens per saved session. Overall it's about 7% more than using no memory.
- **Mem0 adds tokens** without improving accuracy.
- **codectx loses on this task set,** using about 16% more than vanilla. Its learned-map memory rarely fires and doesn't help yet.
- **Plan:** cheap fact-style memory from the locations the agent confirmed, with no LLM call, plus a look at why codectx is expensive on these older, build-file-heavy pairs.

## 5b. (earlier) Memory smoke test
**Setup:** two related requests on the same repo. Session 2 benefits only if memory works.

**Arms:** vanilla, Mem0 OSS 2.2.1 (local Qdrant + bge-small ONNX, with Claude Haiku as its LLM through `bench/claude_bridge.py`), codectx, and codectx + learned map.

**Smoke test (1 pair, not a result):** Mem0 added ~232 tokens to session B with no accuracy gain. Its hidden cost was about $0.0012 and ~15k tokens per `add()`.

## Reproduce
```sh
python bench/commits.py bench/repos/runanywhere-sdks --n 12 > bench/tasks/ra_where.jsonl
python bench/run.py bench/tasks/ra_where.jsonl --arms vanilla,graphify,codectx,codectx-only --runs 2
python bench/score.py bench/tasks/ra_where.jsonl bench/results/<file>.jsonl
python bench/retrieval_ask.py bench/tasks/*.jsonl          # free, no LLM
python bench/run_memory.py bench/tasks/ra_memory.jsonl     # two-session memory benchmark
```
