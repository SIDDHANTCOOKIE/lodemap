import sys, json; sys.path.insert(0, 'bench'); import run
for t in map(json.loads, open('bench/tasks/ra_where_val.jsonl', encoding='utf-8')):
    d, s = run.prepare_graphify((run.REPOS / t['repo']).resolve()); print(t['repo'], s, flush=True)
