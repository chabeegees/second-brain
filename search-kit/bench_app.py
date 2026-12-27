"""앱에 들어간 글자 검색을 채점한다. 채점 자료는 레포에 없고 로컬 폴더에서 읽는다. 사용법: just bench [-v]

한국어: 처음부터 있던 메모 100개와 질문 89개. 2단계 통과 기준은 여기서 hit@5 89 이상
섞음  : 영어 메모 30개를 더한 뒤 같은 한국어 질문과 새 질문 40개
"""
import csv
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from second_brain.config import Settings
from second_brain.models import ME
from second_brain.storage import Store

DATA = Path(os.environ.get("SB_BENCH_DIR") or Path.home() / ".local/share/second-brain/bench")
KOREAN, ENGLISH = ("memos.tsv", "queries.tsv"), ("memos_en.tsv", "queries_en.tsv")


def available():
    return all((DATA / name).exists() for name in KOREAN + ENGLISH)


def rows(*names):
    for name in names:
        with open(DATA / name, encoding="utf8") as f:
            yield from csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE)


def fill(store, *names):
    """넣은 항목 id → 가짜 메모 id"""
    return {store.create(ME, "page", m["title"], summary=m["summary"], body=m["body"],
                         keywords=[k for k in (m["keywords"] or "").split(",") if k.strip()])["item"]["id"]: m["id"]
            for m in rows(*names)}


def grade(store, ids, queries):
    kinds, first, missed = defaultdict(list), [], []
    for q in rows(queries):
        want = set(filter(None, (q["answers"] or "").split(",")))
        if not want:
            continue
        got = [ids[r["id"]] for r in store.search(ME, q["query"], 5)]
        hit = bool(want & set(got))
        kinds[q["type"]].append(hit)
        first.append(bool(got) and got[0] in want)
        if not hit:
            missed.append((q["type"], q["query"], got))
    hits = [h for v in kinds.values() for h in v]
    return {"hit1": 100 * sum(first) / len(first), "hit5": 100 * sum(hits) / len(hits),
            "kinds": {k: f"{sum(v)}/{len(v)}" for k, v in kinds.items()}, "missed": missed}


def run(**settings):
    out = {}
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Settings(data_dir=Path(folder), **settings))
        ids = fill(store, KOREAN[0])
        out["한국어"] = grade(store, ids, KOREAN[1])
        ids |= fill(store, ENGLISH[0])
        out["섞음, 한국어 질문"] = grade(store, ids, KOREAN[1])
        out["섞음, 새 질문"] = grade(store, ids, ENGLISH[1])
    return out


if __name__ == "__main__":
    if not available():
        sys.exit(f"채점 자료가 없습니다: {DATA}")
    result = run()
    for name, r in result.items():
        print(f"{name}: hit@1 {r['hit1']:.1f}  hit@5 {r['hit5']:.1f}  " + " ".join(f"{k}:{v}" for k, v in r["kinds"].items()))
        if "-v" in sys.argv:
            print(*("  놓침 " + str(m) for m in r["missed"]), sep="\n")
    sys.exit(result["한국어"]["hit5"] < 89)
