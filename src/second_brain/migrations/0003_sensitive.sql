-- 민감 표시. 하위 항목은 표시가 없어도 상위를 따라 민감하다
ALTER TABLE items ADD COLUMN sensitive INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tokens ADD COLUMN can_read_sensitive INTEGER NOT NULL DEFAULT 0;

CREATE VIEW sensitive_items(n) AS
WITH RECURSIVE s(n) AS (
  SELECT n FROM items WHERE sensitive=1
  UNION
  SELECT i.n FROM items i JOIN s ON i.parent_n=s.n
) SELECT n FROM s;
