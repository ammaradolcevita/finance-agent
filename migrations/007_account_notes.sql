-- 007: notes per account, like a diary next to the numbers.
-- A note has a title, an optional period (a day, a week, a month) and markdown text: "5–11 Nov: why I spent
-- more". When Claude looks at a period, it reads the notes that overlap it, so it knows the reasons, not only
-- the numbers. Only ADDS a table; the old single "About" text of an account is copied into a pinned note.
-- Run as the owner, first on the practice branch, then on production:
--   uv run --env-file .env python -m app.admin migrate

CREATE TABLE account_notes (
  id          SERIAL PRIMARY KEY,
  account_id  INT NOT NULL REFERENCES accounts(id),
  title       TEXT NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
  date_from   DATE,
  date_to     DATE,
  body        TEXT NOT NULL DEFAULT '' CHECK (length(body) <= 50000),
  pinned      BOOLEAN NOT NULL DEFAULT FALSE,
  status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed')),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at  TIMESTAMPTZ,
  CHECK ((date_from IS NULL) = (date_to IS NULL) AND (date_to IS NULL OR date_to >= date_from))
);
CREATE INDEX account_notes_account_idx ON account_notes (account_id, date_from);

-- the old "About" text becomes a pinned note (the column stays, so nothing is lost)
INSERT INTO account_notes (account_id, title, body, pinned)
SELECT id, 'About', notes, TRUE FROM accounts WHERE notes IS NOT NULL AND btrim(notes) <> '';

-- read-only view for questions in the chat
CREATE VIEW v_account_notes AS
SELECT n.id, a.name AS account, n.title, n.date_from, n.date_to, n.body, n.pinned, n.created_at
FROM account_notes n JOIN accounts a ON a.id = n.account_id
WHERE n.status = 'active';

ALTER TABLE change_log DROP CONSTRAINT change_log_entity_check;
ALTER TABLE change_log ADD CONSTRAINT change_log_entity_check
  CHECK (entity IN ('transaction', 'category', 'account', 'plan', 'goal', 'note'));

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finance_app') THEN
    GRANT SELECT, INSERT, UPDATE ON account_notes TO finance_app;
    GRANT SELECT ON v_account_notes TO finance_app;
    GRANT USAGE, SELECT ON SEQUENCE account_notes_id_seq TO finance_app;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finance_reader') THEN
    GRANT SELECT ON v_account_notes TO finance_reader;
  END IF;
END $$;
