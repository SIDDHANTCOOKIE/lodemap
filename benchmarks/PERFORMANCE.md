# Index performance

*Measured 2026-11-15 with `bench/perf.py` on one Windows 11 laptop, Python 3.11.9. One machine, one run each: treat these as orders of magnitude.*

## Targets and where we are

| What | Target | Small repo (uv: 858 files, 17k symbols) | Large repo (20,086 files, 800k symbols) |
|---|---|---|---|
| Search right after an edit, p95 | under 300 ms | about 290 ms | **491 ms: target missed** |
| Refresh when nothing changed | — | 86 ms | 82 ms median, 87 ms p95 (57 ms of it is `git status`) |
| Cold index (first run ever) | — | not timed separately | 252 s |
| First search of a session | — | 1.8 s | 150 s on the first run ever; later sessions not yet timed |

- **The large repo is synthetic:** the Python standard library's 1,828 source files copied 11 times into one git repository. It has far more symbols per file than most projects, so it is a hard case for size, not a typical one.
- **The small repo** is a real checkout of astral-sh/uv.

## What changed to get here

Before this work, any edit made the next search rebuild every in-memory structure and rewrite one cache file holding the whole repository:

| Step after one edited file (uv checkout) | Before | After |
|---|---|---|
| Rebuild the symbol search index | 1.0 s | only the edited file's symbols |
| Rewrite the body-term cache | 0.9 s (one 9 MB JSON file) | one row in `index.db` |
| Recompute term statistics | 0.1 s | only the edited file's terms |
| Whole search call | about 2.4 s | 0.25–0.29 s |

On the 20k-file repository the old code needed tens of seconds per edit and several GB of memory, and three overlapping runs never finished.

- **Refresh** reads `git status` and looks only at files git reports as changed, instead of listing and checking every file on every call.
- **Rankings:** on 24 recorded benchmark questions the first result is the same as before in all 24. In 17 of them some lower results swapped places; these are ties that now break in a different order.

## Known gaps

- **Search on the large repo is still over target.** The ranker scores every file for two of its channels (path words and identifiers), so its cost grows with the number of files.
- **Session start on a very large repo is slow.** Each new server process loads the body terms and builds the symbol index in memory. On the small repo this is 1.8 s; it has not been timed on the large one after the first run, and by scale it will be tens of seconds.
- **Memory use** on the large repo was not recorded for the new code.

## Reproduce

```sh
python bench/perf.py PATH/TO/A/GIT/CHECKOUT --rounds 10
```

The script uses a temporary state folder, appends a comment line to one source file per round and restores the files at the end.
