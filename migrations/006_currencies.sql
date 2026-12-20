-- 006: every account has a currency (EUR or USD); every record keeps its amount in that currency.
-- Only ADDS columns and a table, fills the new columns from what is there (all existing money is in euros),
-- and widens the views (new columns at the end). Nothing is removed.
-- Run as the owner, first on the practice branch, then on production:
--   uv run --env-file .env python -m app.admin migrate
--
-- How it works, in plain words:
-- - accounts.currency: the money of the account. A dollar account holds dollars (unit = 'USD').
--   A coin account (unit = 'LTC') is valued and counts what was put in, in its currency (USD by default).
-- - transactions.amount: the amount in the account's own currency (dollars on a dollar account).
--   transactions.to_amount: for transfers, what arrived, in the receiving account's currency
--   (1000 $ from Work → 912,40 € on the main card).
-- - transactions.amount_eur stays: the euro value of the record, for spending reports and totals.
-- - fx_rates: exchange rates by day (from the European Central Bank via Frankfurter), saved once, never changed.

ALTER TABLE accounts ADD COLUMN currency CHAR(3) NOT NULL DEFAULT 'EUR' CHECK (currency IN ('EUR', 'USD'));
-- coin accounts are valued in dollars by default; money accounts: unit = currency
UPDATE accounts SET currency = 'USD' WHERE unit NOT IN ('EUR', 'USD');
ALTER TABLE accounts ADD CONSTRAINT accounts_money_unit_check
  CHECK (unit NOT IN ('EUR', 'USD') OR unit = currency);

ALTER TABLE transactions
  ADD COLUMN amount     NUMERIC(12,2),
  ADD COLUMN to_amount  NUMERIC(12,2);
UPDATE transactions SET amount = amount_eur,
                        to_amount = CASE WHEN type = 'transfer' THEN amount_eur END;
ALTER TABLE transactions ALTER COLUMN amount SET NOT NULL;
ALTER TABLE transactions ADD CONSTRAINT transactions_to_amount_check
  CHECK ((type = 'transfer') = (to_amount IS NOT NULL) AND (to_amount IS NULL OR to_amount > 0));

CREATE TABLE fx_rates (
  day         DATE NOT NULL,
  base        CHAR(3) NOT NULL,
  quote       CHAR(3) NOT NULL,
  rate        NUMERIC(18,8) NOT NULL CHECK (rate > 0),     -- 1 base = rate quote
  source      TEXT NOT NULL,
  fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (day, base, quote)
);

-- Movements: `amount` = in the account's own currency (minus on "from", plus on "to").
CREATE OR REPLACE VIEW v_movements AS
SELECT t.id AS transaction_id, t.occurred_at, t.occurred_at::date AS day,
       t.account_id, t.type, t.category_id, t.to_account_id AS other_account_id,
       CASE WHEN t.type IN ('income','refund','opening','revaluation') THEN t.amount_eur
            ELSE -t.amount_eur END AS amount_eur,
       CASE WHEN t.unit = a.unit AND a.unit NOT IN ('EUR', 'USD') THEN
            CASE WHEN t.type IN ('income','refund','opening') THEN t.units ELSE -t.units END
       END AS units,
       CASE WHEN t.type IN ('income','refund','opening','revaluation') THEN t.amount
            ELSE -t.amount END AS amount
FROM transactions t
JOIN accounts a ON a.id = t.account_id
WHERE t.status = 'active'
UNION ALL
SELECT t.id, t.occurred_at, t.occurred_at::date,
       t.to_account_id, t.type, t.category_id, t.account_id,
       t.amount_eur,
       CASE WHEN t.unit = a.unit AND a.unit NOT IN ('EUR', 'USD') THEN t.units END,
       t.to_amount
FROM transactions t
JOIN accounts a ON a.id = t.to_account_id
WHERE t.status = 'active' AND t.type = 'transfer';

-- Balances: `balance` = in the account's own currency (coin accounts: what was put in, in their currency).
CREATE OR REPLACE VIEW v_account_balances AS
WITH starts AS (
  SELECT account_id, occurred_at AS ledger_start
  FROM transactions
  WHERE type = 'opening' AND status = 'active'
)
SELECT a.id AS account_id, a.name, a.unit, a.description, a.is_active, s.ledger_start,
       CASE WHEN a.unit = 'EUR' THEN COALESCE(sum(m.amount), 0) END AS balance_eur,
       CASE WHEN a.unit NOT IN ('EUR', 'USD') THEN COALESCE(sum(m.units), 0) END AS balance_units,
       CASE WHEN a.unit NOT IN ('EUR', 'USD') THEN COALESCE(sum(m.amount_eur), 0) END AS net_invested_eur,
       a.currency,
       COALESCE(sum(m.amount), 0) AS balance
FROM accounts a
LEFT JOIN starts s ON s.account_id = a.id
LEFT JOIN v_movements m ON m.account_id = a.id
                       AND (s.ledger_start IS NULL OR m.occurred_at >= s.ledger_start)
GROUP BY a.id, s.ledger_start;

-- Spending and income keep euros (amount_eur) for reports; `amount` = in the account's currency.
CREATE OR REPLACE VIEW v_spending AS
SELECT t.id, t.occurred_at, t.occurred_at::date AS day, t.account_id, t.category_id,
       c.name AS category, p.name AS parent_category, COALESCE(p.name, c.name) AS top_category,
       c.kind AS category_kind,
       CASE WHEN t.type = 'refund' THEN -t.amount_eur ELSE t.amount_eur END AS amount_eur,
       t.merchant, t.note, t.tags,
       CASE WHEN t.type = 'refund' THEN -t.amount ELSE t.amount END AS amount
FROM transactions t
JOIN categories c ON c.id = t.category_id
LEFT JOIN categories p ON p.id = c.parent_id
WHERE t.status = 'active' AND t.type IN ('expense','refund') AND c.kind <> 'excluded';

CREATE OR REPLACE VIEW v_income AS
SELECT t.id, t.occurred_at, t.occurred_at::date AS day, t.account_id, t.category_id,
       c.name AS category, t.amount_eur, t.merchant, t.note, t.tags,
       t.amount
FROM transactions t
LEFT JOIN categories c ON c.id = t.category_id
WHERE t.status = 'active' AND t.type = 'income' AND COALESCE(c.kind, 'regular') <> 'excluded';

CREATE OR REPLACE VIEW v_accounts AS
SELECT id, name, description, unit, is_default_expense, is_default_income, is_active,
       group_name, sort_order, daily_plan_eur, kind, currency
FROM accounts;

-- Plans and goals now leave a trace in the change log too.
ALTER TABLE change_log DROP CONSTRAINT change_log_entity_check;
ALTER TABLE change_log ADD CONSTRAINT change_log_entity_check
  CHECK (entity IN ('transaction', 'category', 'account', 'plan', 'goal'));

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finance_app') THEN
    GRANT SELECT, INSERT ON fx_rates TO finance_app;          -- rates are added, never changed
  END IF;
END $$;
