# Offline check of edit memory: it does not clear the bar

*2026-11-15. Development split of the v2 pairs (129 pairs from runanywhere-sdks, uv and wally). No agent sessions and no API spend. Reproduce with `bench/memory_offline2.py`.*

## Result

The planned memory design fails both offline criteria, so memory v2 is not built and memory ships switched off.

| Criterion | Bar | Measured | Verdict |
|---|---|---|---|
| 2. Upper bound: session A's real edits are captured perfectly | right file first on at least 70% of related pairs, none made worse | 51% (28 of 55), none made worse | **Fail** |
| 3. Realistic: session A edits the place lodemap ranks first | precision at least 0.8, lower bound at least 0.6, zero hits on at least 500 unrelated queries | no threshold is safe, so zero confident hits | **Fail** |

The validation and test splits were not opened.

## What was tested

- **The design:** remember, per past request, the symbols that were edited; when a new request is similar enough, return the remembered location first; otherwise say nothing. Remembered symbols are re-checked against the current code (same text, changed, gone).
- **Session A, perfect capture:** the edits are the real commit A's hunks.
- **Session A, realistic:** the edit is the one location lodemap ranks first for request A.
- **Session B:** the checkout moves to the parent of commit B, which contains commit A, and request B is ranked with and without memory.
- **Unrelated queries:** every request from the other two repositories, asked against each repository's memory (516 queries).

## Numbers (development split)

Perfect capture, at the lowest threshold that harms nothing (0.199):

| Pairs | n | Right file first without memory | With memory | Confident hits |
|---|---|---|---|---|
| Same file | 55 | 25 (45%) | 28 (51%) | 14, of which 13 right |
| Same folder | 16 | 10 (62%) | 10 (62%) | 0 |
| Unrelated controls | 58 | 28 (48%) | 28 (48%) | 2, of which 1 right |

- **Precision** of confident hits: 0.88 (95% lower bound 0.64).
- **Unrelated queries:** 0 hits in 516.
- **Per repository** (same-file pairs): runanywhere-sdks 12 → 13 of 22, uv 9 → 10 of 23, wally 4 → 5 of 10.
- **Requests that do not name the file or function** (39 of the 55): 17 → 20.

## Why it falls short

- **Related requests are worded differently.** Request A and request B change the same file, but their text often shares few distinctive words. In 19 of 55 same-file pairs the right memory is not among the five most similar past requests at all.
- **The information is partly there, but it cannot be selected safely.** An oracle that always picked the better of "fresh search" and "memory" would reach 80% (44 of 55). No rule we tried gets close without replacing right answers with wrong ones:

| Rule | Same-file pairs right (of 55) | Results made worse |
|---|---|---|
| Single confidence band, safe threshold | 28 | 0 |
| Single band, looser threshold (0.15) | 30 | 5 |
| Only promote a remembered file that fresh search already has in its top 5 | 31 | 3 |
| Memory as an extra vote in the ranking, best setting | 36 | 8 |
| Memory as an extra vote, best setting that harms nothing | 28 | 0 |

- **A wrong edit poisons the memory.** When session A is assumed to edit the place lodemap ranks first (right 45–52% of the time on these pairs), every usable threshold lets wrong memories through, so the only safe setting is silence.
- **Staleness was not the problem.** The top remembered symbol was unchanged in 40 of 51 cases and merely edited in 10.

## What this means

- **Best case, the gain is +3 pairs in 55** with perfect capture. That cannot move session cost by the 15% the plan requires on related pairs.
- **It agrees with the session results so far:** in the earlier 40-pair test no memory system, Supermemory and Mem0 included, measurably reduced follow-up cost.
- **What would have to change** for memory to be worth another attempt: a signal other than request wording that links a new request to a past one. Candidates are commit history as a ranking channel and the files the current session has already opened. Neither is built or measured.

## Limits of this check

- It is offline: ranking quality, not agent sessions or dollars.
- "Realistic" capture is a proxy. Real agents may edit the right place more often than lodemap's first result.
- The development split was used to pick thresholds; the result is a failure even on the data it was tuned on.
- 51 of 129 development requests name a file or function they change. Excluding them does not change the verdict.
