-- 004: a kind (type) per account, so the app can show each account its own screens.
--   spending = the everyday card (Home · Plans · Goals · Insights)
--   work     = where income comes from (Home · Goals · Insights)
--   savings  = money that just sits (Home · Insights)
--   other    = everything else (default)
-- Only ADDS a column (existing accounts get 'other'); the default daily-spending account becomes 'spending'.
-- Run as the owner, first on the practice branch, then on production:
--   uv run --env-file .env python -m app.admin migrate

ALTER TABLE accounts
  ADD COLUMN kind TEXT NOT NULL DEFAULT 'other'
      CHECK (kind IN ('spending', 'savings', 'work', 'other'));

UPDATE accounts SET kind = 'spending' WHERE is_default_expense;

-- The read-only view shows the new column too (added at the end, nothing else changes).
CREATE OR REPLACE VIEW v_accounts AS
SELECT id, name, description, unit, is_default_expense, is_default_income, is_active,
       group_name, sort_order, daily_plan_eur, kind
FROM accounts;
