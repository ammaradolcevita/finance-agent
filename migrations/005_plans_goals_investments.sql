-- 005: work and investment accounts, expense vs income categories, planned payments, monthly goals, notes.
-- Only ADDS tables and columns; one CHECK rule on accounts.kind is replaced by a wider one (no data removed).
-- Run as the owner, first on the practice branch, then on production:
--   uv run --env-file .env python -m app.admin migrate

-- 1. Account kinds: coin accounts are 'investment'.
ALTER TABLE accounts DROP CONSTRAINT accounts_kind_check;
UPDATE accounts SET kind = 'investment' WHERE unit <> 'EUR';
ALTER TABLE accounts ADD CONSTRAINT accounts_kind_check
  CHECK (kind IN ('spending', 'savings', 'work', 'investment', 'other'));

-- 2. My own notes per account (the "About" page of an investment): plain text with light markdown.
ALTER TABLE accounts ADD COLUMN notes TEXT CHECK (notes IS NULL OR length(notes) <= 20000);

-- 3. Each category belongs to a side: expenses, income, or both (loans). Filled from how it is used so far.
ALTER TABLE categories ADD COLUMN side TEXT NOT NULL DEFAULT 'expense'
  CHECK (side IN ('expense', 'income', 'both'));
UPDATE categories c SET side = CASE
    WHEN c.kind = 'excluded' THEN 'both'
    WHEN EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = c.id AND t.type = 'income')
     AND EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = c.id AND t.type IN ('expense', 'refund'))
      THEN 'both'
    WHEN EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = c.id AND t.type = 'income') THEN 'income'
    WHEN c.name ~* '(salary|income|wage|зарплат|доход|salaris)' THEN 'income'
    ELSE 'expense' END;
-- a parent follows its children when it has none of its own records
UPDATE categories p SET side = CASE
    WHEN bool_and_side.all_income THEN 'income' WHEN bool_and_side.mixed THEN 'both' ELSE p.side END
FROM (SELECT parent_id, bool_and(side = 'income') AS all_income,
             count(DISTINCT side) > 1 AS mixed
      FROM categories WHERE parent_id IS NOT NULL GROUP BY parent_id) bool_and_side
WHERE p.id = bool_and_side.parent_id
  AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = p.id);

-- 4. Planned payments: subscriptions, instalments, things I plan to buy.
--    status: active (still to pay) · done (a one-off that was paid) · removed (I took it off the list).
CREATE TABLE planned_payments (
  id                   SERIAL PRIMARY KEY,
  title                TEXT NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 80),
  amount_eur           NUMERIC(10,2) NOT NULL CHECK (amount_eur > 0),
  account_id           INT NOT NULL REFERENCES accounts(id),
  category_id          INT REFERENCES categories(id),
  due_date             DATE NOT NULL,
  repeat               TEXT NOT NULL DEFAULT 'once' CHECK (repeat IN ('once', 'monthly', 'yearly')),
  anchor_day           SMALLINT NOT NULL CHECK (anchor_day BETWEEN 1 AND 31),   -- "the 31st" stays the 31st
  note                 TEXT,
  status               TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'done', 'removed')),
  last_paid_on         DATE,
  last_transaction_id  BIGINT REFERENCES transactions(id),
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX planned_payments_due_idx ON planned_payments (status, due_date);

-- 5. Goals, one set per account per month (so past months stay as an archive).
--    avoid    = "days without X": I tick each day (held / slipped)
--    limit    = spend at most target_eur this month (in one category, or all everyday spending)
--    no_spend = at least target_days days without any spending
--    profit   = work account: make target_eur, or target_pct of the balance at the start of the month
CREATE TABLE goals (
  id           SERIAL PRIMARY KEY,
  account_id   INT NOT NULL REFERENCES accounts(id),
  month        DATE NOT NULL CHECK (extract(day FROM month) = 1),
  type         TEXT NOT NULL CHECK (type IN ('avoid', 'limit', 'no_spend', 'profit')),
  title        TEXT NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 60),
  emoji        TEXT CHECK (emoji IS NULL OR length(emoji) <= 16),
  category_id  INT REFERENCES categories(id),
  target_eur   NUMERIC(10,2) CHECK (target_eur IS NULL OR target_eur > 0),
  target_pct   NUMERIC(6,2) CHECK (target_pct IS NULL OR target_pct > 0),
  target_days  SMALLINT CHECK (target_days IS NULL OR target_days BETWEEN 1 AND 31),
  status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed')),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (type <> 'limit' OR target_eur IS NOT NULL),
  CHECK (type <> 'no_spend' OR target_days IS NOT NULL),
  CHECK (type <> 'profit' OR (target_eur IS NOT NULL) <> (target_pct IS NOT NULL))
);
CREATE INDEX goals_account_month_idx ON goals (account_id, month);

-- One row per ticked day of an "avoid" goal. held: true = I held on, false = slipped, NULL = cleared.
CREATE TABLE goal_days (
  goal_id  INT NOT NULL REFERENCES goals(id),
  day      DATE NOT NULL,
  held     BOOLEAN,
  PRIMARY KEY (goal_id, day)
);

-- 6. Read-only views for questions in the chat (run_query); notes stay out of them.
CREATE OR REPLACE VIEW v_accounts AS
SELECT id, name, description, unit, is_default_expense, is_default_income, is_active,
       group_name, sort_order, daily_plan_eur, kind
FROM accounts;

CREATE OR REPLACE VIEW v_categories AS
SELECT c.id, c.name, p.name AS parent, c.kind, c.description, c.aliases, c.is_active, c.icon, c.side
FROM categories c
LEFT JOIN categories p ON p.id = c.parent_id;

CREATE VIEW v_planned_payments AS
SELECT pp.id, pp.title, pp.amount_eur, a.name AS account, c.name AS category, pp.due_date, pp.repeat,
       pp.status, pp.last_paid_on, pp.note
FROM planned_payments pp
JOIN accounts a ON a.id = pp.account_id
LEFT JOIN categories c ON c.id = pp.category_id;

CREATE VIEW v_goals AS
SELECT g.id, a.name AS account, g.month, g.type, g.title, c.name AS category, g.target_eur, g.target_pct,
       g.target_days, g.status,
       (SELECT count(*) FROM goal_days d WHERE d.goal_id = g.id AND d.held) AS days_held,
       (SELECT count(*) FROM goal_days d WHERE d.goal_id = g.id AND d.held = FALSE) AS days_slipped
FROM goals g
JOIN accounts a ON a.id = g.account_id
LEFT JOIN categories c ON c.id = g.category_id;

-- 7. Permissions (least privilege, same rules as before): the app reads and writes the new tables but
--    never deletes; the reader sees only the views. Skipped where the roles don't exist yet (a new copy
--    runs `app.admin create-roles` afterwards, which grants the same).
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finance_app') THEN
    GRANT SELECT, INSERT, UPDATE ON planned_payments, goals, goal_days TO finance_app;
    GRANT SELECT ON v_planned_payments, v_goals TO finance_app;
    GRANT USAGE, SELECT ON SEQUENCE planned_payments_id_seq, goals_id_seq TO finance_app;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finance_reader') THEN
    GRANT SELECT ON v_planned_payments, v_goals TO finance_reader;
  END IF;
END $$;
