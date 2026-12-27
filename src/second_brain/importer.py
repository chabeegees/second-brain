"""TSV 파일의 메모를 한 번에 넣는다. 같은 파일을 다시 넣어도 겹치지 않는다.

칸: id, title, summary, body, keywords(쉼표로 나눔), 그리고 있으면 date, type, area, sensitive(1), supersedes(id)
"""

import csv
from pathlib import Path

from .auth import Tokens
from .models import Actor, Invalid
from .storage import Store


def import_tsv(store: Store, path: Path) -> dict:
    with open(path, encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))
    if not rows or not {"id", "title"} <= set(rows[0]):
        raise Invalid("id와 title 칸이 있는 TSV 파일이 아닙니다")
    # 누가 넣었는지 기록에 남기되, 이 토큰으로 접속할 수는 없게 바로 폐기한다
    tokens = Tokens(store)
    token_id, _ = tokens.issue(f"가져오기: {path.name}", "write", days=1)
    tokens.revoke(token_id)
    actor = Actor(token_id, can_write=True, can_read_sensitive=True)
    ids: dict[str, str] = {}
    result = {"added": 0, "already": 0, "sensitive": 0}
    for row in rows:
        row = {k: (v or "").strip() for k, v in row.items() if k}
        props = {name: row[key] for name, key in (("날짜", "date"), ("영역", "area")) if row.get(key)}
        old = row.get("supersedes")
        if old and old not in ids:
            raise Invalid("supersedes는 파일에서 먼저 나온 id여야 합니다")
        made = store.create(
            actor, "page", row["title"], origin="ai", source_ref=f"import:{path.stem}:{row['id']}",
            summary=row.get("summary", ""), body=row.get("body", ""), type=row.get("type") or "메모", props=props,
            keywords=[k for k in row.get("keywords", "").split(",") if k.strip()],
            sensitive=row.get("sensitive") == "1", supersedes=ids.get(old) if old else None)
        ids[row["id"]] = made["item"]["id"]
        result["added" if made["created"] else "already"] += 1
        result["sensitive"] += made["item"]["sensitive"]
    return result
