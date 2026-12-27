"""검색 기준 구현: 글자(2글자 조각 BM25) + 의미(임베딩) + RRF. SQLite 파일 하나로 동작.

의존성: onnxruntime, tokenizers<0.23, numpy, sqlite-vec, huggingface_hub
(tokenizers 1.x는 API가 바뀌어서 이 코드가 안 돈다)
"""
import re, sqlite3, unicodedata
from datetime import date
import numpy as np

FIELDS = ("title", "keywords", "summary", "body")
WEIGHTS = (4.0, 3.0, 2.0, 1.0)
RRF_K, CANDIDATES = 60, 20
RECENCY, HALF_LIFE_DAYS = 0.05, 60   # 0.2 이상으로 올리면 정확도가 무너진다


def pieces(text: str) -> list[str]:
    """한글은 띄어쓰기를 무시하고 두 글자씩, 영어와 숫자는 단어 그대로."""
    t = unicodedata.normalize("NFC", text).lower()
    out = re.findall(r"[a-z0-9]+", t)
    for run in re.split(r"[^가-힣\s]+", t):
        j = re.sub(r"\s+", "", run)
        out += [j[i:i + 2] for i in range(len(j) - 1)] if len(j) > 1 else ([j] if j else [])
    return out


class E5:
    """intfloat/multilingual-e5-small. 질문엔 'query: ', 메모엔 'passage: '를 꼭 붙인다."""
    dim = 384

    def __init__(self, folder: str | None = None, threads: int = 2):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        if folder is None:
            from huggingface_hub import snapshot_download
            folder = snapshot_download("intfloat/multilingual-e5-small", allow_patterns=["onnx/model.onnx", "onnx/tokenizer.json"]) + "/onnx"
        o = ort.SessionOptions(); o.intra_op_num_threads = threads
        self.s = ort.InferenceSession(f"{folder}/model.onnx", o, providers=["CPUExecutionProvider"])
        self.t = Tokenizer.from_file(f"{folder}/tokenizer.json"); self.t.no_padding(); self.t.enable_truncation(512)
        self.names = {i.name for i in self.s.get_inputs()}

    def __call__(self, text: str, kind: str) -> np.ndarray:
        ids = np.array([self.t.encode(f"{kind}: {text}").ids], np.int64)
        feed = {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)}
        h = self.s.run(None, {k: v for k, v in feed.items() if k in self.names})[0][0].mean(0)
        return (h / np.linalg.norm(h)).astype(np.float32)


class Index:
    def __init__(self, path: str = ":memory:", embed=None):
        self.embed = embed
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS memo(n INTEGER PRIMARY KEY, id TEXT UNIQUE, updated TEXT, title, keywords, summary, body)")
        self.db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5({','.join(FIELDS)}, tokenize='unicode61')")
        if embed:
            import sqlite_vec
            self.db.enable_load_extension(True); sqlite_vec.load(self.db); self.db.enable_load_extension(False)
            self.db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS vec USING vec0(e float[{embed.dim}] distance_metric=cosine)")

    def put(self, m: dict) -> None:
        """새 메모 저장 또는 수정. 원문, 글자 색인, 벡터를 한 트랜잭션에서 바꾼다."""
        with self.db:
            old = self.db.execute("SELECT n FROM memo WHERE id=?", (m["id"],)).fetchone()
            if old:
                for t, c in (("memo", "n"), ("fts", "rowid")) + ((("vec", "rowid"),) if self.embed else ()):
                    self.db.execute(f"DELETE FROM {t} WHERE {c}=?", old)
            n = self.db.execute("INSERT INTO memo(id,updated,title,keywords,summary,body) VALUES(?,?,?,?,?,?)",
                                (m["id"], m["date"], *(m.get(f, "") for f in FIELDS))).lastrowid
            self.db.execute(f"INSERT INTO fts(rowid,{','.join(FIELDS)}) VALUES(?,?,?,?,?)", (n, *(" ".join(pieces(m.get(f, ""))) for f in FIELDS)))
            if self.embed:
                text = "\n".join(m.get(f, "") for f in ("title", "summary", "body", "keywords"))
                self.db.execute("INSERT INTO vec(rowid,e) VALUES(?,?)", (n, self.embed(text, "passage").tobytes()))

    def by_letters(self, q: str) -> list[int]:
        p = list(dict.fromkeys(pieces(q)))
        if not p: return []
        sql = f"SELECT rowid FROM fts WHERE fts MATCH ? ORDER BY bm25(fts,{','.join(map(str, WEIGHTS))}) LIMIT ?"
        return [r[0] for r in self.db.execute(sql, (" OR ".join(f'"{x}"' for x in p), CANDIDATES))]

    def by_meaning(self, q: str) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT rowid FROM vec WHERE e MATCH ? AND k=? ORDER BY distance", (self.embed(q, "query").tobytes(), CANDIDATES))]

    def search(self, q: str, limit: int = 5, today: date | None = None, mode: str = "hybrid") -> list[str]:
        if not pieces(q): return []
        lists = ([self.by_letters(q)] if mode != "meaning" else []) + ([self.by_meaning(q)] if self.embed and mode != "letters" else [])
        score: dict[int, float] = {}
        for ranked in lists:
            for r, n in enumerate(ranked): score[n] = score.get(n, 0) + 1 / (RRF_K + r + 1)
        if not score: return []
        info = {n: (i, u) for n, i, u in self.db.execute(f"SELECT n,id,updated FROM memo WHERE n IN ({','.join('?' * len(score))})", list(score))}
        today = today or date.today()
        fresh = lambda n: 1 + RECENCY * 0.5 ** ((today - date.fromisoformat(info[n][1])).days / HALF_LIFE_DAYS)
        return [info[n][0] for n in sorted(score, key=lambda n: -score[n] * fresh(n))[:limit]]

    def confident(self, q: str) -> bool:
        """False면 "저장된 게 없을 수 있음"을 결과와 함께 알린다. 결과를 숨기지는 않는다."""
        p = set(pieces(q)); top = self.search(q, 5)
        if not p or not top: return False
        rows = self.db.execute(f"SELECT {'||\' \'||'.join(FIELDS)} FROM memo WHERE id IN ({','.join('?' * len(top))})", top)
        cover = max(len(p & set(pieces(r[0]))) / len(p) for r in rows)
        if not self.embed: return cover >= 0.34
        d = self.db.execute("SELECT distance FROM vec WHERE e MATCH ? AND k=1", (self.embed(q, "query").tobytes(),)).fetchone()[0]
        return cover >= 0.34 or 1 - d >= 0.84
