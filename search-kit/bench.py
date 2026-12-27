"""채점: 질문 유형별 hit@5와 전체 hit@1, MRR. 사용법: python bench.py [모델 폴더]"""
import csv, os, sys, time
from pathlib import Path
from collections import defaultdict
from datetime import date
from search_ref import E5, Index

DATA = Path(os.environ.get("SB_BENCH_DIR") or Path.home() / ".local/share/second-brain/bench")
TODAY = date(2026, 12, 27)
memos = list(csv.DictReader(open(DATA / "memos.tsv", encoding="utf8"), delimiter="\t", quoting=csv.QUOTE_NONE))
queries = [(r["type"], r["query"], set(filter(None, (r["answers"] or "").split(",")))) for r in csv.DictReader(open(DATA / "queries.tsv", encoding="utf8"), delimiter="\t", quoting=csv.QUOTE_NONE)]

def grade(find):
    a, ms = defaultdict(list), []
    for t, q, want in queries:
        if not want: continue
        s = time.perf_counter(); got = find(q); ms.append(1000 * (time.perf_counter() - s))
        r = next((i + 1 for i, d in enumerate(got) if d in want), 0)
        for k in (t, "ALL"): a[k].append((r == 1, 0 < r <= 5, 1 / r if r else 0))
    return {k: [100 * sum(x[j] for x in v) / len(v) for j in range(3)] for k, v in a.items()}, sorted(ms)[len(ms) // 2]

ix = Index(embed=E5(sys.argv[1] if len(sys.argv) > 1 else None))
for m in memos: ix.put(m)
print(f"{'mode':10s}{'hit@1':>7s}{'hit@5':>7s}{'MRR':>7s}{'ms':>7s}   hit@5 by type")
for mode in ("letters", "meaning", "hybrid"):
    s, ms = grade(lambda q: ix.search(q, 10, TODAY, mode)); h = s.pop("ALL")
    print(f"{mode:10s}{h[0]:7.1f}{h[1]:7.1f}{h[2]:7.1f}{ms:7.1f}   " + " ".join(f"{k}:{v[1]:.0f}" for k, v in s.items()))
yes = [ix.confident(q) for _, q, w in queries if w]; no = [ix.confident(q) for _, q, w in queries if not w]
print(f"low-confidence flag: wrong on {100 * (1 - sum(yes) / len(yes)):.0f}% of answerable, catches {100 * (1 - sum(no) / len(no)):.0f}% of no-answer")
