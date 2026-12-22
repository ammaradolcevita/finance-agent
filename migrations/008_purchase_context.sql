-- 008: what I bought (items) vs WHY I bought it (context). Only ADDS columns and loosens one rule;
-- nothing is deleted and no existing value is changed.
--
--   items                    one line = one product (exists). A product's price may now be unknown (NULL):
--                            prices are never invented. `origin` says where the line came from.
--   transactions.context     NEW: my own words about why I made THIS ONE purchase
--                            ("missed the last bus, took a taxi"). Belongs to exactly one transaction.
--   transactions.note        stays as it is: the original text (old records mix products and reasons in it).
--   account_notes            (exists) stories about an account over a day / week / month; the view now says
--                            which kind each note is (`scope`), so it is never mistaken for a purchase's context.
--
-- Run as the owner, first on the practice branch, then on production (after a backup):
--   uv run --env-file .env python -m app.admin backup
--   uv run --env-file .env python -m app.admin migrate

-- 1. The reason for one purchase -----------------------------------------------------------------
ALTER TABLE transactions
  ADD COLUMN context TEXT CHECK (context IS NULL OR length(btrim(context)) BETWEEN 1 AND 4000);
-- the old free text gets a limit in the database too (the app already allows at most 1000 characters)
ALTER TABLE transactions
  ADD CONSTRAINT transactions_note_length CHECK (note IS NULL OR length(note) <= 4000);

-- 2. Products: price may be unknown; where the line came from ---------------------------------------
ALTER TABLE items ALTER COLUMN price_eur DROP NOT NULL;           -- NULL = "bought, price not known" (not 0)
ALTER TABLE items
  ADD COLUMN origin TEXT NOT NULL DEFAULT 'receipt'
             CHECK (origin IN ('receipt', 'chat', 'note_split')),  -- note_split = taken out of an old note
  ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD CONSTRAINT items_name_length CHECK (length(btrim(name_raw)) BETWEEN 1 AND 200);

-- 3. Views for questions in the chat (CREATE OR REPLACE may only ADD columns at the end) ------------
-- Spending and income: + context (the reason for THIS purchase only).
CREATE OR REPLACE VIEW v_spending AS
SELECT t.id, t.occurred_at, t.occurred_at::date AS day, t.account_id, t.category_id,
       c.name AS category, p.name AS parent_category, COALESCE(p.name, c.name) AS top_category,
       c.kind AS category_kind,
       CASE WHEN t.type = 'refund' THEN -t.amount_eur ELSE t.amount_eur END AS amount_eur,
       t.merchant, t.note, t.tags,
       CASE WHEN t.type = 'refund' THEN -t.amount ELSE t.amount END AS amount,
       t.context
FROM transactions t
JOIN categories c ON c.id = t.category_id
LEFT JOIN categories p ON p.id = c.parent_id
WHERE t.status = 'active' AND t.type IN ('expense','refund') AND c.kind <> 'excluded';

CREATE OR REPLACE VIEW v_income AS
SELECT t.id, t.occurred_at, t.occurred_at::date AS day, t.account_id, t.category_id,
       c.name AS category, t.amount_eur, t.merchant, t.note, t.tags,
       t.amount,
       t.context
FROM transactions t
LEFT JOIN categories c ON c.id = t.category_id
WHERE t.status = 'active' AND t.type = 'income' AND COALESCE(c.kind, 'regular') <> 'excluded';

-- Products of real purchases only (never lines of income, loans or voided records);
-- + price_known (use it for price trends) and origin.
CREATE OR REPLACE VIEW v_items AS
SELECT i.id, i.transaction_id, t.occurred_at::date AS day, t.account_id, t.category_id, t.merchant,
       i.name_raw, i.name_clean, i.item_type, i.quantity, i.quantity_unit, i.price_eur, i.discount_eur,
       CASE WHEN i.quantity > 0 THEN round(i.price_eur / i.quantity, 4) END AS price_per_unit,
       (i.price_eur IS NOT NULL) AS price_known,
       i.origin
FROM items i
JOIN transactions t ON t.id = i.transaction_id
JOIN categories c ON c.id = t.category_id
WHERE t.status = 'active' AND t.type IN ('expense','refund') AND c.kind <> 'excluded';

-- Account notes: + what each note is about (scope), its account id, and whether the account is archived.
CREATE OR REPLACE VIEW v_account_notes AS
SELECT n.id, a.name AS account, n.title, n.date_from, n.date_to, n.body, n.pinned, n.created_at,
       CASE WHEN n.date_from IS NULL AND n.pinned THEN 'account_about'      -- what the account is for
            WHEN n.date_from IS NULL THEN 'account_general'                 -- no period: thoughts, plans
            WHEN n.date_from = n.date_to THEN 'account_day'                 -- one day
            ELSE 'account_period' END AS scope,                            -- several days
       n.account_id, a.is_active AS account_is_active, n.updated_at
FROM account_notes n JOIN accounts a ON a.id = n.account_id
WHERE n.status = 'active';

-- No new tables or views, so no new permissions: finance_app can already change transactions and items,
-- finance_reader can already read these views.
