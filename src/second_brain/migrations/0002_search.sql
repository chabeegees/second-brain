-- 영어 단어 변형(deployments, deployed)용 색인. 원래 단어 색인(fts)과 따로 둔다
CREATE VIRTUAL TABLE fts_stem USING fts5(title, keywords, summary, body, tokenize='porter unicode61');

-- 색인 만드는 방법이 바뀌면 시작할 때 전체를 다시 색인하려고 번호를 적어 둔다
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- 사용자가 추가한 용어. 이름이나 별명이 있을 수 있어 레포의 terms.yaml에는 쓰지 않는다
CREATE TABLE terms(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  words TEXT NOT NULL CHECK(json_valid(words)),
  token_id TEXT REFERENCES tokens(id),
  status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
  created_at TEXT NOT NULL,
  decided_at TEXT
);
