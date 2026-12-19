-- 003: account groups, category icons, my own daily spending plan.
-- Only ADDS columns (nothing is removed or rewritten; existing rows get empty values).
-- Run as the owner, first on the practice branch, then on production:
--   uv run --env-file .env python -m app.admin migrate


-- 1. Accounts can sit in a group, like folders ("Spending", "Savings", "Investments").
--    A group exists as long as at least one account carries its name; renaming a group renames it on
--    all its accounts. sort_order keeps my own order inside the list.
ALTER TABLE accounts
  ADD COLUMN group_name  TEXT CHECK (group_name IS NULL OR length(btrim(group_name)) BETWEEN 1 AND 40),
  ADD COLUMN sort_order  INT  NOT NULL DEFAULT 0;

-- 2. My own "safe to spend per day" plan for the daily-spending account (empty = calculated).
ALTER TABLE accounts
  ADD COLUMN daily_plan_eur NUMERIC(10,2) CHECK (daily_plan_eur IS NULL OR daily_plan_eur > 0);

-- 3. An icon per category: an emoji ("☕") or a shop logo ("logo:ah"). Empty = picked from the name.
ALTER TABLE categories
  ADD COLUMN icon TEXT CHECK (icon IS NULL OR length(icon) BETWEEN 1 AND 24);

-- 4. The read-only views show the new columns too (new columns are added at the end, nothing else changes).
CREATE OR REPLACE VIEW v_accounts AS
SELECT id, name, description, unit, is_default_expense, is_default_income, is_active,
       group_name, sort_order, daily_plan_eur
FROM accounts;

CREATE OR REPLACE VIEW v_categories AS
SELECT c.id, c.name, p.name AS parent, c.kind, c.description, c.aliases, c.is_active, c.icon
FROM categories c
LEFT JOIN categories p ON p.id = c.parent_id;

