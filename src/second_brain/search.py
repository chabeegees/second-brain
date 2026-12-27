"""글자 검색. 네 가지로 찾아 점수를 더한다: 그대로, 단어 변형, 앞부분 일치, 같은 뜻의 말."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable

from . import terms
from .config import Settings
from .text import pieces, prefix

# 색인 만드는 방법을 바꾸면 올린다. 서버가 켜질 때 전체를 다시 색인한다
INDEX_VERSION = 2
_CANDIDATES = 200


def index(db: sqlite3.Connection, n: int, item: dict) -> None:
    """항목 하나의 색인을 새로 쓴다. 부르는 쪽의 트랜잭션 안에서 돈다."""
    texts = (item["title"], " , ".join(item["keywords"]), item.get("summary", ""), item.get("body", ""))
    cut = [pieces(t) for t in texts]
    for table, columns in (("fts", cut), ("fts_stem", [[p for p in c if p.isascii()] for c in cut])):
        db.execute(f"DELETE FROM {table} WHERE rowid=?", (n,))
        db.execute(f"INSERT INTO {table}(rowid,title,keywords,summary,body) VALUES(?,?,?,?,?)",
                   (n, *(" ".join(c) for c in columns)))


def by_letters(db: sqlite3.Connection, query: str, settings: Settings, groups: Iterable[set[str]],
               visible: str, limit: int) -> list[int]:
    """숨긴 항목과 visible 조건에 안 맞는 항목을 빼고, 맞는 순서대로 내부 번호를 돌려준다."""
    words = list(dict.fromkeys(pieces(query)))
    english = [w for w in words if w.isascii() and w.isalpha()]
    # pieces()가 글자와 숫자만 남기므로 FTS 문법 기호가 들어갈 수 없다
    same_meaning = [" ".join(p) for w in terms.others(query, groups) if (p := pieces(w))]
    asks = (("fts", [f'"{w}"' for w in words], 1.0),
            ("fts_stem", [f'"{w}"' for w in english], settings.stem_weight),
            ("fts", [f'"{prefix(w)}"*' for w in english if len(w) >= 3], settings.prefix_weight),
            # 영어로 된 같은 뜻의 말은 deployment와 deployments를 함께 찾는다
            ("fts_stem", [f'"{w}"' for w in same_meaning if w.isascii()], settings.synonym_weight),
            ("fts", [f'"{w}"' for w in same_meaning if not w.isascii()], settings.synonym_weight))
    columns = ",".join(str(float(w)) for w in settings.weights)
    score: dict[int, float] = defaultdict(float)
    for table, parts, weight in asks:
        if not parts or not weight:
            continue
        for n, rank in db.execute(
                f"SELECT {table}.rowid, bm25({table},{columns}) AS rank FROM {table} "
                f"JOIN items i ON i.n={table}.rowid WHERE {table} MATCH ? AND i.hidden=0 AND {visible} "
                "ORDER BY rank LIMIT ?", (" OR ".join(parts), _CANDIDATES)):
            score[n] -= weight * rank  # bm25는 잘 맞을수록 작은 음수다
    return sorted(score, key=lambda n: (-score[n], n))[:limit]


def looks_similar(a: str, b: str) -> bool:
    """제목 조각이 절반 넘게 겹치면 비슷한 메모로 본다."""
    x, y = set(pieces(a)), set(pieces(b))
    return bool(x and y) and len(x & y) / min(len(x), len(y)) > 0.5
