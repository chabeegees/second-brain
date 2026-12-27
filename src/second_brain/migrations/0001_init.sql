CREATE TABLE tokens(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE,
  scope TEXT NOT NULL CHECK(scope IN ('read','write','capture')),
  force_external INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT
);

CREATE TABLE items(
  n INTEGER PRIMARY KEY,
  id TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('page','task')),
  title TEXT NOT NULL,
  keywords TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(keywords)),
  parent_n INTEGER REFERENCES items(n),
  props TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(props)),
  origin TEXT NOT NULL CHECK(origin IN ('me','ai','external')),
  created_by TEXT REFERENCES tokens(id),
  source_ref TEXT,
  version INTEGER NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0,
  protected INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX items_source_ref ON items(source_ref);
CREATE INDEX items_parent ON items(parent_n);
CREATE INDEX items_updated ON items(updated_at);

CREATE TABLE pages(
  item_n INTEGER PRIMARY KEY REFERENCES items(n),
  type TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  supersedes_n INTEGER REFERENCES items(n)
);

CREATE TABLE tasks(
  item_n INTEGER PRIMARY KEY REFERENCES items(n),
  status TEXT NOT NULL CHECK(status IN ('todo','doing','waiting','done','cancelled')),
  priority TEXT NOT NULL CHECK(priority IN ('high','normal','low')),
  due_at TEXT,
  promised_to TEXT NOT NULL DEFAULT ''
);

CREATE TABLE links(
  from_n INTEGER NOT NULL REFERENCES items(n),
  to_n INTEGER NOT NULL REFERENCES items(n),
  relation TEXT NOT NULL,
  PRIMARY KEY(from_n, to_n, relation)
);
CREATE INDEX links_to ON links(to_n);

CREATE TABLE changes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_n INTEGER NOT NULL REFERENCES items(n),
  token_id TEXT REFERENCES tokens(id),
  action TEXT NOT NULL,
  version INTEGER NOT NULL,
  before TEXT,
  after TEXT NOT NULL,
  at TEXT NOT NULL
);
CREATE INDEX changes_item ON changes(item_n);
CREATE TRIGGER changes_no_update BEFORE UPDATE ON changes
BEGIN SELECT RAISE(ABORT, 'changes are append-only'); END;
CREATE TRIGGER changes_no_delete BEFORE DELETE ON changes
BEGIN SELECT RAISE(ABORT, 'changes are append-only'); END;

CREATE TABLE proposals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_n INTEGER NOT NULL REFERENCES items(n),
  token_id TEXT REFERENCES tokens(id),
  base_version INTEGER NOT NULL,
  patch TEXT NOT NULL CHECK(json_valid(patch)),
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
  created_at TEXT NOT NULL,
  decided_at TEXT
);

CREATE VIRTUAL TABLE fts USING fts5(title, keywords, summary, body, tokenize='unicode61');
